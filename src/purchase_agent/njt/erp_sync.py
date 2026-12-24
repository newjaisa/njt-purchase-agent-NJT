"""Sync WhatsApp messages and Traders between njt-purchase-agent-NJT and NJT's ERP."""
from __future__ import annotations

import json
import re
from typing import Any

import httpx

from purchase_agent.config import Settings, get_secrets

SYNC_METHOD_PREFIX = "/api/method/nj_features.purchase.agent_sync."
BOT_API_PREFIX = "/api/method/nj_features.purchase.bot_api."
_CURSOR_KEY = "last_erp_msg_rowid"


def _erp_client_config(s: Settings) -> tuple[dict[str, str] | None, str, float]:
    headers = _erp_headers()
    erp_cfg = s.erp_pricing if isinstance(s.erp_pricing, dict) else vars(s.erp_pricing)
    base_url = (erp_cfg.get("base_url") or "").strip().rstrip("/")
    timeout = float(erp_cfg.get("timeout_seconds") or 8)
    return headers, base_url, timeout


def _post_bot_api(
    s: Settings,
    method: str,
    data: dict[str, Any] | None = None,
    transport: httpx.BaseTransport | None = None,
    min_timeout: float = 0.0,
) -> dict[str, Any]:
    headers, base_url, timeout = _erp_client_config(s)
    if min_timeout > timeout:
        timeout = min_timeout
    if not headers or not base_url:
        return {"ok": False, "skipped": True}
    url = f"{base_url}{BOT_API_PREFIX}{method}"
    with httpx.Client(timeout=timeout, transport=transport) as client:
        resp = client.post(url, data=data or {}, headers=headers)
        resp.raise_for_status()
        msg = resp.json().get("message")
        return msg if isinstance(msg, dict) else {"ok": True, "message": msg}


