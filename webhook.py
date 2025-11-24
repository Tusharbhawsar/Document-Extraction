import json
import re
from typing import Any, Optional, Dict
import os
import re
import time
import json
import asyncio
import traceback as _tb
from typing import Any, Dict, Optional, Tuple
# inside your async flow
from webhook_monitor import post_webhook_and_log

# result = await post_webhook_and_log(payload)  # prints every time
# if not result["ok"]:
#     # handle failure if needed
#     pass

# --- Config -----------------------------------------------------------------

WEBHOOK_URL = os.getenv(
    "WEBHOOK_URL",
    "https://new-product-service-dev.greenstory.ca/api/2025-08/product-automation/handle-response-from-ai",
)

# Overall network timeouts (seconds)
SYNC_TIMEOUT_S = float(os.getenv("WEBHOOK_SYNC_TIMEOUT_S", "8"))
ASYNC_TIMEOUT_S = float(os.getenv("WEBHOOK_ASYNC_TIMEOUT_S", "8"))
ASYNC_CONNECT_TIMEOUT_S = float(os.getenv("WEBHOOK_ASYNC_CONNECT_TIMEOUT_S", "3"))

# Retry config (only for async sender)
ASYNC_RETRIES = int(os.getenv("WEBHOOK_ASYNC_RETRIES", "1"))      # 0/1/2 …
ASYNC_RETRY_BACKOFF_S = float(os.getenv("WEBHOOK_ASYNC_BACKOFF_S", "0.5"))

# How much of response body to keep in logs/errors
BODY_PREVIEW_LIMIT = int(os.getenv("WEBHOOK_BODY_PREVIEW_LIMIT", "800"))

# --- Small utils ------------------------------------------------------------

def _now_ms() -> int: #Current timestamp in milliseconds.
    return int(time.time() * 1000)

def _truncate(txt: Optional[str], limit: int = BODY_PREVIEW_LIMIT) -> Optional[str]: #Limits long response text for logs.
    if not txt:
        return txt
    if len(txt) <= limit:
        return txt
    return txt[:limit] + f"... <{len(txt)-limit} more>"

def _redact_headers(h: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]: #Hides secrets like tokens and API keys.
    """Redact sensitive header values for logs."""
    if not h:
        return h
    redacted = {}
    for k, v in h.items():
        lk = k.lower()
        if lk in ("authorization", "gs-id-token", "gs-refresh-token", "x-api-key"):
            if v and isinstance(v, str):
                # keep token type if "Bearer ..."
                parts = v.split()
                if len(parts) == 2 and parts[0].lower() == "bearer":
                    redacted[k] = f"{parts[0]} ***REDACTED***"
                else:
                    redacted[k] = "***REDACTED***"
            else:
                redacted[k] = "***REDACTED***"
        else:
            redacted[k] = v
    return redacted

def _traceback_str(exc: BaseException) -> str:
    return "".join(_tb.format_exception(type(exc), exc, exc.__traceback__))[-4000:]  # Converts an exception into a compact string.

def _last_frame_from_exc(exc: BaseException) -> Optional[Dict[str, Any]]: 
    tb = exc.__traceback__
    if not tb:
        return None
    while tb.tb_next:
        tb = tb.tb_next
    f = tb.tb_frame
    return {"file": f.f_code.co_filename, "line": tb.tb_lineno, "function": f.f_code.co_name}
