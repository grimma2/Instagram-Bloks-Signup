"""Tigrmail inbox plugin.

create_order -> POST /v1/inboxes
get_code / wait_for_code -> GET /v1/messages (server holds the call for up to 3 minutes)
cancel_order -> no-op; the API has no inbox delete

Docs: https://console.tigrmail.com/docs-api
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

from curl_cffi import requests as curl_requests

from email_api import extract_ig_code

logger = logging.getLogger(__name__)

API_KEY = os.environ.get("TIGRMAIL_API_KEY", "").strip()
BASE = "https://api.tigrmail.com"
# The messages endpoint blocks until a mail arrives or about 3 minutes pass.
LONG_POLL_SECONDS = 180


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {API_KEY}",
        "Accept": "application/json",
    }


def _missing_key() -> dict:
    return {"ok": False, "error": "Set TIGRMAIL_API_KEY in .env"}


def _request(
    method: str,
    path: str,
    *,
    params: Optional[dict] = None,
    json_body: Optional[dict] = None,
    timeout: float = 30,
) -> tuple[int, Any]:
    resp = curl_requests.request(
        method.upper(),
        f"{BASE}{path}",
        params=params,
        json=json_body,
        headers=_headers(),
        timeout=timeout,
    )
    status = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = {"error": (resp.text or "")[:240]}
    return status, data


def _error_text(data: Any, status: int) -> str:
    if isinstance(data, dict):
        text = str(data.get("error") or data.get("message") or "").strip()
        code = str(data.get("code") or "").strip()
        if text and code:
            return f"{code}: {text}"
        if text or code:
            return text or code
    return f"HTTP {status}"


def _is_no_message(status: int, data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    code = str(data.get("code") or "").strip().lower()
    text = str(data.get("error") or data.get("message") or "").strip().lower()
    if code == "no_message":
        return True
    return status >= 400 and "no new message" in text


def create_order(
    site: str = "instagram.com",
    domain: Optional[str] = None,
    attempt: int = 0,
) -> dict:
    del site, attempt
    if not API_KEY:
        return _missing_key()

    domain_name = (domain or os.environ.get("MAIL_DOMAIN") or "").strip().lstrip("@")
    params = {"domain": domain_name} if domain_name else None
    try:
        status, data = _request("POST", "/v1/inboxes", params=params, json_body={})
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    if status >= 400 or not isinstance(data, dict):
        return {"ok": False, "error": _error_text(data, status)}

    inbox = str(data.get("inbox") or "").strip()
    if not inbox:
        return {"ok": False, "error": f"Tigrmail did not return an inbox: {data!r}"}
    return {"ok": True, "order_id": inbox, "email": inbox}


def _message_text(message: dict) -> tuple[str, str]:
    subject = str(message.get("subject") or "")
    body = message.get("body") or message.get("text") or ""
    if isinstance(body, list):
        body = "\n".join(str(part) for part in body)
    return subject, str(body)


def _poll(inbox: str, *, timeout: float, exclude: Optional[set] = None) -> dict:
    if not API_KEY:
        return _missing_key()

    email = (inbox or "").strip()
    if not email:
        return {"ok": False, "pending": True, "error": "empty inbox"}

    try:
        status, data = _request(
            "GET",
            "/v1/messages",
            params={"inbox": email},
            timeout=max(timeout, 5) + 15,
        )
    except Exception as exc:
        logger.warning("tigrmail poll failed for %s: %s", email, exc)
        return {"ok": False, "pending": True, "error": str(exc)}

    if _is_no_message(status, data):
        return {"ok": False, "pending": True}

    if status >= 400 or not isinstance(data, dict):
        return {"ok": False, "pending": False, "error": _error_text(data, status)}

    message = data.get("message")
    if not isinstance(message, dict):
        return {"ok": False, "pending": True}

    subject, body = _message_text(message)
    sender = str(message.get("from") or "")
    code = extract_ig_code(f"{subject}\n{body}", exclude=exclude)
    if code:
        logger.info(
            "tigrmail message for %s from %s subject %r code %s",
            email,
            sender or "?",
            subject,
            code,
        )
        return {"ok": True, "code": code}

    preview = " ".join(body.split())[:180]
    logger.warning(
        "tigrmail message for %s from %s subject %r has no 6-digit code. body: %s",
        email,
        sender or "?",
        subject,
        preview,
    )
    return {
        "ok": False,
        "pending": False,
        "error": f"message arrived without a 6-digit code (subject={subject!r})",
    }


def get_code(order_id: str) -> dict:
    return _poll(order_id, timeout=LONG_POLL_SECONDS)


def wait_for_code(
    order_id: str,
    timeout: int = 180,
    interval: Optional[float] = None,
    exclude_codes: Optional[list] = None,
) -> dict:
    del interval
    exclude = set(exclude_codes or [])
    deadline = time.time() + max(int(timeout), 1)
    while time.time() < deadline:
        remaining = deadline - time.time()
        result = _poll(
            order_id,
            timeout=min(remaining, LONG_POLL_SECONDS),
            exclude=exclude,
        )
        if result.get("ok") and result.get("code"):
            return result
        if result.get("error") and not result.get("pending"):
            return result
        if time.time() >= deadline:
            break
    return {"ok": False, "pending": True}


def cancel_order(order_id: str) -> dict:
    del order_id
    if not API_KEY:
        return _missing_key()
    return {"ok": True}


EXPORTS = {
    "create_order": create_order,
    "get_code": get_code,
    "wait_for_code": wait_for_code,
    "cancel_order": cancel_order,
}
