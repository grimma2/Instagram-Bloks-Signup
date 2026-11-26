"""Mailsac email plugin.

Same contract as the previous provider:
create_order -> inbox id + address
get_code -> one poll, pending until a 6-digit code arrives
cancel_order -> release that address
"""

from __future__ import annotations

import os
import secrets
from typing import Any, Optional
from urllib.parse import quote

from curl_cffi import requests as curl_requests

from email_api import extract_ig_code, http_json

API_KEY = os.environ.get("MY_MAIL_API_KEY", "").strip()
BASE = "https://mailsac.com/api"
DEFAULT_DOMAIN = "mailsac.com"


def _headers() -> dict:
    return {
        "Mailsac-Key": API_KEY,
        "Accept": "application/json",
    }


def _missing_key() -> dict:
    return {"ok": False, "error": "Set MY_MAIL_API_KEY in .env"}


def _path_email(email: str) -> str:
    return quote(email, safe="")


def _messages(payload: Any) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("messages", "content", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []


def _plain_text(email: str, message_id: str) -> str:
    resp = curl_requests.get(
        f"{BASE}/text/{_path_email(email)}/{quote(str(message_id), safe='')}",
        headers=_headers(),
        timeout=30,
    )
    if int(getattr(resp, "status_code", 0) or 0) >= 400:
        return ""
    return resp.text or ""


def create_order(
    site: str = "instagram.com",
    domain: Optional[str] = None,
    attempt: int = 0,
) -> dict:
    del site
    if not API_KEY:
        return _missing_key()

    domain_name = (
        domain or os.environ.get("MAIL_DOMAIN") or DEFAULT_DOMAIN
    ).strip().lstrip("@")
    local = f"ig{secrets.token_hex(6)}{int(attempt)}"
    email = f"{local}@{domain_name}"

    try:
        http_json(
            "POST",
            f"{BASE}/addresses/{_path_email(email)}",
            headers=_headers(),
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True, "order_id": email, "email": email}


def get_code(order_id: str) -> dict:
    if not API_KEY:
        return _missing_key()

    email = (order_id or "").strip()
    if not email:
        return {"ok": False, "pending": True}

    try:
        payload = http_json(
            "GET",
            f"{BASE}/addresses/{_path_email(email)}/messages",
            params={"limit": 10},
            headers=_headers(),
        )
    except Exception:
        return {"ok": False, "pending": True}

    for message in _messages(payload):
        if not isinstance(message, dict):
            continue
        subject = str(message.get("subject") or "")
        code = extract_ig_code(subject)
        if code:
            return {"ok": True, "code": code}
        message_id = message.get("_id")
        if not message_id:
            continue
        body = _plain_text(email, str(message_id))
        code = extract_ig_code(f"{subject}\n{body}")
        if code:
            return {"ok": True, "code": code}
    return {"ok": False, "pending": True}


def cancel_order(order_id: str) -> dict:
    if not API_KEY:
        return _missing_key()

    email = (order_id or "").strip()
    if not email:
        return {"ok": False, "error": "empty order id"}

    try:
        resp = curl_requests.delete(
            f"{BASE}/addresses/{_path_email(email)}",
            params={"deleteAddressMessages": "true"},
            headers=_headers(),
            timeout=30,
        )
        if int(getattr(resp, "status_code", 0) or 0) >= 400:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


EXPORTS = {
    "create_order": create_order,
    "get_code": get_code,
    "cancel_order": cancel_order,
}
