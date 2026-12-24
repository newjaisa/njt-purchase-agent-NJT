"""EXI (19 Dec 2026): NJT selling its excess spare parts to traders, on the same number as buying.

NJT's ERP (nj_features.excess) decides everything about the sale: what is on a trader's list, its price, every counter
and every agreed quantity (its floor rule, first come first served, a Sales Manager's approval). This module only
carries the words both ways, and keeps a trader's reply to our list away from the purchase reader:

1. Out (`send_list`, called by /erp/send with an `excess` block): the trader's list as an Excel file and their own
   price link. Inside the 24 hours: the file, then ERP's text. Outside it: the approved template
   `excess.list_template` (a document header and the link in its body). What went out is kept (`excess_lists`), with
   its numbered lines, so a reply can be read against it.
2. In (`claims`, `handle`): while a list is open in the chat, a reply to it is
   - a WhatsApp reply quoting our list message,
   - our Excel sent back with their prices filled in, or
   - numbered lines, one per item: "3 20 900" (item 3, 20 pcs, 900 each); "3 900" (the full quantity at 900).
   Code reads the numbers and the Excel; the model only reads a quoted reply that isn't in numbers (prompt
   excess_reply_v1) and never sets a price: each price it gives must appear in the trader's own words. The lines go to
   ERP's agent API (`submit_quote`); ERP answers with its counter or agreed order, and the agent sends ERP's words
   through the sending locks (`_send`: both kill switches, the test numbers, NJT staff, a buyer's takeover, the 24 hours).
   A quoted reply with no line we can read gets one fixed ask for the format, once per list.
3. Coverage: every such message still gets a record (status not_an_offer, flag excess_quote, what came of it in
   `reason`). Anything else in the chat goes to the purchase agent as before.
"""
from __future__ import annotations

import io
import json
import re
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import httpx
from pydantic import BaseModel

from purchase_agent.config import ROOT, Settings, get_secrets
from purchase_agent.core import capture
from purchase_agent.core.message import Message

PROMPT_VERSION = "excess_reply_v1"
INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text(encoding="utf-8")
API_PREFIX = "/api/method/nj_features.excess.agent_api."
MARKER = "NJ-EXI"  # the first cell of our Excel's list sheet: "NJ-EXI <rfq> <supplier>", so a file sent back is ours
FORMAT_ASK = ("Sir, please send your price one item per line: item number, quantity and your price per piece, "
              "for example 3 20 900. Or fill your prices on the link we sent.")

SCHEMA = """
CREATE TABLE IF NOT EXISTS excess_lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    rfq TEXT NOT NULL,
    supplier TEXT,
    sent_at TEXT NOT NULL,
    valid_till TEXT,
    message_ids TEXT NOT NULL,
    lines TEXT NOT NULL,
    link TEXT,
    format_asked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS excess_lists_chat ON excess_lists (chat_id, sent_at);
"""

NUM = r"(\d+(?:[.,]\d+)*)"
_LINE = re.compile(  # "3 20 900", "#3 - 20 pcs @ 900/-", "3. 20 x Rs 900", "item 3 qty 20 rate 900", "3 900"
    r"^\s*(?:item|sr|no|#)?\s*\.?\s*(\d{1,3})\s*[.):\-]?\s*"
    r"(?:(?:qty|quantity)?\s*(\d{1,5})(?![\d.,])\s*(?:pcs?|pieces?|nos?|units?)?\s*(?:[x@*:,\-]|rate|price|at)?\s*)?"
    r"(?:rate|price|at|@|rs\.?|inr|₹)?\s*" + NUM + r"\s*(?:/-|rs|₹|each|per\s*(?:pc|piece))?\s*$", re.I)


def _digits(number: str | None) -> str:
    return "".join(c for c in number or "" if c.isdigit())


def _amount(text: str) -> float:
    return float(text.replace(",", ""))


@dataclass
class Line:
    no: int  # the line's number on our list
    qty: float | None  # None: the full quantity on the list
    price: float


class ReplyLine(BaseModel):
    no: int | None  # the item's number on the list, when the trader gave it or named the item plainly
    qty: float | None  # None when the trader gave no quantity
    price: float | None  # per piece, as the trader wrote it; None when they gave none