def get_bot_data_source(
    s: Settings,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Read Purchase Settings.bot_data_source from ERP; fallback safely to 'Sheets Only'."""
    try:
        ctrl = _post_bot_api(s, "get_controls", transport=transport)
        mode = str(ctrl.get("bot_data_source") or "").strip()
        if mode in ("Sheets Only", "Sheets + ERP Mirror", "ERP Primary"):
            return mode
    except Exception:
        pass
    return "Sheets Only"


def _erp_headers() -> dict[str, str] | None:
    key = get_secrets().erp_mcp_api_key
    if not key:
        return None
    val = key.get_secret_value()
    return {"X-Purchase-Agent-Key": val, "X-Bot-Key": val}


def _phone_from_chat_id(chat_id: str) -> str:
    digits = re.sub(r"\D", "", chat_id or "")
    return digits


def _get_conn(db_obj: Any):
    return getattr(db_obj, "db", None) or getattr(db_obj, "conn", None)


def push_messages_to_erp(
    s: Settings,
    db: Any,
    batch_size: int = 50,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, int]:
    """Push newly recorded WhatsApp messages from SQLite to ERP's Agent Activity Log."""
    headers = _erp_headers()
    erp_cfg = s.erp_pricing if isinstance(s.erp_pricing, dict) else vars(s.erp_pricing)
    base_url = (erp_cfg.get("base_url") or "").strip().rstrip("/")
    timeout = float(erp_cfg.get("timeout_seconds") or 8)
    conn = _get_conn(db)
    if not headers or not base_url or conn is None:
        return {"pushed": 0, "skipped": 0}

    conn.execute("CREATE TABLE IF NOT EXISTS erp_sync_state (key TEXT PRIMARY KEY, value TEXT)")
    row = conn.execute("SELECT value FROM erp_sync_state WHERE key = ?", (_CURSOR_KEY,)).fetchone()
    last_rowid = int(row[0]) if row and row[0] else 0

    rows = conn.execute(
        """
        SELECT rowid, message_id, chat_id, sent_at, direction, body
        FROM messages
        WHERE rowid > ?
        ORDER BY rowid ASC
        LIMIT ?
        """,
        (last_rowid, batch_size),
    ).fetchall()
    if not rows:
        return {"pushed": 0, "skipped": 0}

    payload_msgs = []
    max_rowid = last_rowid
    for rowid, msg_id, chat_id, sent_at, direction, body_json in rows:
        max_rowid = max(max_rowid, int(rowid))
        if "@g.us" in (chat_id or ""):
            continue
        try:
            body = json.loads(body_json or "{}")
        except ValueError:
            body = {}
        text = (body.get("text") or "").strip()
        media_url = ""
        attachments = body.get("attachments") or []
        if attachments and isinstance(attachments, list):
            media_url = str(attachments[0].get("drive_url") or attachments[0].get("url") or "")
        if not text and not media_url:
            continue

        dir_norm = "Inbound" if str(direction or "").lower() in ("in", "inbound") else "Outbound"
        phone = str(body.get("from_number") or _phone_from_chat_id(chat_id))
        payload_msgs.append(
            {
                "external_id": msg_id,
                "phone": phone,
                "sender_name": body.get("sender_name") or "",
                "direction": dir_norm,
                "source": "trader" if dir_norm == "Inbound" else ("buyer" if body.get("is_echo") else "agent"),
                "message": text,
                "media_url": media_url,
                "timestamp": (sent_at or "").replace("T", " ")[:19],
            }
        )

    if payload_msgs:
        url = f"{base_url}{SYNC_METHOD_PREFIX}ingest_whatsapp_messages"
        with httpx.Client(timeout=timeout, transport=transport) as client:
            resp = client.post(url, data={"messages": json.dumps(payload_msgs)}, headers=headers)
            resp.raise_for_status()

    conn.execute(
        "INSERT OR REPLACE INTO erp_sync_state (key, value) VALUES (?, ?)",
        (_CURSOR_KEY, str(max_rowid)),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    return {"pushed": len(payload_msgs), "skipped": len(rows) - len(payload_msgs)}


def sync_traders_to_erp(
    s: Settings,
    traders: list[dict[str, Any]],
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Push Traders tab flags (`agent_enabled`, `opted_in`, `auto_counter`, `lot_seller`, `language`) to ERP."""
    headers = _erp_headers()
    erp_cfg = s.erp_pricing if isinstance(s.erp_pricing, dict) else vars(s.erp_pricing)
    base_url = (erp_cfg.get("base_url") or "").strip().rstrip("/")
    timeout = float(erp_cfg.get("timeout_seconds") or 8)
    if not headers or not base_url or not traders:
        return {"ok": False, "updated": 0, "created": 0}

    url = f"{base_url}{SYNC_METHOD_PREFIX}sync_traders"
    with httpx.Client(timeout=timeout, transport=transport) as client:
        resp = client.post(url, data={"traders": json.dumps(traders)}, headers=headers)
        resp.raise_for_status()
        return resp.json().get("message") or {"ok": True}


def mirror_trader_groups_to_erp(
    s: Settings,
    groups: list[dict[str, Any]],
    transport: httpx.BaseTransport | None = None,
) -> dict[str, int]:
    """Mirror Trader Groups rows to ERP Trader Group DocType."""
    headers, base_url, _ = _erp_client_config(s)
    if not headers or not base_url or not groups:
        return {"synced": 0, "errors": 0}
    synced = 0
    errors = 0
    for g in groups:
        gid = str(g.get("group_id") or "").strip()
        if not gid:
            continue
        item_groups = g.get("item_groups")
        if item_groups is None:
            igs = [k for k in ("laptop", "desktop", "mac", "chromebook", "aio") if str(g.get(k) or "").strip().lower() in ("1", "true", "yes")]
            item_groups = ", ".join(igs)
        payload = {
            "group_id": gid,
            "group_name": g.get("group_name") or gid,
            "trader_numbers": g.get("trader_numbers") or "",
            "njt_members": g.get("njt_members") or "",
            "invite_link": g.get("invite_link") or "",
            "members_joined": g.get("members_joined") or 0,
            "opted_in": 1 if str(g.get("opted_in") or "").strip().lower() in ("1", "true", "yes") else 0,
            "pilot": 1 if str(g.get("pilot") or "").strip().lower() in ("1", "true", "yes") else 0,
            "agent_enabled": 1 if str(g.get("agent_enabled") or "").strip().lower() in ("1", "true", "yes") else 0,
            "lot_seller": 1 if str(g.get("lot_seller") or "").strip().lower() in ("1", "true", "yes") else 0,
            "auto_counter": 1 if str(g.get("auto_counter") or "").strip().lower() in ("1", "true", "yes") else 0,
            "language": g.get("language") or "",
            "paused_until": g.get("paused_until") or "",
            "item_groups": item_groups,
            "notes": g.get("notes") or "",
        }
        try:
            _post_bot_api(s, "upsert_trader_group", data=payload, transport=transport)
            synced += 1
        except Exception:
            errors += 1
    return {"synced": synced, "errors": errors}


def _lookup_thread_id(conn: Any, record_id: str) -> str:
    if conn is None or not record_id:
        return ""
    try:
        row = conn.execute("SELECT thread_id FROM offers WHERE offer_id = ? LIMIT 1", (record_id,)).fetchone()
        return str(row[0] or "") if row else ""
    except Exception:
        return ""


def mirror_records_to_erp(
    s: Settings,
    records: list[Any],
    transport: httpx.BaseTransport | None = None,
    store: Any = None,
) -> dict[str, int]:
    """Mirror parsed offer/lot Records to ERP Purchase Bid via bot_api.upsert_lot_bid."""
    headers, base_url, _ = _erp_client_config(s)
    if not headers or not base_url or not records:
        return {"synced": 0, "errors": 0}
    conn = _get_conn(store) if store is not None else None
    synced = 0
    errors = 0
    for rec in records:
        d = rec.model_dump() if hasattr(rec, "model_dump") else dict(rec)
        if d.get("offer_status") == "superseded" or d.get("sheet_hidden"):
            continue
        phone = _phone_from_chat_id(str(d.get("trader_phone") or d.get("sender_phone") or d.get("chat_id") or ""))
        item = str(d.get("item") or d.get("config") or "").strip()
        if not phone or not item:
            continue
        gst_raw = str(d.get("gst_terms") or "").lower()
        billing_mode = "Cash" if any(k in gst_raw for k in ("non", "cash", "without")) else "GST"
        line = {
            "claimed_item": item,
            "claimed_config": str(d.get("config") or item),
            "grade": str(d.get("condition") or "Either"),
            "qty": d.get("qty") or 1,
            "rate": d.get("their_price") or d.get("their_price_inr") or 0,
            "billing_mode": billing_mode,
            "floor": d.get("floor") or 0,
            "target": d.get("target") or d.get("target_price") or d.get("target_inr") or 0,
            "ceiling": d.get("ceiling") or 0,
        }
        rec_id = str(d.get("record_id") or "")
        thread_id = str(d.get("thread_id") or "") or _lookup_thread_id(conn, rec_id)
        payload = {
            "phone": phone,
            "billing_mode": billing_mode,
            "lines": json.dumps([line]),
            "source_message_id": thread_id or rec_id or d.get("message_id") or d.get("offer_id") or "",
            "offer_tags": d.get("flags") or "",
        }
        try:
            res = _post_bot_api(s, "upsert_lot_bid", data=payload, transport=transport, min_timeout=30.0)
            synced += 1
            bid_name = (res or {}).get("bid") if isinstance(res, dict) else None
            outcome = str(d.get("outcome") or "").strip().lower()
            if bid_name and outcome in ("winning", "won", "lost", "rejected"):
                mapped = "Approved" if outcome in ("winning", "won") else "Rejected"
                try:
                    _post_bot_api(
                        s,
                        "update_bid_outcome",
                        data={
                            "bid_name": bid_name,
                            "status": mapped,
                            "notes": str(d.get("reason") or ""),
                            "offer_tags": str(d.get("flags") or ""),
                        },
                        transport=transport,
                        min_timeout=20.0,
                    )
                except Exception as exc:
                    print(f"erp sync: update_bid_outcome failed ({type(exc).__name__}: {exc})")
        except Exception as exc:
            resp_obj = getattr(exc, "response", None)
            body_txt = resp_obj.text[:400] if resp_obj is not None and getattr(resp_obj, "text", None) else ""
            print(f"erp sync: upsert_lot_bid failed ({type(exc).__name__}: {exc}) {body_txt}")
            errors += 1
    return {"synced": synced, "errors": errors}


def mirror_reviews_to_erp(
    s: Settings,
    reviews: list[dict[str, Any]],
    transport: httpx.BaseTransport | None = None,
) -> dict[str, int]:
    """Mirror Approval / Question / Escalation items to ERP Agent Review."""
    headers, base_url, _ = _erp_client_config(s)
    if not headers or not base_url or not reviews:
        return {"synced": 0, "errors": 0}
    synced = 0
    errors = 0
    for r in reviews:
        payload = {
            "review_type": r.get("review_type") or "Approval",
            "phone_number": _phone_from_chat_id(str(r.get("phone_number") or r.get("trader_phone") or "")),
            "reason": r.get("reason") or "",
            "summary": r.get("summary") or "",
            "next_step": r.get("next_step") or "",
            "action": r.get("action") or "",
            "mode": r.get("mode") or "",
            "channel": r.get("channel") or "",
            "draft_text": r.get("draft_text") or "",
        }
        try:
            _post_bot_api(s, "create_review", data=payload, transport=transport)
            synced += 1
        except Exception:
            errors += 1
    return {"synced": synced, "errors": errors}


def fetch_erp_tabs(
    s: Settings,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Read Control, Traders, Trader Groups, Approve Replies, and FAQ from ERP for ERP Primary mode."""
    from purchase_agent.njt.decide import CONTROL, FAQ_TAB, LOTS, PENDING_REPLIES, TRADER_GROUPS_TAB

    ctrl = _post_bot_api(s, "get_controls", transport=transport) or {}
    traders_res = _post_bot_api(s, "get_traders", transport=transport) or {}
    groups_res = _post_bot_api(s, "get_trader_groups", data={"only_enabled": 0}, transport=transport) or {}
    approved_res = _post_bot_api(s, "fetch_approved", transport=transport) or {}
    faq_res = _post_bot_api(s, "get_faq", transport=transport) or {}

    sending = "true" if ctrl.get("agent_sending_enabled") else "false"
    trader_rows = []
    for t in (traders_res.get("traders") or []):
        row = dict(t)
        row["phone"] = str(t.get("phone") or t.get("trader_phone") or "").strip()
        row["name"] = str(t.get("name") or t.get("trader") or "").strip()
        lang_raw = str(t.get("language") or "").strip().lower()
        if lang_raw in ("hi", "hinglish", "hindi"):
            row["language"] = "hinglish"
        elif lang_raw in ("en", "english"):
            row["language"] = "english"
        trader_rows.append(row)

    approved_rows = []
    for r in (approved_res.get("approved") or []):
        phone_val = r.get("phone_number") or r.get("trader_phone") or ""
        text_val = r.get("text_to_send") or r.get("draft_text") or ""
        approved_rows.append({
            "reply_id": r.get("name") or "",
            "trader_phone": phone_val,
            "chat_id": phone_val,
            "draft_text": text_val,
            "text": text_val,
            "approve": "true",
        })

    faq_rows = []
    for f in (faq_res.get("faqs") or []):
        faq_rows.append({
            "question": f.get("question") or "",
            "answer": f.get("answer") or "",
            "answer_hinglish": f.get("answer_hinglish") or "",
            "active": "true",
        })

    return {
        CONTROL.name: [{"sending_enabled": sending}],
        "Traders": trader_rows,
        TRADER_GROUPS_TAB: list(groups_res.get("groups") or []),
        PENDING_REPLIES.name: approved_rows,
        FAQ_TAB: faq_rows,
        LOTS: [],
    }


def run_shadow_mirror(
    s: Settings,
    store: Any,
    records: list[Any] | None = None,
    traders: list[dict[str, Any]] | None = None,
    trader_groups: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """
    Dynamic shadow-mode ERP mirror gated by Purchase Settings.bot_data_source.
    Never raises: failures are counted so live Google Sheets operations stay zero-risk.
    """
    mode = get_bot_data_source(s, transport=transport)
    if mode == "Sheets Only":
        return {"mode": mode, "skipped": True}

    out: dict[str, Any] = {"mode": mode, "skipped": False}
    try:
        out["messages"] = push_messages_to_erp(s, store, transport=transport)
    except Exception as e:
        out["messages_error"] = str(e)

    if mode != "ERP Primary" and traders:
        try:
            out["traders"] = sync_traders_to_erp(s, traders, transport=transport)
        except Exception as e:
            out["traders_error"] = str(e)

    if mode != "ERP Primary" and trader_groups:
        out["trader_groups"] = mirror_trader_groups_to_erp(s, trader_groups, transport=transport)

    if records:
        out["records"] = mirror_records_to_erp(s, records, transport=transport, store=store)

    if reviews:
        out["reviews"] = mirror_reviews_to_erp(s, reviews, transport=transport)

    return out


def _clean_erp_model(raw_model: str, brands: list[str], proc_str: str) -> str:
    s = re.sub(r"^S-", "", raw_model).strip()
    s = re.sub(r"[- ]?\b\d+\s*k(?:\s*[-to]+\s*\d+\s*k)?\b", "", s, flags=re.I).strip(" -")
    s = re.sub(r"\b(?:core\s*)?i[3579](?:\s*[- ]+\d{1,2}(?:th|st|nd|rd)?(?:\s*gen)?|\s*[- ]*\d{1,2}(?:th|st|nd|rd))\b", "", s, flags=re.I)
    s = re.sub(r"\bryzen\s*[3579]\b", "", s, flags=re.I)
    for b in brands:
        s = re.sub(rf"\b{re.escape(b)}\b", "", s, flags=re.I)

    extras = []
    m_range = re.search(r"\b(\d{2})\s*-\s*(\d{2})\b", s)
    if m_range:
        extras.append(f"{m_range.group(1)}-{m_range.group(2)} inch")
        s = s[:m_range.start()] + " " + s[m_range.end():]
    else:
        m_inch = re.search(r"\b(1[1-7])\b", s)
        if m_inch:
            extras.append(f"{m_inch.group(1)} inch")
            s = s[:m_inch.start()] + " " + s[m_inch.end():]

    if re.search(r"\bnon[- ]?touch\b", s, re.I):
        extras.append("Non-Touch")
        s = re.sub(r"\bnon[- ]?touch\b", "", s, flags=re.I)
    elif re.search(r"\btouch\b", s, re.I):
        extras.append("Touch")
        s = re.sub(r"\btouch\b", "", s, flags=re.I)

    model_tokens = [t.strip() for t in re.split(r"[-/]+", s) if t.strip() and t.strip().lower() != "any"]
    parts = []
    if model_tokens:
        parts.append("/".join(model_tokens) if len(model_tokens) > 1 and all(len(x) <= 8 for x in model_tokens) else " ".join(model_tokens))
    else:
        parts.append("Any Model")

    if proc_str == "Any":
        parts.append("Any Processor")
    if extras:
        parts.append(" ".join(extras))
    return ", ".join(parts)


def _erp_demand_row(mr_row: dict[str, Any]) -> dict[str, Any] | None:
    """Convert an ERP get_open_requirements row into a clean Demand.from_rows() dict."""
    item_code = str(mr_row.get("item_code") or "").strip()
    item_name = str(mr_row.get("item_name") or "").strip()
    desc = str(mr_row.get("description") or "").strip()
    raw_ig = str(mr_row.get("item_group") or "").strip()

    if item_code.lower() == "item not found" and "shopify variant id" in desc.lower():
        return None

    combined = f"{item_code} {item_name} {desc}".strip()
    low = combined.lower()

    if "desktop" in raw_ig.lower() or "desktop" in low or "aio" in low or "optiplex" in low or "thin client" in low:
        ig = "Desktops"
    else:
        ig = raw_ig if raw_ig.lower() in ("laptops", "desktops", "macs", "chromebooks", "aio") else "Laptops"

    brands = []
    for b in ("Dell", "Lenovo", "HP", "Apple", "Acer", "Asus", "MSI", "MacBook"):
        if re.search(rf"\b{b.lower()}\b", low):
            brands.append("Apple" if b == "MacBook" else b)
    brand_str = ", ".join(dict.fromkeys(brands)) if brands else "Any"

    proc_matches = re.findall(r"\b(?:i[3579]\s*[- ]+\d{1,2}(?:th|st|nd|rd)?|i[3579]\s*\d{1,2}(?:th|st|nd|rd)|ryzen\s*[3579]|m[1-5](?:\s*pro|\s*max)?)\b", combined, re.I)
    proc_str = ", ".join(dict.fromkeys(re.sub(r"[-\s]+", " ", p).strip() for p in proc_matches)) if proc_matches else "Any"

    raw_model = item_code if item_code and item_code.lower() != "item not found" else (desc or item_name or "Requirement")
    model_label = _clean_erp_model(raw_model, brands, proc_str)

    req_qty = float(mr_row.get("requested_qty") or 0)
    comm_qty = float(mr_row.get("committed_qty") or 0)
    expired_qty = float(mr_row.get("expired_qty") or 0)
    open_qty = max(0.0, req_qty - comm_qty - expired_qty)

    return {
        "Item_group": ig,
        "Brand": brand_str,
        "Model": model_label,
        "Processor": proc_str,
        "qty": int(open_qty) if open_qty.is_integer() else open_qty,
        "Source": str(mr_row.get("mr_source") or ""),
        "Price Range": "",
        "Date Added": str(mr_row.get("mr_creation") or ""),
        "Priority": "High" if int(mr_row.get("pur_priority") or 0) > 0 else "",
        "Rank": "",
    }


def fetch_erp_demand(
    s: Settings,
    transport: httpx.BaseTransport | None = None,
):
    """Fetch open Material Request items from ERP, clean & merge duplicates, and build Demand."""
    from purchase_agent.njt.demand import Demand

    res = _post_bot_api(s, "get_open_requirements", {"limit": 50}, transport=transport)
    rows_raw = res.get("requirements") or []

    merged: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for r in rows_raw:
        if not isinstance(r, dict):
            continue
        row = _erp_demand_row(r)
        if not row:
            continue
        key = (row["Item_group"], row["Brand"], row["Model"], row["Processor"])
        if key in merged:
            merged[key]["qty"] = (merged[key]["qty"] or 0) + (row["qty"] or 0)
        else:
            merged[key] = row

    rows = [(idx + 1, row) for idx, row in enumerate(merged.values())]
    demand = Demand.from_rows(rows, s.demand)
    demand.tab = "ERP Material Request"
    demand.source_hash = "erp_primary"
    return demand
