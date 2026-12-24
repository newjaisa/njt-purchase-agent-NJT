"""Non-blocking relay from the purchase agent to ERPNext's whatsapp_inbox (Chatwoot bridge)."""

from __future__ import annotations

import os
import re
import threading
import time

import httpx

from purchase_agent.config import get_secrets, get_settings

_DIGITS = re.compile(r"\D+")


def _relay_config() -> tuple[str, str] | None:
    """Return (erp_base_url, relay_key) if configured, else None."""
    secrets = get_secrets()
    key = secrets.whatsapp_inbox_relay_key.get_secret_value() if secrets.whatsapp_inbox_relay_key else ""
    if not key:
        return None
    settings = get_settings()
    base_url = (
        (settings.erp_pricing or {}).get("base_url")
        or secrets.erp_url
        or os.environ.get("ERP_BASE_URL")
        or ""
    ).strip().rstrip("/")
    if not base_url:
        return None
    return base_url, key


def _post_async(url: str, key: str, *, content: bytes | None = None, json_body: dict | None = None) -> None:
    def _send() -> None:
        try:
            headers = {"X-NJ-Relay-Key": key}
            if content is not None:
                headers["Content-Type"] = "application/json"
                httpx.post(url, content=content, headers=headers, timeout=8.0)
            else:
                httpx.post(url, json=json_body, headers=headers, timeout=8.0)
        except Exception:
            pass

    threading.Thread(target=_send, name="chatwoot-relay", daemon=True).start()


def relay_meta_event(body: str) -> None:
    """Forward a raw Meta webhook JSON body to ERPNext's receive_meta_event (non-blocking)."""
    cfg = _relay_config()
    if not cfg or not body:
        return
    base_url, key = cfg
    _post_async(
        f"{base_url}/api/method/nj_features.whatsapp_inbox.api.receive_meta_event",
        key,
        content=body.encode("utf-8"),
    )


def relay_bot_message(to: str, text: str, meta_message_id: str | None) -> None:
    """Forward an outbound bot reply to ERPNext's record_bot_message (non-blocking)."""
    cfg = _relay_config()
    if not cfg or not to or to.startswith("group:") or not text:
        return
    digits = _DIGITS.sub("", to)
    if len(digits) == 10:
        digits = f"91{digits}"
    if not digits:
        return
    base_url, key = cfg
    _post_async(
        f"{base_url}/api/method/nj_features.whatsapp_inbox.api.record_bot_message",
        key,
        json_body={
            "to": digits,
            "text": text,
            "meta_message_id": meta_message_id or "",
            "timestamp": int(time.time()),
        },
    )