def _safe_extract_message(err: Any) -> str: #Extracts readable messages from messy error formats (dicts, strings, JSON, regex, etc.).
    """
    Extract a human-readable message from many error formats.
    Never raises; falls back to str(err).
    """
    try:
        # dict-like errors: common paths
        if isinstance(err, dict):
            for path in [
                ("error", "message"),
                ("message",),
                ("detail",),
                ("error", "error", "message"),
                ("error", "errorDetails"),
            ]:
                cur = err
                ok = True
                for key in path:
                    if isinstance(cur, dict) and key in cur:
                        cur = cur[key]
                    else:
                        ok = False
                        break
                if ok and isinstance(cur, (str, int, float)):
                    return str(cur)

        # bytes → str
        if isinstance(err, (bytes, bytearray)):
            err = err.decode("utf-8", errors="replace")

        # strings: try to parse JSON part or regex fields
        if isinstance(err, str):
            s = err.strip()

            # try JSON object within the string (e.g., 'non-2xx ... {"error":{...}}')
            start = s.find("{")
            if start != -1:
                json_part = s[start:]
                try:
                    obj = json.loads(json_part)
                    return _safe_extract_message(obj)
                except Exception:
                    pass

            # regex fallbacks
            for pat in [
                r'"message"\s*:\s*"([^"]+)"',
                r"'message'\s*:\s*'([^']+)'",
                r'"detail"\s*:\s*"([^"]+)"',
                r"'detail'\s*:\s*'([^']+)'",
                r'"errorDetails"\s*:\s*"([^"]+)"',
                r"'errorDetails'\s*:\s*'([^']+)'",
            ]:
                m = re.search(pat, s, flags=re.IGNORECASE | re.DOTALL)
                if m:
                    return m.group(1)

            # fallback: drop any prefix before first colon and take first line
            if ":" in s:
                s2 = s.split(":", 1)[1].strip()
                if s2:
                    return s2.splitlines()[0][:500]
            return s.splitlines()[0][:500]

        # anything else
        return str(err)[:500]
    except Exception:
        try:
            return str(err)[:500]
        except Exception:
            return "Unknown error"
def _safe_extract_error_info(err: Any) -> Dict[str, str]: #Extracts both message and code from error-like objects.
    """
    Return both 'message' and 'code' when possible. Never raises.
    """
    info = {"message": "", "code": ""}

    # Reuse existing logic
    msg = _safe_extract_message(err)
    info["message"] = msg or ""

    # Try to extract code as well
    try:
        if isinstance(err, dict):
            # common paths for code
            for path in [
                ("error", "code"),
                ("code",),
                ("error", "error", "code"),
            ]:
                cur = err
                ok = True
                for key in path:
                    if isinstance(cur, dict) and key in cur:
                        cur = cur[key]
                    else:
                        ok = False
                        break
                if ok and isinstance(cur, (str, int)):
                    info["code"] = str(cur)
                    return info

        # Strings / bytes → look for JSON first then regex
        if isinstance(err, (bytes, bytearray)):
            err = err.decode("utf-8", errors="replace")
        if isinstance(err, str):
            s = err.strip()
            start = s.find("{")
            if start != -1:
                json_part = s[start:]
                try:
                    obj = json.loads(json_part)
                    return _safe_extract_error_info(obj)
                except Exception:
                    pass

            # regex fallback for "code"
            for pat in [
                r'"code"\s*:\s*"([^"]+)"',
                r"'code'\s*:\s*'([^']+)'",
            ]:
                m = re.search(pat, s, flags=re.IGNORECASE | re.DOTALL)
                if m:
                    info["code"] = m.group(1)
                    break
    except Exception:
        pass

    return info



