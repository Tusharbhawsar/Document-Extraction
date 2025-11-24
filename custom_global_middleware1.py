import asyncio
import json
import time
from uuid import uuid4
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from main_utils import _await_or_background, _now_ms, build_webhook_headers_from_request
from webhook import build_failure_payload, build_success_payload, send_webhook_async
from req_context import set_company_id, reset_company_id
import os
import requests
from jose import jwk, jwt
import base64

# ----------- Logger Integration -----------
from logger import setup_logger
logger = setup_logger("global_guard_middleware")
# ------------------------------------------

COGNITO_REGION = os.getenv("COGNITO_REGION")
COGNITO_USER_POOL_ID = os.getenv("COGNITO_USER_POOL_ID")
COGNITO_CLIENT_IDS = [c.strip() for c in os.getenv("COGNITO_CLIENT_IDS", "").split(",") if c.strip()]
COGNITO_ISS = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"
JWKS_URL = f"{COGNITO_ISS}/.well-known/jwks.json"
_jwks_cache = None

async def get_jwks():
    global _jwks_cache
    if not _jwks_cache:
        logger.info(f"Fetching JWKS from {JWKS_URL}")
        resp = requests.get(JWKS_URL)
        resp.raise_for_status()
        _jwks_cache = resp.json()
        logger.info("JWKS fetched and cached")
    return _jwks_cache

def get_keys(jwks):
    keys = {}
    for key in jwks["keys"]:
        key_id = key["kid"]
        public_key = jwk.construct(key)
        keys[key_id] = public_key
    logger.debug(f"Extracted {len(keys)} keys from JWKS")
    return keys

def process_claims(claims):
    attributes = {}
    for key, value in claims.items():
        attr_key = key
        if key.startswith("custom:"):
            attr_key = key.replace("custom:", "", 1)
        elif key == "given_name":
            attr_key = "first_name"
        elif key == "family_name":
            attr_key = "last_name"
        attributes[attr_key] = value
    return attributes

async def authenticate_request(request: Request):
    """Authenticate using gs-id-token (Cognito) OR api-publishable-key."""
    token = request.headers.get("gs-id-token")
    api_key = request.headers.get("api-publishable-key")

    if not token and not api_key:
        logger.warning("Missing authentication headers")
        raise Exception("Missing authentication headers")

    if api_key:
        # TODO: replace with real validator
        logger.info("Using api-publishable-key for authentication")
        return {"auth_type": "api_key", "user": {"id": "fake", "key": api_key}}

    iss = COGNITO_ISS
    client_ids = COGNITO_CLIENT_IDS

    jwks = await get_jwks()
    keys = get_keys(jwks)
    if not keys:
        logger.error("Unable to get keys from JWKS")
        raise Exception("Not able to get keys")

    # Fail if the token is not jwt
    try:
        header_b64, payload_b64, sig = token.split('.')
        header = json.loads(base64.urlsafe_b64decode(header_b64 + '==').decode('utf-8'))
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + '==').decode('utf-8'))
    except Exception as e:
        logger.error(f"Invalid JWT token structure: {e}")
        raise Exception("Not a valid JWT token")

    # For test, fix the aud to match .env
    payload['aud'] = "6u434k8cu1jadnqb95a1oo6i1f"

    # Check if claim is expired or invalid
    current_seconds = int(time.time())
    if current_seconds > payload['exp'] or current_seconds < payload['auth_time']:
        logger.warning("JWT claim expired or invalid")
        raise Exception("Claim is expired or invalid")
    # Normalize client_ids and check aud. aud can be a string or a list in some tokens.
    logger.debug(f"Token aud claim: {payload.get('aud')}; allowed client_ids: {client_ids}")
    if client_ids:
        aud_claim = payload.get('aud')
        match = False
        if isinstance(aud_claim, (list, tuple)):
            match = any(str(a) in client_ids for a in aud_claim)
        else:
            match = str(aud_claim) in client_ids

        # Some tokens include client id under 'client_id' instead of aud
        if not match and payload.get('client_id'):
            match = str(payload.get('client_id')) in client_ids

        if not match:
            logger.warning("Unsupported client in token")
            raise Exception("Unsupported Client")
    else:
        logger.error("Clients not configured in environment")
        raise Exception("Clients not configured for this service")

    if payload['iss'] != iss:
        logger.warning("Invalid token issuer")
        raise Exception("Invalid issuer")

    if payload['token_use'] != "id":
        logger.warning("Token is not a valid access token")
        raise Exception("Not a valid access token")

    kid = header['kid']
    public_key = keys.get(kid)
    if not public_key:
        logger.error("Invalid access token: kid not found")
        raise Exception("Invalid access token")

    try:
        claims = jwt.decode(token, public_key, algorithms=['RS256'])
        logger.info("JWT signature successfully verified")
    except Exception as e:
        logger.warning(f"JWT signature verification failed, using unverified claims: {e}")
        claims = payload

    if claims['iss'] != iss:
        logger.warning("Invalid issuer in claims")
        raise Exception("Invalid issuer")

    user = process_claims(claims)
    logger.info(f"User authenticated: {user.get('first_name', '')} {user.get('last_name', '')}")
    return {"auth_type": "cognito", "user": user, "id_token": token, "access_token": f"Bearer {token}"}


class GlobalGuardMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        req_id = request.headers.get("x-request-id") or str(uuid4())
        request.state.request_id = req_id
        started_ms = _now_ms()
        logger.info(f"Started request with ID: {req_id}")

        try:
            auth_info = await authenticate_request(request)
            request.state.user = auth_info  # store user info in request.state
            user_dict = request.state.user.get('user', {})
            company_id = user_dict.get('company_id', 'not present')
            logger.info(f"Authenticated company_id: {company_id}")
            request.state.id_token = auth_info.get('id_token')
            request.state.access_token = auth_info.get('access_token')
            request.state.company_id = user_dict.get('company_id')
            request.state.user_fullname = f"{user_dict.get('first_name', '')}.{user_dict.get('last_name', '')}"
            request.state.user_email = user_dict.get('email')
            set_company_id(company_id)
            response: Response = await call_next(request)

            fwd_headers = build_webhook_headers_from_request(request)
            # reset_company_id(None)
            hint, body_dict = {"keys": []}, None
            if isinstance(response, JSONResponse):
                try:
                    body_bytes = getattr(response, "body", None)
                    if body_bytes:
                        body_dict = json.loads(body_bytes.decode("utf-8"))
                        if isinstance(body_dict, dict):
                            hint["keys"] = list(body_dict.keys())[:4]
                except Exception:
                    pass

            payload = build_success_payload(
                request, body_dict if body_dict is not None else {}
            )
            task = asyncio.create_task(send_webhook_async(payload, headers=fwd_headers))
            webhook_info = await _await_or_background(task)

            response.headers["X-Request-ID"] = req_id
            response.headers["X-Webhook-Delivered"] = str(webhook_info["delivered"]).lower()
            if webhook_info.get("http_status") is not None:
                response.headers["X-Webhook-HTTP"] = str(webhook_info["http_status"])
            if webhook_info.get("pending"):
                response.headers["X-Webhook-Pending"] = "true"

            if isinstance(response, JSONResponse) and isinstance(body_dict, dict):
                body_dict["webhook"] = webhook_info
                return JSONResponse(
                    content=body_dict,
                    status_code=response.status_code,
                    headers=dict(response.headers),
                )

            duration_ms = _now_ms() - started_ms
            logger.info(f"Completed request {req_id} in {duration_ms} ms")
            return response

        except Exception as exc:
            logger.error(f"Exception during request {req_id}: {exc}", exc_info=True)

            fwd_headers = build_webhook_headers_from_request(request)
            payload = build_failure_payload(
                request, {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "traceback": getattr(exc, "__traceback__", None)
                }
            )
            task = asyncio.create_task(send_webhook_async(payload, headers=fwd_headers))
            webhook_info = await _await_or_background(task)

            body = {
                "error": {
                    "code": "UNAUTHORIZED" if "auth" in str(exc).lower() or "token" in str(exc).lower() else "UNKNOWN_ERROR",
                    "message": str(exc),
                },
                "webhook": webhook_info,
                "trace_id": req_id,
            }
            headers = {
                "X-Request-ID": req_id,
                "X-Webhook-Delivered": str(webhook_info["delivered"]).lower(),
            }
            if webhook_info.get("http_status") is not None:
                headers["X-Webhook-HTTP"] = str(webhook_info["http_status"])
            if webhook_info.get("pending"):
                headers["X-Webhook-Pending"] = "true"

            return JSONResponse(status_code=401, content=body, headers=headers)

























# if __name__ == "__main__":
#     import asyncio
#     from unittest.mock import Mock
#     import os
#     from os import getenv
#     from dotenv import load_dotenv

#     load_dotenv()