class ExcessReply(BaseModel):
    is_quote: bool  # the message gives a price for items on our list
    lines: list[ReplyLine]


# --- the list we sent ------------------------------------------------------------------------------

def _db(store):
    db = store.db
    db.executescript(SCHEMA)
    return db


def remember_list(store, chat_id: str, payload: dict, message_ids: list[str], now: datetime) -> None:
    """What /erp/send sent: the trader's numbered lines (no, item_code, title, qty, price), the RFQ and its link."""
    _db(store).execute(
        "INSERT INTO excess_lists (chat_id, rfq, supplier, sent_at, valid_till, message_ids, lines, link) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (chat_id, str(payload.get("rfq") or ""), payload.get("supplier"), now.isoformat(), payload.get("valid_till"),
         json.dumps([m for m in message_ids if m]), json.dumps(payload.get("lines") or []), payload.get("link")))


def open_list(store, chat_id: str, now: datetime, grace_days: int = 1) -> dict | None:
    """The chat's newest list still open: sent within list_days and not past its valid-till date (plus grace)."""
    row = _db(store).execute("SELECT * FROM excess_lists WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
                             (chat_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    if d.get("valid_till"):
        try:
            if now.date() > datetime.fromisoformat(str(d["valid_till"])[:10]).date() + timedelta(days=grace_days):
                return None
        except ValueError:
            pass
    d["message_ids"] = json.loads(d["message_ids"] or "[]")
    d["lines"] = json.loads(d["lines"] or "[]")
    return d


# --- reading a reply -------------------------------------------------------------------------------

def parse_numbered(text: str, n_lines: int) -> list[Line] | None:
    """Every non-empty line of the message is "item [qty] price", the item on our list: the lines; else None."""
    rows = [r for r in (text or "").splitlines() if r.strip()]
    if not rows:
        return None
    out = []
    for r in rows:
        m = _LINE.match(r)
        if not m:
            return None
        no = int(m.group(1))
        if not 1 <= no <= n_lines:
            return None
        price = _amount(m.group(3))
        if price <= 0:
            return None
        out.append(Line(no, float(m.group(2)) if m.group(2) else None, price))
    return out


def _media_path(m: Message) -> Path | None:
    if not m.media_ref or m.media_ref.startswith("http"):
        return None
    path = Path(m.media_ref) if Path(m.media_ref).is_absolute() else ROOT / m.media_ref
    return path if path.exists() else None


def is_our_excel(m: Message) -> bool:
    """Our list's Excel: by its name, or (renamed by the trader) by the marker in A1 of its first sheet. A trader's own
    stock list is never ours: it goes to the purchase agent as a lot."""
    name = (m.file_name or "").lower()
    if not m.attachment_kind or not name.endswith((".xlsx", ".xlsm")):
        return False
    if name.startswith("newjaisa-excess"):
        return True
    path = _media_path(m)
    if not path:
        return False
    try:
        from openpyxl import load_workbook
        ws = load_workbook(path, read_only=True).worksheets[0]
        first = next(ws.iter_rows(min_row=1, max_row=1, max_col=1, values_only=True), (None,))[0]
        return str(first or "").startswith(MARKER)
    except Exception:
        return False


def parse_excel(data: bytes, lst: dict) -> list[Line] | None:
    """Our own Excel sent back: the list sheet's rows with a price filled in ("Your price"); "Your qty" empty is the
    full quantity. None when the file isn't ours (no marker) or can't be read."""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        return None
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if not rows or not str(rows[0][0] or "").startswith(MARKER):
            continue
        def name(c) -> str:  # "Your price (₹)" -> "your price"
            return re.sub(r"\s*\(.*\)\s*$", "", str(c or "").strip().lower())

        head_at = next((i for i, r in enumerate(rows) if r and any(name(c) == "your price" for c in r)), None)
        if head_at is None:
            return None
        head = [name(c) for c in rows[head_at]]
        col = {n: head.index(n) for n in ("no", "item code", "your qty", "your price") if n in head}
        if "your price" not in col or not ({"no", "item code"} & set(col)):
            return None
        by_code = {str(l.get("item_code")): int(l["no"]) for l in lst["lines"]}
        out = []
        for r in rows[head_at + 1:]:
            if not r:
                continue
            price = r[col["your price"]]
            if price in (None, ""):
                continue
            try:
                price = _amount(str(price))
            except ValueError:
                continue
            no = None
            if "item code" in col and str(r[col["item code"]] or "") in by_code:
                no = by_code[str(r[col["item code"]])]
            elif "no" in col and str(r[col["no"]] or "").strip().isdigit():
                no = int(str(r[col["no"]]).strip())
            if not no or not 1 <= no <= len(lst["lines"]) or price <= 0:
                continue
            qty = r[col["your qty"]] if "your qty" in col else None
            try:
                qty = float(qty) if qty not in (None, "") else None
            except ValueError:
                qty = None
            out.append(Line(no, qty, price))
        return out
    return None


def read_reply(llm, m: Message, lst: dict) -> list[Line]:
    """A quoted reply in words: the model maps it to our numbered lines; a price is kept only when that number is in
    the trader's own words (the model never sets a price)."""
    listed = "\n".join(f"{l['no']}. {l.get('title') or l.get('item_code')} – {l.get('qty')} pcs" for l in lst["lines"])
    res = llm.parse(instructions=INSTRUCTIONS, input=f"OUR LIST:\n{listed}\n\nTRADER'S MESSAGE:\n{m.text}",
                    schema=ExcessReply, prompt_version=PROMPT_VERSION, purpose="excess reply")
    said = set()
    for x, k in re.findall(NUM + r"\s*(k\b)?", m.text or "", flags=re.I):
        said.add(_amount(x) * (1000 if k else 1))
        said.add(_amount(x))
    out = []
    for r in res.parsed.lines if res.parsed.is_quote else []:
        if r.no and 1 <= r.no <= len(lst["lines"]) and r.price and r.price in said and (r.qty is None or r.qty in said):
            out.append(Line(r.no, r.qty, r.price))
    return out


# --- ERP ------------------------------------------------------------------------------------------

def _erp(s: Settings) -> tuple[str, dict | None, float]:
    cfg = s.erp_pricing if isinstance(s.erp_pricing, dict) else vars(s.erp_pricing)
    key = get_secrets().erp_mcp_api_key
    headers = {"X-Purchase-Agent-Key": key.get_secret_value()} if key else None
    return (cfg.get("base_url") or "").rstrip("/"), headers, float(cfg.get("timeout_seconds") or 8) * 2


def submit_quote(s: Settings, phone: str, lst: dict, lines: list[Line], m: Message,
                 transport: httpx.BaseTransport | None = None) -> dict:
    """ERP's excess agent API: the trader's lines against the list's RFQ. ERP answers {ok, bid, status, reply}."""
    base, headers, timeout = _erp(s)
    if not base or not headers:
        return {"ok": False, "error": "the ERP's address or ERP_MCP_API_KEY isn't set"}
    by_no = {int(l["no"]): l for l in lst["lines"]}
    payload = [{"no": l.no, "item_code": by_no[l.no]["item_code"], "qty": l.qty if l.qty else by_no[l.no].get("qty"),
                "rate": l.price} for l in lines]
    with httpx.Client(timeout=timeout, transport=transport) as client:
        r = client.post(f"{base}{API_PREFIX}submit_quote", headers=headers, data={
            "phone": phone, "rfq": lst["rfq"], "lines": json.dumps(payload), "message_id": m.message_id,
            "raw_text": (m.text or "")[:2000], "channel": "WhatsApp"})
        r.raise_for_status()
        out = r.json().get("message")
    return out if isinstance(out, dict) else {"ok": False, "error": "unexpected answer from ERP"}


# --- the agent's side ------------------------------------------------------------------------------

class Excess:
    """Owned by jobs.Jobs. `claims` is cheap and code-only (no AI, no ERP), so the read-ahead can skip a reply to our
    list; `handle` reads it, sends it to ERP and answers. `handle` returns None to give the message back to the
    purchase agent (a quoted reply the model says isn't a price)."""

    def __init__(self, s: Settings, store, ch, talk, llm: Callable[[], Any], records: Callable[[Message, str, str], list],
                 transport: httpx.BaseTransport | None = None) -> None:
        self.s, self.store, self.ch, self.talk, self._llm, self._records = s, store, ch, talk, llm, records
        self.cfg = (getattr(s, "excess", None) or {}) if isinstance(getattr(s, "excess", None) or {}, dict) else {}
        self.transport = transport
        self.counts: Counter = Counter()

    def _count(self, what: str) -> None:
        self.counts[what] += 1

    @property
    def on(self) -> bool:
        return bool(self.cfg.get("enabled"))

    def _list(self, m: Message, now: datetime) -> dict | None:
        if not self.on or m.direction != "inbound" or not m.chat_id or m.chat_id.startswith(("group:", "groups-dm:")):
            return None
        return open_list(self.store, m.chat_id, now, int(self.cfg.get("grace_days") or 1))

    def claims(self, m: Message, now: datetime) -> bool:
        lst = self._list(m, now)
        if not lst:
            return False
        return bool((m.reply_to and m.reply_to in lst["message_ids"]) or is_our_excel(m)
                    or (not m.attachment_kind and parse_numbered(m.text, len(lst["lines"]))))

    def handle(self, m: Message, now: datetime) -> list | None:
        lst = self._list(m, now)
        if not lst or not self.claims(m, now):
            return None
        how, lines = "numbers", parse_numbered(m.text, len(lst["lines"])) if not m.attachment_kind else None
        if lines is None and is_our_excel(m):
            how, lines = "excel", self._excel(m, lst)
        if lines is None and m.reply_to in lst["message_ids"] and (m.text or "").strip():
            how = "read"
            try:
                lines = read_reply(self._llm(), m, lst)
            except Exception as e:
                self._count("excess reply: reading failed")
                return self._records(m, "needs_human", f"excess list reply: reading failed ({type(e).__name__})")
            if not lines:
                return None  # not a price for our list: the purchase agent reads it
        if not lines:
            ask = not lst.get("format_asked")
            if ask and self._send(m, FORMAT_ASK, now, reply_to=m.message_id):
                _db(self.store).execute("UPDATE excess_lists SET format_asked = 1 WHERE id = ?", (lst["id"],))
            self._count("excess reply: format asked" if ask else "excess reply: unreadable")
            return self._records(m, "needs_human" if not ask else "not_an_offer",
                                 f"excess list reply ({how}): no item, quantity and price read"
                                 + ("; asked for the format" if ask else "; a person checks"))
        try:
            answer = submit_quote(self.s, _digits(m.chat_id), lst, lines, m, self.transport)
        except Exception as e:  # the quote is kept in the chat; a person enters it from the record
            self._count("excess reply: ERP not answering")
            return self._records(m, "needs_human", f"excess list reply ({how}, {len(lines)} lines): ERP didn't take it "
                                 f"({type(e).__name__}); enter it on the bid by hand")
        if not answer.get("ok"):
            self._count("excess reply: ERP refused")
            return self._records(m, "needs_human", f"excess list reply ({how}): ERP refused: {str(answer.get('error'))[:200]}")
        sent = bool(answer.get("reply")) and self._send(m, answer["reply"], now, reply_to=m.message_id)
        self._count("excess quotes to ERP")
        return self._records(m, "not_an_offer", f"excess list reply ({how}, {len(lines)} lines): bid {answer.get('bid')} "
                             f"{answer.get('status') or ''}; ERP's answer {'sent' if sent else 'not sent'}".strip())

    def _excel(self, m: Message, lst: dict) -> list[Line] | None:
        path = _media_path(m)
        return parse_excel(path.read_bytes(), lst) if path else None

    def _send(self, m: Message, text: str, now: datetime, reply_to: str | None = None) -> bool:
        """ERP's words to the trader, through the sending locks (never the purchase price checks: this is NJT selling,
        and every price in it is ERP's own)."""
        c = self.talk._context(m.chat_id, now)
        problems = []
        if not (c.kill_env and c.kill_sheet):
            problems.append("sending is switched off")
        if _digits(m.chat_id) in c.staff:
            problems.append("an NJT staff number")
        if not c.live_sending and _digits(m.chat_id) not in c.allowed:
            problems.append("testing: only the test numbers")
        if c.takeover_until and c.takeover_until > now:
            problems.append("a buyer is handling this chat")
        if not c.last_inbound_at or now - c.last_inbound_at > timedelta(hours=c.window_hours):
            problems.append("outside the 24 hours")
        if self.cfg.get("require_agent_enabled") and not (c.trader and str(c.trader.get("agent_enabled")).upper() in ("TRUE", "1", "YES")):
            problems.append("the agent isn't switched on for this trader")
        if problems:
            self._count("excess answer held: " + problems[0])
            capture.record("excess_send_blocked", ids={"chat_id": m.chat_id, "message_id": m.message_id},
                           payload={"problems": problems})
            return False
        try:
            provider_id = self.ch.send_text(m.chat_id, text, reply_to=reply_to)
        except Exception as e:
            self._count(f"excess answer failed: {type(e).__name__}")
            return False
        self.store.add_message(Message(message_id=provider_id, source="live", chat_id=m.chat_id, chat_name=m.chat_name,
                                       sender="NJT agent", sender_role="agent", direction="outbound", sent_at=now,
                                       text=text, msg_type="text"))
        return True


# --- out: the list, for /erp/send -----------------------------------------------------------------

def send_list(s: Settings, store, channel, phone: str, message: str, document: dict, excess: dict,
              now: datetime, lock=None) -> dict:
    """ERP's weekly list to one trader: inside the 24 hours the Excel and ERP's text; outside it the approved template
    (document header; body: their name, the number of items, the valid-till date, their link). Kept for the reply."""
    import base64
    cfg = getattr(s, "excess", None) or {}
    if not cfg.get("enabled"):
        return {"ok": False, "error": "excess.enabled is off in the agent's config"}
    if not get_secrets().agent_sending_enabled:
        return {"ok": False, "error": "AGENT_SENDING_ENABLED is off"}
    chat = _digits(phone)
    c = s.channel
    allowed = {_digits(n) for n in [*(c.get("allowed_test_recipients") or []),
                                    *(getattr(get_secrets(), "allowed_test_recipients", None) or "").split(",")] if _digits(n)}
    if not c.get("live_sending") and chat not in allowed:
        return {"ok": False, "error": "testing: the agent sends only to the test numbers"}
    if chat in {_digits(n) for n in c.get("njt_staff_numbers") or []}:
        return {"ok": False, "error": "an NJT staff number"}
    data = base64.b64decode(document["base64"])
    name = document.get("filename") or "NewJaisa-Excess.xlsx"
    mime = document.get("mime") or "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    held = lock or nullcontext()  # the webhook's one store connection: held for the store only, never for Meta's calls
    with held:
        last = store.last_window_at(chat)
        stopped = chat in {_digits(k) for k in store.opted_out()}
    if stopped:  # the trader said STOP (or "wrong number"): no message of any kind
        return {"ok": False, "error": "the trader opted out of our messages"}
    hours = float((s.conversation or {}).get("window_hours") or 24) if isinstance(s.conversation, dict) else 24
    inside = bool(last and now - datetime.fromisoformat(last) <= timedelta(hours=hours))
    media_id = channel.upload_media(data, mime, name)
    ids: list[str] = []
    if inside:
        ids.append(channel.send_document(chat, media_id, name, caption=(excess.get("caption") or None)))
        ids.append(channel.send_text(chat, message))
        how = "document and text"
    else:
        template = cfg.get("list_template")
        if not template:
            return {"ok": False, "error": "outside the 24 hours and excess.list_template isn't set"}
        params = [str(p) for p in excess.get("template_params") or []]
        ids.append(channel.send_template_document(chat, template, cfg.get("template_language") or "en", media_id, name, params))
        how = "template"
    with held:
        remember_list(store, chat, excess, ids, now)
        for provider_id, text in zip(ids, ([f"[{name}]", message] if inside else [f"[{name}] template {cfg.get('list_template')}"])):
            store.add_message(Message(message_id=provider_id, source="live", chat_id=chat, chat_name=f"+{chat}",
                                      sender="NJT ERP", sender_role="agent", direction="outbound", sent_at=now, text=text,
                                      msg_type="document" if text.startswith("[") else "text"))
    return {"ok": True, "message_id": ids[-1], "message_ids": ids, "sent_as": how}