def _log_detailed_payload(payload: Dict[str, Any], prefix: str = "WEBHOOK") -> None:
    """
    Log webhook payload in detailed key-wise format.
    Shows all important fields for debugging.
    """
    try:
        print("\n" + "="*80)
        print(f"{prefix} PAYLOAD DETAILS")
        print("="*80)
        
        # Webhook URL
        webhook_url = payload.get("webhook_url")
        print(f"Webhook URL: {webhook_url if webhook_url else 'N/A'}")
        
        # Excel Info
        excel = payload.get("excel")
        if excel:
            print(f"\nExcel:")
            print(f"  - URL: {excel.get('url', 'N/A')}")
            print(f"  - Document ID: {excel.get('document_id', 'N/A')}")
        else:
            print(f"\nExcel: N/A")
        
        # PDF Info
        pdf = payload.get("pdf")
        if pdf:
            print(f"\nPDF:")
            print(f"  - URL: {pdf.get('url', 'N/A')}")
            print(f"  - Document ID: {pdf.get('document_id', 'N/A')}")
        else:
            print(f"\nPDF: N/A")
        
        # Tracking ID
        tracking_id = payload.get("tracking_id")
        print(f"\nTracking ID: {tracking_id if tracking_id else 'N/A'}")
        
        # Status
        status = payload.get("status")
        print(f"\nStatus: {status if status else 'N/A'}")
        
        # Reason of Failure (if present)
        reason_of_failure = payload.get("reason_of_failure")
        if reason_of_failure:
            print(f"\nReason of Failure:")
            if isinstance(reason_of_failure, dict):
                print(f"  - Stage: {reason_of_failure.get('stage', 'N/A')}")
                print(f"  - Message: {reason_of_failure.get('message', 'N/A')}")
            else:
                print(f"  - {reason_of_failure}")
        
        # Error details (if present - from make_failure_response)
        error = payload.get("error")
        if error and isinstance(error, dict):
            print(f"\nError Details:")
            print(f"  - Type: {error.get('type', 'N/A')}")
            print(f"  - Message: {error.get('message', 'N/A')}")
            print(f"  - Stage: {error.get('stage', 'N/A')}")
            print(f"  - Trace ID: {error.get('trace_id', 'N/A')}")
            print(f"  - When: {error.get('when', 'N/A')}")
            
            # Stack trace (truncated)
            stack = error.get('stack')
            if stack:
                print(f"  - Stack Trace (last 500 chars):")
                print(f"    {stack[-500:]}")
        
        # Extracted data summary
        extracted_data = payload.get("extracted_data")
        if extracted_data:
            if isinstance(extracted_data, dict):
                print(f"\nExtracted Data: Present (keys: {list(extracted_data.keys())})")
            else:
                print(f"\nExtracted Data: Present")
        else:
            print(f"\nExtracted Data: None")
        
        print("="*80 + "\n")
        
    except Exception as e:
        print(f"Error logging payload details: {e}")
        # Fallback to JSON dump
        try:
            print(json.dumps(payload, indent=2, default=str))
        except:
            print(f"Payload: {payload}")




def _log(prefix: str, ok: bool, http_status: Optional[int], error: Optional[str], *, extra: Optional[Dict[str, Any]] = None) -> None:
    """
    Enhanced logging with clean, structured output.
    """
    status_txt = "OK" if ok else "FAIL"
    url = (extra or {}).get("url", "")
    info = _safe_extract_error_info(error) if error else {"message": "", "code": ""}
    safe_message = info["message"]
    safe_code = info["code"]
    
    print("\n" + "-" * 80)
    print(f"[{prefix.upper()}] Webhook Status: {status_txt}")
    print(f"Target URL: {url}")
    
    if http_status is not None:
        print(f"HTTP Status Code: {http_status}")
    
    if safe_code:
        print(f"Error Code: {safe_code}")
    
    if safe_message:
        # Truncate long messages
        msg = safe_message if len(safe_message) <= 200 else safe_message[:200] + "..."
        print(f"Error Message: {msg}")
    
    headers = (extra or {}).get("headers")
    if headers:
        redacted = _redact_headers(headers)
        if redacted:
            print(f"Headers: {list(redacted.keys())}")  # Just show header keys, not values
    
    extra_info = {k: v for k, v in (extra or {}).items() if k not in ("headers", "url")}
    if extra_info:
        print(f"\nAdditional Context:")
        for key, value in extra_info.items():
            print(f"  {key}: {value}")
    
    print("-" * 80 + "\n")

# Optional: service-to-service headers (use if you *don’t* want to forward request headers)
def build_service_webhook_headers() -> Dict[str, str]:
    token = os.getenv("WEBHOOK_TOKEN", "")
    return {
        "authorization": f"Bearer {token}" if token else "",
        "content-type": "application/json",
        "user-agent": "webhook-reporter/1.0",
    }

# --- Public senders ---------------------------------------------------------

