# --- Webhook Monitor (single-file refined) -----------------------------------
from __future__ import annotations

import os
import json
import asyncio
import atexit
import logging
from typing import Any, Dict, Optional, Tuple

import httpx

# Logger setup (safe if root has no handlers)
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=os.getenv("WEBHOOK_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
log = logging.getLogger("webhook.monitor")
log.propagate = False  # avoid double logs if root handlers exist

# Clean URL (no trailing quote)
DEFAULT_WEBHOOK_URL = os.getenv(
    "WEBHOOK_URL",
    "https://new-product-service-dev.greenstory.ca/api/2025-08/product-automation/handle-response-from-ai",
)

ASYNC_TIMEOUT_S = float(os.getenv("WEBHOOK_ASYNC_TIMEOUT_S", "8"))
ASYNC_CONNECT_TIMEOUT_S = float(os.getenv("WEBHOOK_ASYNC_CONNECT_TIMEOUT_S", "3"))
BODY_PREVIEW_LIMIT = int(os.getenv("BODY_PREVIEW_LIMIT", "800"))

# Singleton holder
_MONITOR: "WebhookMonitor" | None = None
_MONITOR_LOCK = asyncio.Lock()

def _preview(s: str, limit: int = BODY_PREVIEW_LIMIT) -> str:
    s = (s or "").strip().replace("\n", " ")
    return s[:limit]

def _extract_fields(body: Any) -> Tuple[Optional[str], Optional[str], Optional[str], str]:
    """
    Returns: (status, message, reason_of_failure, raw_preview)
    """
    status = None
    message = None
    rof = None
    if isinstance(body, dict):
        status = (body.get("status") or body.get("result") or body.get("state"))
        message = (body.get("message") or body.get("detail") or body.get("error") or body.get("msg"))
        rof = body.get("reason_of_failure") or body.get("reason")
        raw_preview = _preview(json.dumps(body, ensure_ascii=False))
    else:
        raw_preview = _preview(str(body))
    return status, message, rof, raw_preview

class WebhookMonitor:
    def __init__(self, base_url: str = DEFAULT_WEBHOOK_URL):
        self.base_url = base_url
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(ASYNC_TIMEOUT_S, connect=ASYNC_CONNECT_TIMEOUT_S),
            headers={"content-type": "application/json"},
        )

    @classmethod
    async def get(cls) -> "WebhookMonitor":
        global _MONITOR
        if _MONITOR is None:
            async with _MONITOR_LOCK:
                if _MONITOR is None:
                    _MONITOR = cls()
        return _MONITOR

    async def send(
        self,
        payload: Dict[str, Any],
        url: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
            Posts payload and logs a one-line summary every time.
            Returns a structured dict with key fields and raw body.
        """
        target = url or self.base_url
        hdrs = {"content-type": "application/json", **(headers or {})}
        body_json = json.dumps(payload, ensure_ascii=False)

        try:
            resp = await self._client.post(target, content=body_json.encode("utf-8"), headers=hdrs)
            status_code = resp.status_code
            try:
                body = resp.json()
            except Exception:
                raw = await resp.aread()
                body = raw.decode("utf-8", errors="replace")

            status, message, rof, preview = _extract_fields(body)
            log.info(
                "code=%s status=%r reason_of_failure=%r message=%r body=%s url=%s",
                status_code, status, rof, (message or ""), preview, target,
            )
            return {
                "ok": 200 <= status_code < 300,
                "status_code": status_code,
                "status": status,
                "reason_of_failure": rof,
                "message": message,
                "body": body,
            }
        except Exception as e:
            log.exception("webhook post failed url=%s", target)
            return {
                "ok": False,
                "status_code": 0,
                "status": None,
                "reason_of_failure": str(e),
                "message": None,
                "body": None,
            }

    async def aclose(self):
        try:
            await self._client.aclose()
        except Exception:
            pass

@atexit.register
def _close_monitor_sync():
    m = globals().get("_MONITOR")
    if m is not None:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(m.aclose())
            else:
                loop.run_until_complete(m.aclose())
        except Exception:
            pass

# Convenience helper
async def post_webhook_and_log(
    payload: Dict[str, Any],
    url: Optional[str] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    mon = await WebhookMonitor.get()
    return await mon.send(payload, url=url, headers=headers)



# --- Optional: simple status poller -----------------------------------------
async def poll_webhook_status(url: str = DEFAULT_WEBHOOK_URL, interval_s: float = 3.0, print_on_change: bool = False):
    client = await WebhookMonitor.get()
    last_fp: Optional[str] = None
    while True:
        try:
            headers = {
                "authorization": "Bearer eyJraWQiOiJrYldmemY5dHlYRUJqV2hkdHQxb2hHWk5KbnhoOWFJRVlZMnhQRTV0cTNVPSIsImFsZyI6IlJTMjU2In0.eyJzdWIiOiIzODhlMzIxNy05NTBkLTRmZWMtYWUwNi1jMDZhYjg2NzQyNDkiLCJjb2duaXRvOmdyb3VwcyI6WyJpbnRlcm5hbFwvY3VzdG9tZXItcG9ydGFsIiwiaW50ZXJuYWxcL2dzLWFwcC1hZG1pbiIsImludGVybmFsXC9ncy1hZG1pbiIsImN1c3RvbWVyLXBvcnRhbFwvYWRtaW4iLCJsY2FcL2FuYWx5c3QiLCJncy1hcHAtYWRtaW5cL2dzLWFkbWluIiwiaW50ZXJuYWxcL2xjYSJdLCJpc3MiOiJodHRwczpcL1wvY29nbml0by1pZHAuYXAtc291dGgtMS5hbWF6b25hd3MuY29tXC9hcC1zb3V0aC0xX1p6OEFOTmwzcCIsImNsaWVudF9pZCI6IjZ1NDM0azhjdTFqYWRucWI5NWExb282aTFmIiwiZXZlbnRfaWQiOiI2OTI0NDk1Mi03Y2RiLTQzNzgtYmI1Ny1mMWIwNGVmZWM2MWIiLCJ0b2tlbl91c2UiOiJhY2Nlc3MiLCJzY29wZSI6ImF3cy5jb2duaXRvLnNpZ25pbi51c2VyLmFkbWluIiwiYXV0aF90aW1lIjoxNzYyNDA2NjIzLCJleHAiOjE3NjI0OTMwMjMsImlhdCI6MTc2MjQwNjYyMywianRpIjoiN2E1ZmQwMjctNGU3ZC00N2RmLTg0OGMtMzJjN2RmODY4MWZiIiwidXNlcm5hbWUiOiJhbmlydWRoQGdyZWVuc3RvcnkuaW8ifQ.omMcdo296TXOzjulbujyns-1rf06q9cynNec9uB6KLU5_JyVQq7ulALFSWqU1zxLQfSsccfUQHNMkRL4nn4PC-9o6ukNWeyFKydfyCi3DudTBqWl2-eVYPeqbf9AITN9gULUqyJKG483BB_yRQ8FzrLO0VxSJr587eGOFyA4alXe3l0c8tLGwCimrAYoDDj2u0eAYeBCtKQZYKosXf_RbQ7mJZNH7Tf9moZSiWCt0_VM4DCRMHLX-ew7gdfRelwDTiauj0zsNISXLgFqTFwtMGoWce7NQ1WppHY4zU6iCUv917VP4RknYM0Xgtz7EmRMARa7GdALNNMAvL0ldMzxXg",
                "gs-id-token": "eyJraWQiOiJaQVF3OFQ3cllKNjFoam5lVzZtVGFiaDZoQmJrc1psOGtoUmhnaXN4dTl3PSIsImFsZyI6IlJTMjU2In0.eyJzdWIiOiIzODhlMzIxNy05NTBkLTRmZWMtYWUwNi1jMDZhYjg2NzQyNDkiLCJjb2duaXRvOmdyb3VwcyI6WyJpbnRlcm5hbFwvY3VzdG9tZXItcG9ydGFsIiwiaW50ZXJuYWxcL2dzLWFwcC1hZG1pbiIsImludGVybmFsXC9ncy1hZG1pbiIsImN1c3RvbWVyLXBvcnRhbFwvYWRtaW4iLCJsY2FcL2FuYWx5c3QiLCJncy1hcHAtYWRtaW5cL2dzLWFkbWluIiwiaW50ZXJuYWxcL2xjYSJdLCJlbWFpbF92ZXJpZmllZCI6dHJ1ZSwiaXNzIjoiaHR0cHM6XC9cL2NvZ25pdG8taWRwLmFwLXNvdXRoLTEuYW1hem9uYXdzLmNvbVwvYXAtc291dGgtMV9aejhBTk5sM3AiLCJjb2duaXRvOnVzZXJuYW1lIjoiYW5pcnVkaEBncmVlbnN0b3J5LmlvIiwiY3VzdG9tOmNvbXBhbnlfaWQiOiIxMDMiLCJjdXN0b206Y29tcGFueSI6IkRlbW8gY29tcGFueSIsImF1ZCI6IjZ1NDM0azhjdTFqYWRucWI5NWExb282aTFmIiwiZXZlbnRfaWQiOiI2OTI0NDk1Mi03Y2RiLTQzNzgtYmI1Ny1mMWIwNGVmZWM2MWIiLCJ0b2tlbl91c2UiOiJpZCIsImF1dGhfdGltZSI6MTc2MjQwNjYyMywiZXhwIjoxNzYyNDkzMDIzLCJpYXQiOjE3NjI0MDY2MjMsImVtYWlsIjoiYW5pcnVkaEBncmVlbnN0b3J5LmlvIn0.cXrKK52HCpdIRu60Yb-xZYtUs81pG_5Ti5uBz-PU2MpuMB1iTrkvwyzfZFYwCOhXpR3YO9DnFnIItt4FTc-V8gcWrbomwWD-a9C-ikjMeWWskq1Xmvc58Q1luH5L4JVFvKjTq5IR865s_obrEkN88dYw-wx739YKzmfm2MEKIMcYaKRmHDHS-6b863nNnDXbaxQeFVu18QWIKHHxgW3tWeduxjdgesGeILaoDOlCr7Z2FZQTMmZ1OK_7ofYmziC-TagVPZriPhBlAnP3l2peUDt6qfRJkIgc4HbUesTpMaZ4MeB4SFKJzDWsLSoQvgb_48rjrcPuECJNGajzejhwxA",
                "gs-refresh-token": "eyJjdHkiOiJKV1QiLCJlbmMiOiJBMjU2R0NNIiwiYWxnIjoiUlNBLU9BRVAifQ.A-a6jJIHpzdRA4NjegDLnh04oBt-Kh63FC-lC7DsNWdVj-0nIJ4zSyHrhy6Ov4Enw9yNkRQTV06dqm_ya-kousrwwsVj51ofOJFT80vqGttjyZsc5DqYuFN9UKUVuBj5KORgUsXyx2_4YXB3fl5Rr2R7DZ1kabwLDgtgvTyW0MeocSCxd67nn4LJdKslmxZ-j_EdiUhd-U9m_KBmrNnVHxoK7hFz-8dn1M8dV6a0TbS8s2BNVCqA0AnzOgQAhQV4ILgD8tBGSXpOyKsEgPDofzmuIjWLlpVW6miCAP-KTAan0yp4lIwvHun_gLk7MxQHadN2aG6cw879gdjy0b9iWw.DlUXm88Du3L-MykV.7S4S3hN8ZczAOtiR5CzX3srpNB4NOAo_4uW-0vIFkgg65clZw5DVAeXaMNKcY-TrN1z-BXNZ8QU7CYV-KivzSDP83F_d3HCVgslto6BXJxiIGqanSQUbrBY_Nv-Ul4XQsGraM7z9YmTCzBptGYfRFXFlxQkNSCQ4ovW_l0TUzHgtT_rUFcMS-CHt_u0-8cAltjht6_MOJOYQkqyY5vf1FaNP_ohlKZPX8ePggCcCHNy96ruT6ZNAcAJm8HIRX4Zh7-tYuBPYXva1EvoE0DZoxnieNrlzmyS4cVX3Q41G_g-8hZwEClUbIxccpLxaENV2a5BQYiMxVGzqhQiDdT1ACXet1aK_cgvB6jin9o19-lTcSVBETQgUnoIXeowKtdbOCbMly8H7cBKkooxarwNRDNigGswdUDIjgCLb0dwQBp40EqupckT-F6-nfI-LTfyeqA_kyKci3LQ708NYgGOcDYJMu5opJJK47xWFL3WSojPZwmAAbO7iB5trvbBrBb_zmYOYbXqSjpfQfK_stYZmSFv_aKhpaCThPuYBNbGBFi8ZvqxhnGQ5rR4YkSesV52HiVf7dtfeHyMShcEOFab4Nh3feumY--OKlsFbLEsMkls415S6ach0OrABXKfzMAWFv4VyceQRrxY2XZHL_teuxddNepx8glriQa45X4Jvyd8jxVivu9eoXA6Hv48y127eTK59DBUH1k7Iyn7Uuh1ub_fXLEUvZgN53YfmGm8XvaiQsQ3Ksiq8-ZsKQ6b8DeDgakwW6JEuhFF0Z6cn8_BlBRA9DNCHM7nbErY_AEY-BUBKzoW0jlhePwzthvxflyi_IG-Yc85p4ynBiV85j5hva81b3u_9uZEqnjoMdqodEtwtvJqFOMRuogQPx058ypYhjc3xZ-oAWu4gLSei4NFgPC1iLziUGSnKCiKwYk1gtK8HkR1M6U5z6reV82nWiVEwr2In_IAXOAmW9Em2VYNOU7Dnl7xJ4KC6cYEJz3r4Ly3eykDWixocuCJw23IQHSUzdRDnKQHppsfkHZ_b8I7FJWqqz8Fix10ks3SBRTGHUaiY44fY40MMUTAIxx-yDHqr0q1CXP681Zn4g-1NILaUblV_4I-Wfyfgiy8YoZpDhtJNt5Mf4ctfT__dbZVNtlKxMDn1fDUCOeXCHsONgjdpgoxi1CmWhXfffIQbaCSOQOOkR6mkiojYu_KKyNblccaYSQjuLru9vmx5EL1yg1dcKaMQWbqwdn2pxCQRonBedbFqfULf0De__ne26MAHWstv4l6RtVeo-SRLuEQf3KEQgar-3srZ4uD_l4VNFRo.TCKMZh2mGEOb1ypfYeZGOg",
                "content-type": "application/json",
                "user-agent": "webhook-reporter/1.0"
            }
            # reuse underlying client through monitor for connection pooling
            resp = await client._client.get(url, headers=headers)
            code = resp.status_code
            try:
                body = resp.json()
                from json import dumps as _dumps
                pretty = _dumps(body, ensure_ascii=False, indent=2)
                print(f"[webhook-monitor] 200 body(json):\n{pretty}", flush=True)
            except Exception:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                print(f"[webhook-monitor] 200 body(text): {body[:1200]}", flush=True)

            fp = json.dumps(body, sort_keys=True, ensure_ascii=False) if isinstance(body, dict) else str(body)
            if (not print_on_change) or fp != last_fp:
                status, message, rof, preview = _extract_fields(body)
                log.info("poll code=%s status=%r reason_of_failure=%r message=%r body=%s url=%s",
                         code, status, rof, (message or ""), preview, url)
                last_fp = fp
        except Exception:
            log.exception("poll error url=%s", url)
        await asyncio.sleep(interval_s)

if __name__ == "__main__":
    try:
        asyncio.run(poll_webhook_status())
    except KeyboardInterrupt:
        log.info("poll stopped by user")