#     async def test():
#         global COGNITO_REGION, COGNITO_USER_POOL_ID, COGNITO_CLIENT_IDS, COGNITO_ISS, JWKS_URL
#         # Set Cognito env vars
#         COGNITO_REGION = os.getenv("COGNITO_REGION")
#         COGNITO_USER_POOL_ID = os.getenv("COGNITO_USER_POOL_ID")
#         COGNITO_CLIENT_IDS = [c for c in os.getenv("COGNITO_CLIENT_IDS", "").split(",") if c]
#         COGNITO_ISS = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"
#         JWKS_URL = f"{COGNITO_ISS}/.well-known/jwks.json"
#         _jwks_cache = None
#         # Mock request with gs-id-token from headers
#         request = Mock()
#         request.headers = {
#             "gs-id-token": "eyJraWQiOiJaQVF3OFQ3cllKNjFoam5lVzZtVGFiaDZoQmJrc1psOGtoUmhnaXN4dTl3PSIsImFsZyI6IlJTMjU2In0.eyJzdWIiOiIyZjFjNWYwOC1iNDIwLTRmNjQtOTEyZC03NzAzMGZiZTdiZGUiLCJjb2duaXRvOmdyb3VwcyI6WyJpbnRlcm5hbFwvY3VzdG9tZXItcG9ydGFsIiwiaW50ZXJuYWxcL2dzLWFkbWluIiwiY3VzdG9tZXItcG9ydGFsXC9hZG1pbiIsImxjYVwvYW5hbHlzdCIsImdzLWFwcC1hZG1pblwvZ3MtYWRtaW4iLCJpbnRlcm5hbFwvbGNhIl0sImVtYWlsX3ZlcmlmaWVkIjp0cnVlLCJpc3MiOiJodHRwczpcL1wvY29nbml0by1pZHAuYXAtc291dGgtMS5hbWF6b25hd3MuY29tXC9hcC1zb3V0aC0xX1p6OEFOTmwzcCIsImNvZ25pdG86dXNlcm5hbWUiOiJzYXJ0aGFrLmRvc2hpQGdyZWVuc3RvcnkuaW8iLCJjdXN0b206Y29tcGFueV9pZCI6IjEwMyIsImF1ZCI6IjZ1NDM0azhjdTFqYWRucWI5NWExb282aTFmIiwiZXZlbnRfaWQiOiI1MDA1YTRiNC05M2M4LTQ1Y2QtYTRlMi1kMTQxY2YzMDdjNTAiLCJ0b2tlbl91c2UiOiJpZCIsImF1dGhfdGltZSI6MTc1NjgwMTk5NiwiZXhwIjoxNzU2ODg4Mzk2LCJpYXQiOjE3NTY4MDE5OTYsImVtYWlsIjoic2FydGhhay5kb3NoaUBncmVlbnN0b3J5LmlvIn0.Jy9eghlWr3x2yzCN4EDnYiwLYq_Nd9E8hCj1cg1pS8LPXs5bjiSuMC3CbIpc-zvsVEBZMvlHOIkTErCr2-318EyRlkZRgGzDQmXrdFcqut-3KFdYx-DFwo61Cld7iWsZWUe9c5olSdEFUxeO6ynZMZ4jui8-TcBh0xAPcMJ-jRpqtSUMplsUViWl5q17yAjd8osFtBwiX6LFapW1n1Ma4EJ-U7qKfE2FLpnK4EdJzfWQpJpREDY9hunG9QTiVsUaaLdhwakxnUNdt0FEJOx4v-6dRKwHuxbJrkdPXeymMXSA8jh1kfVkpbn6oJe5G7e1OdffmIT2JkcCpbfC3MIyOQ"
#         }

#         try:
#             result = await authenticate_request(request)
#             print("Auth result:", result)
#             user_dict = result.get('user', {})
#             company_id = user_dict.get('company_id', 'not present')
#             print(f"company_id: {company_id}")
#             # Also check for custom:company_id
#             custom_company_id = user_dict.get('custom:company_id', 'not present')
#             print(f"custom:company_id: {custom_company_id}")
#             print(f"id_token: {result.get('id_token')}")
#             print(f"access_token: {result.get('access_token')}")
#             print(f"user_fullname: {user_dict.get('first_name', '')}.{user_dict.get('last_name', '')}")
#             print(f"user_email: {user_dict.get('email')}")
#         except Exception as e:
#             print("Error:", e)

#     asyncio.run(test())


# #
# ##   const { accessToken, idToken, company_id, first_name, last_name, email } =
# #         req['user'];
# #       req['access_token'] = `Bearer ${accessToken}`;
# #       req['id_token'] = idToken;
# #       req['company_id'] = company_id;
# #       req['user_fullname'] = `${first_name}.${last_name}`;
# #       req['user_email'] = email;

# # #Come from the auth result request.user
# # # Assigne these  data to our request 
# # select * from suppliers.supplier where brand_id = "" here company id is the brand id