def send_webhook_sync(
    payload: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    url: Optional[str] = None,
) -> Tuple[bool, Optional[int], Optional[str]]:
    """
    Synchronous sender. Safe to call during import failures or when no event loop exists.
    Returns: (ok, http_status, error_string_if_any)
    """
    target = url or WEBHOOK_URL
    
    # Log detailed payload BEFORE sending
    _log_detailed_payload(payload, prefix="SYNC_WEBHOOK")
    
    # Ensure payload is JSON serializable and serialize it manually
    try:
        import json
        json_payload = json.dumps(payload)
    except (TypeError, ValueError) as e:
        return False, None, f"Payload not JSON serializable: {e}"
    
    try:
        import requests

        r = requests.post(target, data=json_payload, headers={**(headers or {}), "content-type": "application/json"}, timeout=SYNC_TIMEOUT_S)
        ok = 200 <= r.status_code < 300
        err = None if ok else f"non-2xx ({r.status_code}): {_truncate(r.text)}"

        _log(
            "sync",
            ok,
            r.status_code,
            err,
            extra={
                "url": target,
                "headers": _redact_headers(headers),
                "body_preview_len": len(r.text) if hasattr(r, "text") and r.text else 0,
            },
        )
        return ok, r.status_code, err
    except Exception as e:
        _log("sync", False, None, str(e), extra={"url": target, "headers": _redact_headers(headers)})
        return False, None, str(e)

async def send_webhook_async(
    payload: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    url: Optional[str] = None,
) -> Tuple[bool, Optional[int], Optional[str]]:
    """
    Async sender with a tiny retry for transient network/server issues.
    Returns: (ok, http_status, error_string_if_any)
    """
    target = url or WEBHOOK_URL
    
    # Log detailed payload BEFORE sending
    _log_detailed_payload(payload, prefix="ASYNC_WEBHOOK")
    # Ensure payload is JSON serializable and serialize it manually
    try:
        import json
        json_payload = json.dumps(payload)
    except (TypeError, ValueError) as e:
        return False, None, f"Payload not JSON serializable: {e}"
    
    try:
        import httpx

        attempt = 0
        last_err: Optional[str] = None
        last_status: Optional[int] = None


        
        while True:
            attempt += 1
            try:
                last = await post_webhook_and_log(payload, target, headers)
                if last["ok"]:
                    return True, last["status_code"], None

                last_err = f"non-2xx ({last['status_code']}): webhook failure"
                last_status = last["status_code"]

            except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError) as e:
                last_err = f"{e.__class__.__name__}: {e}"
                last_status = None

            _log("async", False, last_status, last_err, extra={"url": target, "headers": _redact_headers(headers), "attempt": attempt})
            if attempt <= ASYNC_RETRIES:
                await asyncio.sleep(ASYNC_RETRY_BACKOFF_S * attempt)
                continue
            return False, last_status, last_err

    except Exception as e:
        _log("async", False, None, str(e), extra={"url": target, "headers": _redact_headers(headers)})
        return False, None, str(e)







#validator if the Data is empty or if Null
# --- Validation helpers for ------------------------------------------------------

from typing import Any, Dict, Optional

def _is_blank_str(s: Any) -> bool:
    return isinstance(s, str) and s.strip() == ""

def _deep_is_empty(x: Any) -> bool:
    # None or blank string
    if x is None or _is_blank_str(x):
        return True
    # simple containers
    if isinstance(x, (list, tuple, set)):
        return len(x) == 0 or all(_deep_is_empty(i) for i in x)
    if isinstance(x, dict):
        return len(x) == 0 or all(_deep_is_empty(v) for v in x.values())
    # numbers/bools considered non-empty, other objects -> False
    return False

def _ai_output_is_valid(data: Any) -> tuple[bool, str]:
    """
    Domain-aware check (optional but recommended):
    - expects a dict possibly containing key 'AI' with 'selected' list
    - valid if there is at least one selected item with non-empty process_technologies
    """
    try:
        d = data or {}
        # tolerate both {'AI': {...}} and direct {...}
        ai = d.get("AI", d)
        selected = ai.get("selected", [])
        if not isinstance(selected, list) or len(selected) == 0:
            return False, "AI.selected is empty"
        # any item with non-empty process_technologies
        for item in selected:
            steps = (item or {}).get("process_technologies", [])
            if isinstance(steps, list) and len(steps) > 0:
                return True, ""
        return False, "No process_technologies found in any selected item"
    except Exception as e:
        return False, f"AI output shape invalid: {e}"



def validate_extracted_data(response_data: Any) -> tuple[bool, str, str]:
    # generic deep-empty
    if _deep_is_empty(response_data):
        return False, "extracted_data is null/empty", "empty_validation"
    # domain rule
    ok, why = _ai_output_is_valid(response_data)
    if not ok:
        return False, why, "ai_output_validation"
    return True, "", ""


# --- Validation helpers (add this block) If NULL for 19 Components------------------------------------
from typing import Any, Dict, Tuple, List

_EMPTY_STRINGS = {"", "na", "n/a", "none", "null", "-"}

def _is_empty_value(v: Any) -> bool:
    # Numbers/bool are considered present
    if isinstance(v, (int, float, bool)):
        return False
    # None
    if v is None:
        return True
    # Strings
    if isinstance(v, str):
        s = v.strip().lower()
        return s in _EMPTY_STRINGS
    # Containers
    if isinstance(v, (list, tuple, set, dict)):
        return len(v) == 0
    # Other objects → treat as present
    return False

def _count_empty_fields(obj: Dict[str, Any]) -> Tuple[int, int, List[str]]:
    total = len(obj)
    empty_keys: List[str] = []
    for k, v in obj.items():
        if _is_empty_value(v):
            empty_keys.append(k)
    return total, len(empty_keys), empty_keys


def validate_product_details_block(
    extracted_data: Any,
    *,
    max_empty_allowed: int = 11,
    min_non_empty_ratio: float | None = None,
) -> Tuple[bool, str, str]:
    try:
        root = extracted_data or {}
        details = root.get("product_details", [])
        if not isinstance(details, list) or len(details) == 0:
            return False, "product_details missing or empty", "product_details_validation"

        failures: List[str] = []
        for idx, item in enumerate(details):
            extracted = (item or {}).get("extracted", {})
            if not isinstance(extracted, dict) or len(extracted) == 0:
                failures.append(f"[{idx}] extracted missing/empty")
                continue

            total, empty_cnt, empty_keys = _count_empty_fields(extracted)
            non_empty = total - empty_cnt

            if empty_cnt >= (max_empty_allowed + 1):
                failures.append(
                    f"[{idx}] {empty_cnt}/{total} fields empty "
                    f"(>= {max_empty_allowed+1}); empty={empty_keys[:8]}..."
                )
                continue

            if min_non_empty_ratio is not None and total > 0:
                if (non_empty / total) < float(min_non_empty_ratio):
                    failures.append(
                        f"[{idx}] non-empty ratio {(non_empty/total):.2f} < {min_non_empty_ratio:.2f}"
                    )

        if failures:
            return False, " | ".join(failures)[:700], "product_details_validation"
        return True, "", ""
    except Exception as e:
        return False, f"validation error: {e}", "product_details_validation"




def build_payload_validated(request_data: Any, response_data: Any) -> Dict[str, Any]:
    ok, reason, stage = validate_extracted_data(response_data)
    if not ok:
        return build_failure_payload(request_data, reason_of_failure=reason, stage=stage)
    return build_success_payload(request_data, response_data)

def build_failure_if_empty(request_data: Any, response_data: Any) -> Dict[str, Any]:
    # alias if you prefer this name
    return build_payload_validated(request_data, response_data)


# --- Convenience senders (validated) if Null or Empty -----------------------------------------

def send_webhook_sync_validated(
    request_data: Any,
    response_data: Any,
    headers: Optional[Dict[str, str]] = None,
    url: Optional[str] = None,
):
    payload = build_payload_validated(request_data, response_data)
    return send_webhook_sync(payload, headers=headers, url=url)

async def send_webhook_async_validated(
    request_data: Any,
    response_data: Any,
    headers: Optional[Dict[str, str]] = None,
    url: Optional[str] = None,
):
    payload = build_payload_validated(request_data, response_data)
    return await send_webhook_async(payload, headers=headers, url=url)













# --- Payload builders -------------------------------------------------------




def build_success_payload(
    request_data: Any,
    response_data: Any,
) -> Dict[str, Any]:
    """
    Build the success payload for the webhook, matching the required structure.
    Handles both old BOMRequest and new NewBOMRequest structures.
    """
    # Try to extract file info from the request data
    excel_info = None
    pdf_info = None
    
    # Check if it's the new structure with categories
    if hasattr(request_data, 'categories') and request_data.categories:
        for category in request_data.categories:
            if hasattr(category, 'documents'):
                for doc in category.documents:
                    if hasattr(doc, 'doc_type') and hasattr(doc, 'url') and hasattr(doc, 'document_id'):
                        if doc.doc_type == "excel":
                            excel_info = {"url": doc.url, "document_id": doc.document_id}
                        elif doc.doc_type == "pdf":
                            pdf_info = {"url": doc.url, "document_id": doc.document_id}
    
    # Fallback to old structure
    if excel_info is None and hasattr(request_data, 'excel'):
        excel_obj = getattr(request_data, "excel", None)
        if excel_obj:
            excel_info = {
                "url": getattr(excel_obj, "url", None),
                "document_id": getattr(excel_obj, "document_id", None),
            }
    
    if pdf_info is None and hasattr(request_data, 'pdf'):
        pdf_obj = getattr(request_data, "pdf", None)
        if pdf_obj:
            pdf_info = {
                "url": getattr(pdf_obj, "url", None),
                "document_id": getattr(pdf_obj, "document_id", None),
            }
    
    # Validate product details block - returns (ok, reason, stage)
    ok, reason, stage = validate_product_details_block(
        response_data,
        max_empty_allowed=11,  # 12 ya usse zyada empty → fail
        # min_non_empty_ratio=0.45,  # optional: % threshold, chaho to enable
    )
    
    if not ok:
        # Flip to failure payload if validation fails
        return build_failure_payload(request_data, reason_of_failure=reason, stage=stage)
    

    return {
        "webhook_url": getattr(request_data, "webhook_url", None),
        "excel": excel_info,
        "pdf": pdf_info,
        "tracking_id": getattr(request_data, "tracking_id", None),
        "status": "success",
        "extracted_data": response_data,
        "reason_of_failure": None,
    }




def build_failure_payload(
    request_data: Any,
    reason_of_failure: Any,
    stage: str = "unknown",
) -> Dict[str, Any]:
    # Try to extract file info from the request data
    excel_info = None
    pdf_info = None

    if hasattr(request_data, "categories") and request_data.categories:
        for category in request_data.categories:
            if hasattr(category, "documents"):
                for doc in category.documents:
                    if hasattr(doc, "doc_type") and hasattr(doc, "url") and hasattr(doc, "document_id"):
                        if doc.doc_type == "excel":
                            excel_info = {"url": doc.url, "document_id": doc.document_id}
                        elif doc.doc_type == "pdf":
                            pdf_info = {"url": doc.url, "document_id": doc.document_id}

    if excel_info is None and hasattr(request_data, "excel"):
        excel_obj = getattr(request_data, "excel", None)
        if excel_obj:
            excel_info = {
                "url": getattr(excel_obj, "url", None),
                "document_id": getattr(excel_obj, "document_id", None),
            }

    if pdf_info is None and hasattr(request_data, "pdf"):
        pdf_obj = getattr(request_data, "pdf", None)
        if pdf_obj:
            pdf_info = {
                "url": getattr(pdf_obj, "url", None),
                "document_id": getattr(pdf_obj, "document_id", None),
            }
    # breakpoint()
    return {
        "webhook_url": getattr(request_data, "webhook_url", None),
        "excel": excel_info,
        "pdf": pdf_info,
        "tracking_id": getattr(request_data, "tracking_id", None),
        "status": "failure",
        "extracted_data": None,
        "reason_of_failure": {
            "stage": stage,
            "message": _safe_extract_message(reason_of_failure),
        },
    }



def build_startup_shutdown_payload(phase: str, ok: bool, detail: Optional[str] = None) -> Dict[str, Any]:
    return {
        "status": "startup" if phase == "startup" else "shutdown",
        "result": "ok" if ok else "failure",
        "detail": detail,
        "ts_ms": _now_ms(),
    }
