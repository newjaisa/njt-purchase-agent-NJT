"""The conversation layer (spec §10, §9's after-counter rules; milestone B2): what the agent says, when, and what
the trader's answer does to the offer.

Offers. Each offer item is an offer; its versions form a thread, one sheet row per offer updated in place
(spec §14; records carry thread_id). A trader's answer or revision is extracted as the whole item again
(prompt extract_v4), so it becomes the thread's new version; laid over the offer as it stood, so what the reading
leaves out is kept, never erased (DEC-060). It links through WhatsApp's reply context, else
to the chat's one open offer unless it names another model, else to the open offer whose model it names; items
of one message never link to each other. When that can't be told it escalates (spec §6.2). A Winning offer
stays Winning: a later answer only adds its details (DEC-041). A version of an offer a person handles stays
theirs.

When. Nothing goes out in a chat until the trader has been silent for conversation.quiet_window_seconds
(DEC-018). An open ask, Grade A check or draft holds the chat (one question at a time); a counter waiting for
an answer doesn't hold new offers back. A draft holds until it is sent, cancelled (the trader wrote again, or a
person took over) or expires when the 24-hour window closes (an open offer then escalates). Nothing is drafted
for someone the guardrails would never let it reach. An echo hands the chat to the buyer for
guardrails.takeover_pause_hours: drafts cancelled, open offers human_handling.

What, in order (DEC-034, DEC-025, DEC-026, DEC-027):
1. ask a missing detail: one question per message (screen size and touch together when both are missing),
   deal-breakers first (decide.ask_order), one question covering every offer that lacks it, each asked once;
2. counter an above-band offer at target, never above the walk-away, at most negotiation.max_agent_messages
   counters (asks don't count; then it escalates, DEC-025), never for a lot;
3. for Grade A offers, DEC-027's three checks, one per message.
Before the counter, "how many pcs?" for an offer without a quantity (decide.ask_quantity, DEC-056): any reply
settles it, as a check's does, so it never holds the offer back. An offer missing something the agent can't ask escalates. An ask the reply doesn't answer, or no reply in
decide.ask_timeout_hours → unclear_after_ask (Escalations). After a counter: an acceptance or decline tied to
it (reply context, or the one counter message waiting) → Winning at our counter, or Lost (trader_declined); one
that can't be tied escalates; a revision → its own outcome; no reply in decide.lost_after_hours → Lost
(no_reply). A message that wasn't delivered escalates its open offers.

How it reads (DEC-056): in the trader's language (English, or Hinglish when their newest message is; the Traders
tab's language column or conversation.reply_language can fix it), quoting the trader's own message when it is about
one of their messages. An offer, list or photo that goes to a person, an acceptance of our counter and a decline get
a short holding or closing reply (never a price, nothing that commits NJT). Holding replies go by kind (a question
for a person, an offer or photo, a stock list), each quoting its own message; kinds never hold each other back, and
one of the same kind within conversation.hold_same_kind_minutes covers the next (DEC-058).

How a message goes: config autonomy per action: auto (sent now), approve (a draft in Approve Replies, sent when
a buyer ticks approve; edits allowed and checked), suggest (a draft the buyer sends from the app), off. A stock
list's items (B4) are suggest only, asked after the chat's other offers, and never take an answer or revision: a
buyer handles the list (DEC-026). Every send passes njt/guardrails.py and is claimed in the outbox first, under our own
message id: one run sends it, once. A send WhatsApp refuses is tried again (conversation.send_retries); one
whose answer never came is left "unconfirmed" for a person, never resent blindly.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import get_args

import httpx

from purchase_agent.config import ROOT, Settings, get_secrets
from purchase_agent.core.channel.base import Channel
from purchase_agent.core.message import Message
from purchase_agent.core import capture
from purchase_agent.core.store import Store
from purchase_agent.njt import guardrails, holidays, lots, memory, plain, replies
from purchase_agent.njt.extract import ExtractedItem
from purchase_agent.njt.vocabulary import MODEL_FAMILIES, CpuTier
from purchase_agent.njt import gst
from purchase_agent.njt.decide import BAREBONE, ESCALATIONS, LOST, OFFERS_LOG, WINNING, deal_terms

OPEN, WINNING_PENDING, LOST_STATUS, ESCALATED, HUMAN, SUPERSEDED, CLOSED = (
    "open", "winning_pending_confirmation", "lost", "escalated", "human_handling", "superseded", "closed")
ACTIVE = (OPEN, WINNING_PENDING)
LINKABLE = (*ACTIVE, HUMAN)
EVERY = (OPEN, WINNING_PENDING, LOST_STATUS, ESCALATED, HUMAN, SUPERSEDED, CLOSED)
EVERY_SEND = ("waiting", "failed", "blocked", "suggested", "sending", "sent", "unconfirmed", "undelivered")
UNSENT = ("waiting", "failed", "blocked", "suggested")  # not sent yet: approved, retried, or waiting for a person
STUCK = ("sending", "unconfirmed")  # a send whose result isn't known: never resent automatically
UNDELIVERED = {"undeliverable", "rejected", "expired"}  # the store's words for a message that didn't arrive
LINKED_INTENTS = {"details_answer", "price_revision"}
# The agent's messages a trader answers: the latest of them decides what a reply naming no item is about (DEC-081)
ANSWERABLE = {"ask_missing", "grade_a_check", "counter_at_target", "ask_best_price", "llm_reply", "requirement_list"}
DOCUMENTS = {"pdf", "spreadsheet"}
TEXT_LIST = "text_stock_list"  # pipeline.TEXT_LIST: a stock list pasted as text (DEC-061)
LIST_ASKS = {"requirements", "quantity_needed"}  # answered with the requirement list (njt/pushes.py sends it)
PERSON_ASKS = {"payment_pickup_po", "photos_inspection"}  # only a person answers: a holding reply, and Trader Questions
# DEC-076: what each question asks for, as the record's field, and the values the "what did they mean?" check may give
ANSWERS = {
    "device_type": ("device_type", "laptop | desktop | aio"), "brand": ("brand", "the brand name"),
    "cpu_tier": ("cpu_tier", " | ".join(get_args(CpuTier))), "cpu_gen": ("cpu_gen", "the generation, a number"),
    "ram_gb": ("ram_gb", "GB, a number"), "ram_type": ("ram_type", "ddr3 | ddr4 | ddr5"),
    "storage_gb": ("storage_gb", "GB, a number (1 TB = 1000)"), "storage_type": ("storage_type", "ssd | nvme | hdd"),
    "condition": ("condition_norm", "grade_a | grade_b | as_is | mixed"), "working": ("working", "working | not_working"),
    "screen_in": ("screen_in", "inches, a number"), "touch": ("touch", "touch | non_touch | mixed"),
    "gpu_gb": ("gpu_gb", "GB of dedicated graphics, a number; 0 = none"), "price_kind": ("price_kind", "per_unit | lot"),
    "gst_terms": ("gst_terms", "plus_gst | plus_gst_9 | plus_gst_18 | incl_gst | cash"),
    "gst_rate": ("gst_terms", "plus_gst_9 | plus_gst_18 | incl_gst | cash"), "qty": ("qty", "pieces, a whole number"),
    "price": ("price_text", "the price as written"),
}
WHOLE = {"cpu_gen", "qty", "gpu_gb"}
READING_KEYS = ("item_index", "raw_span", "references_previous", "llm_confidence")  # a reading's own (pipeline.READING_ONLY)
NUMBERS = {"ram_gb", "storage_gb", "screen_in", *WHOLE}
ASK_STATUSES = ("open", "replying", "needs_reply", "with_offer", "answered")  # a trader's question, whatever came of it
NEGOTIATION_ASKS = {"our_price", "best_price", "other"}  # with a new price during a negotiation, part of it (DEC-068)
HOLDS = {"question": ("escalation_hold", replies.ESCALATION_HOLD), "offer": ("offer_hold", replies.OFFER_HOLD),
         "list": ("list_hold", replies.LIST_HOLD),  # holding replies by kind (DEC-058): the action and its wording
         "greeting": ("acknowledge", replies.GREETING_REPLY),  # a greeting on its own: hello back (DEC-065)
         "not_needed": ("not_needed", None),  # an offer NJT doesn't need: said so, its items named (DEC-074)
         "not_bought": ("not_bought", replies.NOT_BOUGHT),  # a single old i3: NJT doesn't buy these (DEC-201, DEC-210)
         "shared": ("offer_hold", replies.SHARED_REPLY),  # "already shared with your team": noted (DEC-211)
         "who": ("who_reply", replies.WHO_REPLY),  # "who is this?": NJT's fixed answer (DEC-133)
         "number": ("who_reply", replies.NUMBER_REPLY),  # "how did you get my number?": who we are, and from where (DEC-161)
         "email": ("who_reply", replies.EMAIL_REPLY),  # "your email id?", "your details": who we are and our email (DEC-175)
         "stock": ("stock_reply", replies.STOCK_REPLY),  # "stock hai" with no model: which models (DEC-134)
         "no_stock": ("no_stock_reply", replies.NO_STOCK_REPLY),  # "stock nahi hai": let us know, or the list (DEC-232)
         "mail": ("offer_hold", replies.MAIL_SENT_REPLY),  # sent by email: "will check the mail" (DEC-181)
         "email_noted": ("offer_hold", replies.EMAIL_NOTED),  # their email address: "Noted sir, thanks." (DEC-181)
         "lot_answer": ("lot_ack", replies.LOT_ACK),  # their answers about a lot: "Noted sir, thanks" (DEC-151)
         "call": ("call_reply", replies.CALL_REPLY),  # "please call me": a person calls (DEC-153)
         "referral": ("referral_reply", replies.REFERRAL_REPLY),  # "message this number": a person (DEC-153); the
         "referral_group": ("referral_reply", replies.REFERRAL_NOTED)}  # list stops here (DEC-155), but not in a group
BURST_HOLDS = {"list_hold", "offer_hold", "escalation_hold", "handover_reply"}  # DEC-115: one covers the others in a burst
# who we are first (DEC-133); the list's next: it asks the lot's facts (DEC-091)
# "stock hai"'s models question before any "noted": it covers that (one reply, 28 Nov)
HOLD_ORDER = {"who": 0, "number": 0, "email": 0, "list": 1, "stock": 1, "no_stock": 1, "offer": 2, "mail": 2, "email_noted": 2, "question": 3}
MAIL_FLAGS = {"mail_sent": "mail", "trader_email": "email_noted"}  # DEC-176's records: their reply (DEC-181)
# DEC-177: a draft left for a buyer's tick: the holding reply the trader hears meanwhile, by what the draft is
AWAITED = {"llm_reply": "question", "counter_at_target": "offer"}
NUDGED_WAITS = ("ask", "check", "counter", "best")  # DEC-218: what the agent asked the trader, unanswered
WHO_KINDS = ("who", "number", "email")  # who we are, however asked: answered every time (DEC-144, DEC-161, DEC-175)
_RELEASED: set[tuple[str, str]] = set()  # the data capture: pauses already recorded as ended
_QUIET_OVER: set[tuple[str, str]] = set()  # quiet windows already recorded as over
_OUTSIDE: set = set()  # (chat, action, the trader's last message): told once that it was past the 24 hours
_HELD: dict[str, set[str]] = {}  # DEC-222: why each unsent message was held, by reply id, until it goes (this process)
AGENT_STARTED = {"nudge", "promise_reminder", "requirement_list"}  # not an answer to a trader's message
LANGUAGES = {"english": "en", "hinglish": "hi"}
IST = timezone(timedelta(hours=5, minutes=30))  # config timezone Asia/Kolkata: the trader's day, for greetings (DEC-067)
BUYER_HOLD_UNTIL = "9999-12-31T23:59:00+05:30"  # 26 Nov: buyer_has_it: the chat is the buyer's until it is unticked
FAQ_ASKS = {"other", "payment_pickup_po", "photos_inspection"}  # 26 Nov: what NJT's FAQ tab may answer (never a price)


def _day(text: str | None) -> str:
    return f"{datetime.fromisoformat(text).astimezone(IST):%d %b}" if text else "?"
APPROVAL = "Needs your approval"  # how a counter's detail in Approve Replies starts when a buyer must approve it
STAGES = {"escalated": "With a person: see Escalations", "human_handling": "A buyer is handling this chat",
          "superseded": "Replaced by a newer message"}  # the Offers Log's status for an offer the agent no longer holds


def _missing(record: dict) -> set[str]:
    return {f.strip() for f in (record.get("missing") or "").split(",") if f.strip()}


def _keep(row: dict, new: str) -> str:
    """A draft's new detail, keeping why it needed a buyer (Needs your approval …) or what it answers (answers: …)."""
    old = row.get("detail") or ""
    kept = old.split(" | ")[0] if old.startswith((APPROVAL, "answers:")) else ""
    return " | ".join(filter(None, [kept, new]))


MINOR = {*replies.CHECKS, "qty"}  # DEC-084: details that never hold an offer back (DEC-027's checks, DEC-056's quantity)


def _lacking(r: dict, key: str) -> set[str]:
    """What a question asked that the record still lacks: a minor detail, its own field; the spec recheck, while the
    specs still don't match the model (DEC-095); any other, the parts the pricing still misses."""
    if key == "spec":
        return {"spec"} if (r.get("spec_check") or {}).get("status") == "mismatch" else set()
    return {p for p in key.split("+") if (not r.get(p) if p in MINOR else p in _missing(r))}


def _readiness(r: dict, st: dict) -> str:
    """Whether the trader seems done with an offer item (DEC-066, DEC-068): "done" for an answer that settles all the
    agent asked (a whole question, any reply to a Grade A check, a new price after our counter) or an offer with
    model, price and quantity; "half" for an answer to part of a joint question; "more" otherwise."""
    if r.get("intent") in LINKED_INTENTS and st.get("waiting") == "ask":  # every question of the round (DEC-084)
        keys = [k for k in (st.get("field") or "").split(",") if k and k != "which"]
        parts = {p for k in keys for p in k.split("+")}
        left = {p for k in keys for p in _lacking(r, k)}
        return "done" if not left else "half" if len(left) < len(parts) else "more"
    if r.get("intent") in LINKED_INTENTS and st.get("waiting") in ("check", "counter"):
        return "done"
    ex = r.get("extracted") or {}
    return "done" if ex.get("price_text") and r.get("qty") and (ex.get("model_raw") or ex.get("brand")) else "more"


def _flags(record: dict) -> set[str]:
    return {f.strip() for f in (record.get("flags") or "").split(",") if f.strip()}


def _named(record: dict) -> bool:
    """An item the record names: a brand, a model or a processor (DEC-189: not a detail sent on its own)."""
    e = record.get("extracted") or {}
    return any(e.get(k) for k in ("brand", "model_raw", "cpu_tier"))


AIO_WORDS = re.compile(r"\b(aio|all[\s-]*in[\s-]*one|chromebase|imac|one\s*desk)\b", re.IGNORECASE)


def _check_fits(field: str, r: dict) -> bool:
    """DEC-182 (20 Nov: an all-in-one's seller was asked about battery backup twice, an SFF desktop about screen marks):
    DEC-027's checks the item has. No battery on a desktop or an all-in-one; no screen on a desktop (an all-in-one
    has one)."""
    x = r.get("extracted") or {}
    device = x.get("device_type") or r.get("device_type") or ""
    words = " ".join(str(v or "") for v in (r.get("item"), x.get("model_raw"), x.get("raw_span")))
    aio = device == "aio" or bool(AIO_WORDS.search(words))
    if field == "battery":
        return device not in ("desktop", "aio") and not aio
    if field == "display":
        return device != "desktop" or aio
    return True


def _listed(o: dict) -> bool:
    """An item read from a stock list: a PDF or spreadsheet (B4), a picture of a list (DEC-121: a photo of the
    laptops gives no items), or a list pasted as text (DEC-061)."""
    r = o["record"]
    return (r.get("attachment_kind") in DOCUMENTS or (r.get("attachment_kind") == "photo" and r.get("item_index") is not None)
            or TEXT_LIST in _flags(r))


def _list_sent(m: Message, records: list[dict]) -> bool:
    """The message is a stock list: a file (B4), or a picture the pipeline read into a lot (DEC-121)."""
    return m.attachment_kind in DOCUMENTS or (m.attachment_kind == "photo" and any(r.get("lot") for r in records))


def _digest(ref: str | None) -> str | None:
    """A stored file's SHA-256, or None when there is no file on this machine (DEC-112)."""
    if not ref or ref.startswith("http"):
        return None
    path = Path(ref) if Path(ref).is_absolute() else ROOT / ref
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _with_flag(flags: str | None, flag: str) -> str:
    return ", ".join(dict.fromkeys([*filter(None, (f.strip() for f in (flags or "").split(","))), flag]))


def _tokens(record: dict) -> set[str]:
    """The words of an item's name that tell items apart: model numbers (5490, 840, g5, t480), not the processor
    (i5, 8th), RAM or storage (8, 256)."""
    return {w for w in re.findall(r"[a-z0-9]+", replies.label(record).lower()) if any(c.isdigit() for c in w)
            and not re.fullmatch(r"i\d|\d{1,3}|\d+(st|nd|rd|th)|\d+(gb|tb)", w)}


def _hold(row: dict, why: str) -> None:
    """DEC-222 (4): why a message didn't go when tried, kept until it goes (reply_timing says it)."""
    if len(_HELD) > 5000:  # rows never sent (cancelled, expired) leave theirs behind
        _HELD.clear()
    _HELD.setdefault(row["reply_id"], set()).add(why)


def _picture(r: dict, n: int) -> dict:
    """DEC-225: a lot's line read from the list's n-th picture: the quotation's Ref Sheet and Details say which."""
    return {**r, "sheet": f"picture {n}", "units": r.get("units") or [r.get("row") or r.get("item_index") or 1]}


def _aware(at: str | datetime) -> datetime:
    """A stored time as a moment (one with no offset is India time, as the agent writes its own)."""
    d = at if isinstance(at, datetime) else datetime.fromisoformat(at)
    return d if d.tzinfo else d.replace(tzinfo=IST)


def _morning(now: datetime, end: str) -> datetime:
    """When the night (conversation.night_hours, India time; `end` its last item, "08:00") that `now` is in ends."""
    local = now.astimezone(IST)
    at = time.fromisoformat(end)
    end = local.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    return end if local < end else end + timedelta(days=1)


def mode(s: Settings, action: str) -> str:
    """An action's autonomy mode. YAML reads a bare `off` as false, so false and missing both mean off;
    Grade A checks follow ask_missing unless set themselves."""
    value = s.autonomy.get(action, s.autonomy.get("ask_missing") if action == "grade_a_check" else None)
    return "off" if value in (None, False, "off") else str(value)


def status_for(record: dict) -> str:
    if record.get("tab") == WINNING:
        return WINNING_PENDING
    if record.get("tab") == ESCALATIONS:
        return ESCALATED
    return OPEN if record.get("outcome") in ("incomplete", "above_band") else CLOSED


SPECS = ("cpu_tier", "cpu_gen", "ram_gb", "storage_gb")
TELLS = (*SPECS, "touch", "screen_in")  # what tells offers of one model apart (DEC-079, DEC-082: a touch and a non-touch)


def _stated(record: dict, keys: tuple[str, ...]) -> list[str]:
    """The item's values for these keys as written, compared without case or spaces; "" when not stated (False and 0
    are stated: non-touch, no graphics card)."""
    values = [(record.get("extracted") or {}).get(k) for k in keys]
    return ["" if v is None else re.sub(r"\s+", "", str(int(v) if isinstance(v, float) and v.is_integer() else v)).lower()
            for v in values]


def _unsettled(o: dict) -> bool:
    """An offer waiting on "which offer is this for?" (DEC-071, DEC-073): hidden until the trader says (DEC-077)."""
    return bool(o["state"].get("which")) and bool(o["record"].get("sheet_hidden"))


_MAKERS = {*MODEL_FAMILIES, *(b.lower() for b in MODEL_FAMILIES.values()), "lati", "pb"}  # words that don't tell models apart


def _model_key(record: dict) -> str:
    """DEC-140: the model as written without its maker's or line's name: "ThinkPad T14 Gen 2" and "T14 gen 2" are both
    "t14gen2"; "" with no model."""
    words = re.findall(r"[a-z0-9]+", str((record.get("extracted") or {}).get("model_raw") or "").lower())
    return "".join(w for w in words if w not in _MAKERS)


def _same_item(r: dict, other: dict, within_minutes: float = 0) -> bool:
    """The same item offered again (DEC-078): the same model, and no brand, processor, generation, RAM or storage that
    both state and differ (DEC-140: a brand or spec stated on one side only matches: "T14 gen 2 i5 11th" then "Lenovo
    ThinkPad T14 Gen 2 i5 11th A grade"), and no other condition (a Grade A lot and an As Is lot of one model are two
    offers). An item with no model (DEC-106, "ryzen 5 8gb 512gb" then "ryzen 5 good condition 8gb 512"): the same
    when sent within `within_minutes` with the processor, RAM and storage stated alike and no other price; later,
    or priced apart, it may be another batch."""
    a, b = (_stated(x, ("brand", "model_raw", *SPECS)) for x in (r, other))
    graded = {x.get("condition") for x in (r, other)} - {None, "", "unknown"}
    if len(graded) > 1:
        return False
    if (key := _model_key(r)) and key == _model_key(other):
        return all(not x or not y or x == y for x, y in zip([a[0], *a[2:]], [b[0], *b[2:]]))
    if a != b:
        return False
    tier, _, ram, storage = a[2:]
    if a[1] or not (within_minutes and tier and ram and storage):
        return False
    if len({x.get("their_price_inr") for x in (r, other)}) > 1:
        return False
    gap = abs(datetime.fromisoformat(r["sent_at"]) - datetime.fromisoformat(other["sent_at"]))
    return gap <= timedelta(minutes=within_minutes)


def _restated(r: dict, other: dict, within_minutes: float) -> bool:
    """DEC-211 (20 Nov: the trader corrected our recap by restating the item, an i5 8th all-in-one 8/256 with no model;
    it became a new offer with no price, and everything was asked again): an item with no model and no price, sent
    within `within_minutes` of an offer of the chat, is that offer when its processor, RAM and storage are stated and
    the same, and its generation, brand and device agree wherever both say them, with no other grade."""
    if not within_minutes or _model_key(r) or r.get("their_price_inr") or (r.get("extracted") or {}).get("price_text"):
        return False
    graded = {x.get("condition") for x in (r, other)} - {None, "", "unknown"}
    if len(graded) > 1:
        return False
    keys = ("brand", "device_type", "cpu_tier", "cpu_gen", "ram_gb", "storage_gb")
    a, b = ([v if v != "unknown" else "" for v in _stated(x, keys)] for x in (r, other))
    if not all(a[i] and a[i] == b[i] for i in (2, 4, 5)):  # the processor, RAM and storage: stated, the same
        return False
    if any(a[i] and b[i] and a[i] != b[i] for i in (0, 1, 3)):  # brand, device, generation: never against
        return False
    gap = abs(datetime.fromisoformat(r["sent_at"]) - datetime.fromisoformat(other["sent_at"]))
    return gap <= timedelta(minutes=within_minutes)


def _fit(r: dict, other: dict) -> int:
    """How well an offer fits a reply's processor, generation, RAM, storage, touch and screen size (DEC-079, DEC-082):
    -1 when a value both state differs, else how many they share."""
    pairs = [(a, b) for a, b in zip(_stated(r, TELLS), _stated(other, TELLS)) if a and b]
    return -1 if any(a != b for a, b in pairs) else len(pairs)


MEDIA = ("photo", "video")  # DEC-152: sent with an offer, they go on its row
CONTACT_ACTION = {"call": "told \"Sure sir, our team will call you\": call them",  # DEC-153: Trader Questions' note
                  "referral": "told \"Thanks sir, noted\": contact the number they gave, or add it to the Traders tab"}
# DEC-155: another number given in a one-to-one chat: the requirement messages to this one stop
REFERRAL_STOPPED = ("requirement messages to this number stopped (opted_in unticked on the Traders tab): add the number "
                    "they gave to the Traders tab once its owner agrees to get messages; tick opted_in again here if they "
                    "meant both numbers")
LONE = ". No offer from them in the last {minutes} minutes: open it, then ask what they're offering"


def _loose_media(r: dict) -> bool:
    """DEC-152: a photo or video read as no stock list, going to a person (not one whose caption held an offer)."""
    return (r.get("item_index") is None and r.get("outcome") == "attachment_linked" and r.get("tab") == ESCALATIONS
            and r.get("attachment_kind") in MEDIA and not r.get("lot"))


def _spreads(r: dict, offers: list[dict], text: str | None) -> bool:
    """DEC-141: an answer naming no item may go to every offer one question asked about, unless it carries a price or
    a quantity, written in the message itself, and the offers are different models: "16500 incl gst" after a
    question about ten models was for some of them only. Variants of one model (RAM, touch) still share it."""
    said, numbers = r.get("extracted") or {}, set(re.findall(r"\d+", text or ""))
    priced = bool(set(re.findall(r"\d+", str(said.get("price_text") or ""))) & numbers)
    counted = isinstance(said.get("qty"), (int, float)) and str(int(said["qty"])) in numbers
    if not (priced or counted):
        return True
    return len({_model_key(o["record"]) or replies.label(o["record"]) for o in offers}) <= 1


ANSWER_FIELDS = {"condition": "condition_norm", "gst_rate": "gst_terms", "price": "unit_price_inr"}  # a question's key: the reader's field


def _answers(r: dict, field: str) -> bool:
    """The reading gives a detail our question asked (field: the keys asked, "ram_gb,storage_gb" or a pair "a+b")."""
    x = r.get("extracted") or {}
    return any(x.get(ANSWER_FIELDS.get(k, k)) is not None for k in re.split(r"[,+]", field) if k)


def _names_any(text: str | None, pool: list[dict]) -> bool:
    """The message itself names one of these offers' items: a model number or a brand ("27 with gst" names none)."""
    words = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
    return any(words & _tokens(o["record"]) or (_brand(o["record"]) and _brand(o["record"]) in words) for o in pool)


def _active(o: dict) -> datetime:
    """When an offer was last talked about: its latest version from the trader, or our latest message about it."""
    return max(datetime.fromisoformat(t) for t in (o["record"].get("sent_at"), o["state"].get("since")) if t)


def _brand(record: dict) -> str:
    return str((record.get("extracted") or {}).get("brand") or "").strip().lower()


def _meant(field: str, value: str | None):
    """A "what did they mean?" value as the record holds that field, or None when it isn't one of the allowed ones."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if field in NUMBERS:
        try:
            n = float(text)
        except ValueError:
            return None
        return None if n < 0 else int(n) if field in WHOLE else n
    if field == "touch":  # DEC-187: "touch and non-touch mixed" settles it: priced non-touch (DEC-117), flagged
        return {"touch": True, "non_touch": False, "mixed": False}.get(text)
    if field == "condition" and text == "mixed":  # DEC-187: grades mixed: As Is, the lower target (DEC-119), flagged
        return "as_is"
    allowed = [a.strip() for a in ANSWERS[field][1].split("|")]
    if len(allowed) > 1:
        return text if text in allowed else None
    return str(value).strip() or None  # a brand or a price, as written


def new_state() -> dict:
    return {"asked": [], "waiting": None, "field": None, "since": None, "reply_id": None, "pending": None,
            "counters": 0, "last_counter": None, "last_terms": None, "walk_away": None}


class Conversation:
    def __init__(self, s: Settings, store: Store, channel: Channel) -> None:
        self.s, self.store, self.ch = s, store, channel
        self.traders: dict[str, dict] = {}  # the Traders tab by phone digits (the job sets it each run)
        self.group_members: dict[str, set[str]] = {}  # DEC-125: a group's NJT members (numbers' digits, Meta ids)
        self.group_rows: list[dict] = []  # DEC-125: the Trader Groups tab as this pass read it
        self.lot_offers: dict[str, str] = {}  # the Lots tab's our_offer by lot id, as buyers wrote it (DEC-116; the job sets it)
        self.sending_enabled = False  # the Control tab's sending_enabled; False without a sheet (fail safe)
        self.sheet_read = False  # the job read the Control and Traders tabs this run
        self.busy: set[str] = set()  # chats whose newer message came in during this run, not read yet (DEC-072)
        self.newer = None  # chat → a message of theirs came in since the run began, not read yet: set by the jobs (DEC-132)
        self.changed: dict[str, dict] = {}  # records to save and write to the sheet, by record id
        self.drafter = None  # (message, context) → a DraftReply, or None: set by the jobs (an LLM call, DEC-046)
        self.interpreter = None  # (question, {field: allowed values}, replies) → Interpretation: set by the jobs (DEC-076)
        self.carry = None  # (message, record, the offer's record) → the record laid over the offer, or None (DEC-060)
        self.requote = None  # (the lot's first message, its lot, its rows) → the lot quoted over every picture (DEC-225)
        self.assume = None  # (record, details) → the record priced on what is assumed for them, or None (DEC-117)
        self.note_reader = None  # (the buyer's note, the offers they had) → NoteVerdict: set by the jobs (26 Nov)
        self.faqs: list[dict] = []  # the FAQ tab's active rows, as this pass read them (26 Nov)
        self.faq_picker = None  # (message, the question in short, FAQ questions) → the row's index or None: set by the jobs
        self._closing: dict[str, list[tuple[dict, str | None]]] = {}  # offers handed over this pass, by chat (DEC-118)
        self.counts: dict[str, int] = {}
        ask_order = s.decide["ask_order"]
        self.pairs = {f: "+".join(group) for group in s.decide.get("ask_together") or [] for f in group}
        self.asks = [f for f in ask_order if f in replies.QUESTIONS]
        self.checks = [f.removesuffix("_raw") for f in ask_order if f.removesuffix("_raw") in replies.CHECKS]
        # the questions and DEC-027's checks in the order they are asked (DEC-064: the checks right after the grade)
        self.order = [f.removesuffix("_raw") for f in ask_order if f in replies.QUESTIONS or f.removesuffix("_raw") in replies.CHECKS]
        # DEC-154: the deal-breakers, asked before the rest; with them, what the item is when the offer names no model
        self.first = set(s.decide.get("ask_first") or [])
        self.deal = set(deal_terms(s))  # DEC-244: all a barebone is asked
        self.unnamed = set(s.decide.get("ask_first_unnamed") or [])

    def _count(self, what: str) -> None:
        self.counts[what] = self.counts.get(what, 0) + 1

    def _record(self, offer: dict, **changes) -> dict:
        offer["record"] = {**offer["record"], **changes}
        self.changed[offer["record"]["record_id"]] = offer["record"]
        return offer["record"]

    def _save(self, offer: dict, status: str | None = None, **state) -> None:
        offer["state"] = {**offer["state"], **state}
        if status:
            offer["status"] = status
            self._record(offer, offer_status=status)
        if (stage := self._stage(offer)) != offer["record"].get("stage"):
            self._record(offer, stage=stage)  # the Offers Log row follows the conversation (26 Oct)
        self.store.save_offer(offer["offer_id"], offer["chat_id"], offer["thread_id"], offer["status"],
                              offer["record"], offer["state"])

    def _stage(self, o: dict) -> str:
        """Who has the offer and what it waits for, in words: the Offers Log's status (26 Oct)."""
        st, r, status = o["state"], o["record"], o["status"]
        if status in STAGES:
            return STAGES[status]
        if status == LOST_STATUS:
            return f"Lost: {plain.lost(r.get('lost_reason')).lower() or 'ended'}"
        if status == CLOSED and st.get("which"):
            return "Closed: the price went to their earlier offer" if st.get("moved") else "Closed: the trader didn't say which offer it was for"
        if status == CLOSED:
            return {"not_in_demand": "Closed: not in NJT's To Purchase",
                    "not_bought": "Closed: NJT doesn't buy i3 5th gen and older"}.get(r.get("outcome") or "", "Closed")
        row = self.store.outgoing_by_id(st["reply_id"]) if st.get("reply_id") else None
        what = "counter" if row and row["action"] == "counter_at_target" else "message"
        if st.get("waiting") == "draft" and row:
            if row["mode"] == "approve":
                return f"Agent's {what} waiting for your approval (Approve Replies)"
            if row["mode"] == "suggest":
                return f"Suggested {what} waiting for a buyer to send (Approve Replies)"
            return f"Agent's {what} couldn't go yet: see Approve Replies" if row["status"] in ("blocked", "failed") \
                else f"Agent's {what} about to go"
        if st.get("waiting") == "ask":
            return f"Agent asked \"{(row['edited_text'] or row['text'])[:80] if row else plain.fields(st.get('field'))}\": waiting for the trader"
        if st.get("waiting") == "check":
            return "Agent asked the Grade A checks: waiting for the trader"
        if st.get("waiting") == "counter":
            price = replies.shorthand(st["last_counter"]) if st.get("last_counter") else "?"
            return f"Our counter {price}{replies.GST_WORDS['en'].get(st.get('last_terms') or '', '')} sent: waiting for the trader"
        if status == WINNING_PENDING:
            return "Winning: waiting for NJT to confirm"
        if r.get("outcome") == "incomplete":
            return f"Agent will ask for: {plain.fields(r.get('missing')) or 'details'}"
        return "Agent will counter" if r.get("outcome") == "above_band" else "Open"

    def _context(self, chat: str, now: datetime) -> guardrails.Context:
        g, c, secrets = self.s.guardrails, self.s.channel, get_secrets()
        last, until = self.store.last_window_at(chat), self.store.takeover_until(chat)  # the 24-hour window (DEC-129)
        held = max(filter(None, [datetime.fromisoformat(until) if until else None, self._paused_until(chat)]), default=None)
        return guardrails.Context(
            now=now, kill_env=secrets.agent_sending_enabled, kill_sheet=self.sending_enabled,
            live_sending=bool(c["live_sending"]),
            allowed=guardrails.test_numbers(c, getattr(secrets, "allowed_test_recipients", None)),  # DEC-131
            staff={guardrails.chat_key(n) for n in c.get("njt_staff_numbers") or []}, trader=self.traders.get(chat),
            pilot_only=bool(c.get("pilot_traders_only")), takeover_until=held,
            last_inbound_at=datetime.fromisoformat(last) if last else None, window_hours=self.s.conversation["window_hours"],
            confirmation=g["subject_to_confirmation_text"], banned=g["banned_phrases"],
            llm_banned=g.get("llm_reply_banned") or [])

    # --- inbound ---------------------------------------------------------------------------------------

    def take(self, m: Message, records: list[dict]) -> list[dict]:
        """A trader message's records, each offer item filed in its thread. Returns the records as saved."""
        self._cancel(m.chat_id, "the trader wrote again")
        a_list = _list_sent(m, records)  # a file, or a picture read as a list (DEC-121)
        records = self._restated(m, records)  # one item, one record (DEC-140)
        joined = self._burst(m, records) if a_list else None  # a picture of the list sent with the ones before (DEC-225)
        if joined:
            records = self._join(m, records, joined)
        elif (lot := self._open_lot(m)) and self._for_lot(m, records, lot):  # about the chat's lot: on the lot's row,
            records = self._lot_note(m, records, lot)  # never an offer (DEC-091)
        # A stock list's items never take an answer or revision: a buyer handles the list (DEC-026, DEC-043)
        pool = [o for o in self.store.offers(m.chat_id, LINKABLE) if o["record"]["message_id"] != m.message_id
                and not _listed(o)]
        asking = [o for o in pool if _unsettled(o)]  # waiting on "which offer is this for?": it takes no answers (DEC-082)
        pool = [o for o in pool if o not in asking]
        out, filed = [], []  # filed: each offer item as saved, with what its thread waited on (DEC-066)
        open_before = bool(pool)
        one_item = sum(r.get("item_index") is not None for r in records) == 1  # several: each meant for its own item
        continued: list[dict] = []  # the offers this message's items continue, as they were before it
        for r in records:
            if r.get("item_index") is None or r.get("lot_id"):
                # a lot's rows are its quotation's, never offers of their own (DEC-091); a photo or video goes with
                # the offer it came with, or says what it is (DEC-152)
                out.append(self._placed(m, r) if _loose_media(r) else r)
                continue
            prev = self._link(r, m, pool) if pool and r.get("intent") in LINKED_INTENTS else None
            if prev is None and pool and r.get("intent") == "new_offer" and TEXT_LIST not in _flags(r):
                same = [o for o in pool if o["status"] == OPEN
                        and _same_item(r, o["record"], self.s.conversation.get("same_item_minutes") or 0)]
                if not same:  # DEC-211: restated with no model and no price, within the hour, the recap's offer too
                    same = [o for o in pool if o["status"] in (OPEN, WINNING_PENDING)
                            and _restated(r, o["record"], self.s.conversation.get("restated_item_minutes") or 0)]
                    if len(same) == 1:
                        r = {**r, "flags": _with_flag(r.get("flags"), "restated_item")}
                prev = same[0] if len(same) == 1 else None  # the same item offered again: that offer (DEC-078)
            if isinstance(prev, list) and one_item and not _names_any(m.text, prev) \
                    and len({o["state"].get("reply_id") for o in prev}) == 1 \
                    and all(o["state"].get("waiting") in ("ask", "check") for o in prev) and _spreads(r, prev, m.text):
                # one question asked them all, answered naming none in the trader's words ("14 inch, both"): each
                # one's answer (DEC-078, DEC-079, DEC-082); never a price or quantity over different models (DEC-141)
                for n, o in enumerate(prev, start=1):
                    pool.remove(o)
                    self._file(m, {**r, "record_id": f"{r['record_id']}-{n}"}, o, None, None, out, filed)
                continue
            several = [o["thread_id"] for o in prev] if isinstance(prev, list) else None
            if several:  # it could be more than one offer: the trader is asked which first (DEC-073)
                r, prev = {**r, "flags": _with_flag(r.get("flags"), "link_ambiguous")}, None
            if prev:
                pool.remove(prev)  # this message's other items can't link to it again
                continued.append(prev)
            elif not several and len(continued) == 1 and self.carry and r.get("intent") in LINKED_INTENTS \
                    and "references_previous" in _flags(r):
                # "both touch and non touch": a variant split off the offer its sibling continued keeps that offer's
                # details where the answer is silent, whatever the model copied (DEC-083)
                r = self.carry(m, r, continued[0]["record"]) or r
                r = {**r, "flags": _with_flag(r.get("flags"), "split_from_offer")}
            if prev or several or open_before or r.get("outcome") == "needs_human":
                reopened, which = None, None
            else:
                reopened, which = self._reopen(r, m)
            which = several or ([which] if which else None)
            if which and asking:  # the reply to our "which offer?" is read by _which: no second such question (DEC-082)
                out.append({**r, "outcome": "details_added", "tab": OFFERS_LOG, "offer_status": "answer_to_which_offer",
                            "reason": f"part of the answer to which offer {asking[0]['thread_id']} is for"})
                continue
            prev = prev or reopened
            self._file(m, r, prev, reopened, which, out, filed)
        asks = next((r["asks"] for r in records if r.get("asks")), [])  # questions for NJT: answered after the quiet window
        other = [a for a in asks if a["kind"] == "other"]
        source = bool(replies.NUMBER_ASKED.search(m.text or "")) or any(  # where we got their number (DEC-161)
            replies.NUMBER_SUMMARY.search(a.get("summary") or "") for a in other)
        identity = [a for a in other if replies.WHO_ASKED.search(a.get("summary") or "")  # in any words (DEC-144)
                    or replies.NUMBER_SUMMARY.search(a.get("summary") or "")]
        who = source or bool(identity) or bool(replies.WHO_IS.search(m.text or ""))
        if who:  # NJT's fixed answer covers it: no reply in the agent's own words as well (DEC-133)
            gone = identity or (other if len(other) == 1 else [])  # another question in it still gets its answer
            asks = [a for a in asks if a not in gone]
        mailing = [a for a in other if replies.EMAIL_SUMMARY.search(a.get("summary") or "")]
        email = replies.email_asked(m.text or "") or bool(mailing)  # our email or details (DEC-175)
        if email:  # its fixed answer covers it, as who we are does
            gone = mailing or ([a for a in asks if a["kind"] == "other"] if len(other) == 1 else [])
            asks = [a for a in asks if a not in gone]
        contact = replies.contact_asked(m.text or "", m.chat_id)  # a call, or another number (DEC-153)
        if contact:  # a person takes it: no reply in the agent's own words as well
            other = [a for a in asks if a["kind"] == "other"]
            gone = [a for a in other if re.search(r"\b(call|phone|number|contact)\b", a.get("summary") or "", re.I)]
            asks = [a for a in asks if a not in (gone or (other if len(other) == 1 else []))]
        # "stock nahi hai" said on its own, no offer of theirs under way (a decline has its own): its meaning needs no
        # reading, so it is no person's, even when the reading failed or found an answer with no item (DEC-236)
        no_stock = (not asks and not a_list and bool(replies.NO_STOCK.match(m.text or ""))
                    and not any(r.get("item_index") is not None for r in out) and not self.store.offers(m.chat_id, ACTIVE))
        if no_stock:
            out = [{**r, "status": "not_an_offer", "outcome": "not_an_offer", "tab": OFFERS_LOG,
                    "reason": "no stock, said on its own: not an offer"
                              + (" (the reading had failed)" if (r.get("reason") or "").startswith("extraction failed") else "")}
                   if r.get("status") == "needs_human" and r.get("item_index") is None and not r.get("attachment_kind")
                   else r for r in out]  # the text's record; a photo sent with it keeps its own
        self.store.set_quiet(m.chat_id, self._quiet_for(m, filed, out, asks))
        until = self.store.takeover_until(m.chat_id) or self.store.takeover_until("*")
        free = not (until and datetime.fromisoformat(until) > m.sent_at)
        called = bool(replies.CALL_HAPPENED.search(m.text or ""))  # 26 Nov: "as discussed on call", "call pe baat hui"
        shared = bool(replies.SHARED_ALREADY.search(m.text or ""))  # DEC-211: "already shared with your team / in the group"
        moved = 0
        if shared:  # the details are with NJT's people: its open offers are a person's, never asked from scratch
            n = self._to_buyer(m.chat_id, "the trader says the details are already with NJT's team or group")
            self.store.add_ask(m.message_id, m.chat_id, "already_shared",
                               "says the details are already with NJT's team or in a group: who has them?",
                               m.sent_at.isoformat(), status="needs_reply",
                               action=f"{n} open offer{'s' if n != 1 else ''} moved to a person; the trader heard it was noted")
            if free:
                self.store.set_hold(m.chat_id, "shared", m.message_id)
        if called or (contact and contact[0] == "call"):  # the deal moves to a call: its open offers are a person's
            moved = self._to_buyer(m.chat_id, "discussed on a call" if called else "the trader asked for a call")
        if called:
            self.store.add_ask(m.message_id, m.chat_id, "call_discussed",
                               "says it was discussed on a call: what was agreed? Note it in memory_notes (Traders tab)",
                               m.sent_at.isoformat(), status="needs_reply",
                               action=f"{moved} open offer{'s' if moved != 1 else ''} moved to a person; the agent "
                                      f"stays out of them")
        if contact:  # DEC-153: on Trader Questions for a person, and the trader hears it (unless a person is in the chat)
            kind, number = contact
            stop = kind == "referral" and not m.chat_id.startswith(guardrails.GROUP)  # DEC-155: the list stops here
            if stop:
                self._stop_list(m, number)
            summary = (f"asks for a call{' on ' + number if number else ''}" if kind == "call"
                       else f"gives another number to contact: {number}"
                       + (". Requirement messages to this number stopped" if stop else ""))
            action = CONTACT_ACTION[kind] if free else "a person is handling this chat"
            if kind == "call" and moved:
                action += f"; {moved} open offer{'s' if moved != 1 else ''} moved to a person"
            if stop:
                told = replies.REFERRAL_REPLY["en"][0]
                action = (f"told \"{told}\": " if free else "a person is handling this chat; ") + REFERRAL_STOPPED
            self.store.add_ask(m.message_id, m.chat_id, "call_request" if kind == "call" else "referral", summary,
                               m.sent_at.isoformat(), status="needs_reply", action=action)
            if free:
                self.store.set_hold(m.chat_id, kind if kind == "call" or stop else "referral_group", m.message_id)
        if free and (who or email):  # one answer: the email's says who we are too
            self.store.set_hold(m.chat_id, "email" if email else "number" if source else "who", m.message_id)
        elif free and not asks and replies.STOCK.match(m.text or "") and not a_list \
                and not any(r.get("item_index") is not None for r in out) and not self.store.offers(m.chat_id, ACTIVE):
            self.store.set_hold(m.chat_id, "stock", m.message_id)  # which models they have (DEC-134)
        elif free and no_stock and self.s.conversation.get("no_stock_reply"):
            self.store.set_hold(m.chat_id, "no_stock", m.message_id)  # let us know, or share the list (DEC-232)
        text_list = any(TEXT_LIST in _flags(r) for r in out)
        lot_answer = (any(r.get("outcome") == "lot_note" for r in out) and not a_list and not text_list
                      and not any(r.get("tab") == ESCALATIONS or r.get("lot") for r in out))
        if free and lot_answer:  # answers about the lot: acknowledged, never covered by "Got the list" (DEC-151)
            self.store.set_hold(m.chat_id, "lot_answer", m.message_id)
        elif not joined and not (until and datetime.fromisoformat(until) > m.sent_at) and (  # joined: its list's own
                a_list or text_list or any(r.get("tab") == ESCALATIONS for r in out)  # "Got the list" (DEC-225)
                or any(r.get("outcome") == "lot_note" or r.get("lot") for r in out)):  # a lot, or about one (DEC-091, DEC-094)
            # DEC-181: a person's row only for an email (DEC-176): its own words, not "will check and get back"
            mailed = next((MAIL_FLAGS[f] for r in out for f in _flags(r) if f in MAIL_FLAGS), None)
            mail_only = mailed and not any(r.get("outcome") == "lot_note" or r.get("lot") for r in out) and all(
                set(_flags(r)) & set(MAIL_FLAGS) for r in out if r.get("tab") == ESCALATIONS)
            self.store.set_hold(m.chat_id, "list" if a_list or text_list else mailed if mail_only else "offer",
                                m.message_id)  # "noted" or "got the list": after the quiet window (step)
        elif not (until and datetime.fromisoformat(until) > m.sent_at) and not asks and replies.GREETING.match(m.text or "") \
                and not any(r.get("item_index") is not None for r in out):
            self.store.set_hold(m.chat_id, "greeting", m.message_id)  # "hi sir" alone: hello back; thanks or ok: nothing
        if mode(self.s, "not_needed") != "off" and not (until and datetime.fromisoformat(until) > m.sent_at) \
                and not a_list and not text_list \
                and any(r.get("item_index") is not None and r.get("outcome") == "not_in_demand" for r in out):
            self.store.set_hold(m.chat_id, "not_needed", m.message_id)  # "we don't need this right now" (DEC-074)
        if mode(self.s, "not_bought") != "off" and not (until and datetime.fromisoformat(until) > m.sent_at) \
                and not a_list and not text_list \
                and any(r.get("item_index") is not None and r.get("outcome") == "not_bought" for r in out):
            self.store.set_hold(m.chat_id, "not_bought", m.message_id)  # "we don't buy i3 5th gen and older" (DEC-210)
        quoted = self._quoted(m)
        about = next(iter(quoted)) if len(quoted) == 1 else None  # a question about the offer it quotes (26 Oct)
        # a new price during a negotiation: its question ("can we do 15k?") is part of it, answered by the counter
        # or, after the second, by a person (DEC-068)
        negotiating = any(r.get("intent") in LINKED_INTENTS and st.get("counters") for r, st in filed)
        for a in asks:
            if called or (until and datetime.fromisoformat(until) > m.sent_at):  # a person is in the chat: theirs
                self.store.add_ask(m.message_id, m.chat_id, a["kind"], a.get("summary") or "", m.sent_at.isoformat(),
                                   status="needs_reply", about=about,
                                   action="discussed on a call: a person's" if called else "a person is handling this chat")
            elif negotiating and a["kind"] in NEGOTIATION_ASKS:
                self.store.add_ask(m.message_id, m.chat_id, a["kind"], a.get("summary") or "", m.sent_at.isoformat(),
                                   status="with_offer", action="part of the negotiation: our counter, or a person after "
                                                               "the second, answers it", about=about)
            else:
                self.store.add_ask(m.message_id, m.chat_id, a["kind"], a.get("summary") or "", m.sent_at.isoformat(),
                                   about=about)
        return out

    def _placed(self, m: Message, r: dict) -> dict:
        """DEC-152: a photo or video the agent doesn't read (not a stock list), which went to a person saying only
        "Photo or file: photo". Sent within conversation.photo_offer_minutes after an offer from this chat, it goes
        on that offer's row (its link, flagged photos_sent), with no row of its own; sent within
        hold_same_kind_minutes after another one with no offer around, on that one's row (one row for a burst);
        else it stays for a person, saying what it is and what to do."""
        kind = r.get("attachment_kind") or "photo"
        link = r.get("media_ref") or ""
        window = timedelta(minutes=self.s.conversation.get("photo_offer_minutes") or 30)
        near = [o for o in self.store.offers(m.chat_id, (OPEN, WINNING_PENDING, ESCALATED, HUMAN))
                if o["record"].get("item_index") is not None and not _listed(o)
                and timedelta(0) <= m.sent_at - datetime.fromisoformat(o["record"]["sent_at"]) <= window]
        if near:
            o = max(near, key=lambda o: datetime.fromisoformat(o["record"]["sent_at"]))
            links = [*(o["record"].get("media_ref") or "").split(), *([link] if link else [])]
            self._record(o, media_ref=" ".join(dict.fromkeys(links)) or None,
                         flags=_with_flag(o["record"].get("flags"), "photos_sent"))
            self._save(o)
            when = datetime.fromisoformat(o["record"]["sent_at"]).astimezone(IST)
            self._count("photos and videos put on their offer's row")
            return {**r, "outcome": "details_added", "tab": OFFERS_LOG, "offer_status": "media_for_offer",
                    "reason": f"a {kind} sent with their offer of {replies.label(o['record'])} ({when:%H:%M}): on that offer's row"}
        burst = timedelta(minutes=self.s.conversation.get("hold_same_kind_minutes", 10))
        for prev in reversed(self.store.chat_messages(m.chat_id, m.sent_at, 10)):
            if m.sent_at - prev.sent_at > burst:
                break
            first = next((x for x in self.store.records_for(prev.message_id) if _loose_media(x)), None)
            if first:
                links = [*(first.get("media_ref") or "").split(), *([link] if link else [])]
                n = len(links)
                what = first.get("reason", "").split(". No offer from them")[0]
                head = what if n < 2 else f"{n} photos or videos in a row; the first: {what}"
                updated = {**first, "media_ref": " ".join(dict.fromkeys(links)) or None,
                           "reason": head + LONE.format(minutes=int(window.total_seconds() // 60))}
                self.store.save_records([updated])
                self.changed[updated["record_id"]] = updated
                self._count("photos and videos put on the burst's row")
                return {**r, "outcome": "details_added", "tab": OFFERS_LOG, "offer_status": "media_burst",
                        "reason": f"one of a burst of photos or videos: on {first['record_id']}'s row"}
        return {**r, "reason": (r.get("reason") or f"a {kind}") + LONE.format(minutes=int(window.total_seconds() // 60))}

    def _restated(self, m: Message, records: list[dict]) -> list[dict]:
        """DEC-140: one message never gives one item two records. An item offered anew that is the same item as an
        answer in the same message ("Lenovo ThinkPad T14 Gen 2 i5 11th A grade", read both as an offer and as the
        answer to "Which brand? Grade A or as-is?") is that answer: what it states that the answer doesn't is laid
        under it, and its own record stays as a note, so no second offer asks the rate again."""
        items = [r for r in records if r.get("item_index") is not None and not r.get("lot_id")]
        answers = [r for r in items if r.get("intent") in LINKED_INTENTS]
        out = list(records)
        for a in [r for r in items if r.get("intent") == "new_offer" and TEXT_LIST not in _flags(r)]:
            same = [b for b in answers if _same_item(a, b)]
            if len(same) != 1:
                continue
            b = same[0]
            merged = (self.carry(m, b, a) if self.carry else None) or b  # the answer's words win, the offer's fill in
            new_b = {**merged, "intent": b["intent"], "flags": _with_flag(merged.get("flags"), "restated_in_answer")}
            out[out.index(b)] = answers[answers.index(b)] = new_b
            out[out.index(a)] = {**a, "item_index": None, "outcome": "details_added", "tab": OFFERS_LOG,
                                 "offer_status": "restated_in_answer",
                                 "reason": "the same item as the answer in this message: one offer"}
            self._count("an item restated in an answer: one offer")
        return out

    def _file(self, m: Message, r: dict, prev: dict | None, reopened: dict | None, which: list | None,
              out: list[dict], filed: list[tuple[dict, dict]]) -> None:
        """One offer item filed: a new thread, or the next version of the offer it continues."""
        if prev and prev["status"] == WINNING_PENDING:  # Winning stays Winning: the answer only adds details
            added = {k: r[k] for k in replies.CHECKS if r.get(k)}
            if r.get("qty") and not prev["record"].get("qty"):  # "only 1" to "How many pcs?" (DEC-081)
                added["qty"] = r["qty"]
            self._record(prev, **added)
            self._save(prev)
            out.append({**r, "outcome": "details_added", "tab": OFFERS_LOG, "offer_status": "added_to_winning_offer",
                        "reason": f"details for a Winning offer ({prev['thread_id']})"})
            filed.append((r, {"waiting": "check"}))  # an answer about a Winning offer settles what it was asked
            return
        buyers = bool(prev) and prev["status"] == HUMAN  # read before it is superseded (9 Dec: an answer gave a
        if prev:                                          # buyer's offer back to the agent)
            if self.carry:  # what the answer leaves out is kept from the offer, never erased (DEC-060)
                r = self.carry(m, r, prev["record"]) or r
            if reopened:
                r = {**r, "flags": _with_flag(r.get("flags"), "reopened")}
            self._save(prev, SUPERSEDED)
        x = r.get("extracted") or {}
        hint = {k: v for k, v in (r.get("from_requirement") or {}).items() if x.get(k) in (None, "", "unknown")}
        if not prev and self.carry and hint:  # DEC-192: what our list's line says of the item, for what they left out
            r = self.carry(m, {**r, "extracted": {**x, **hint}}, r) or r
            r = {**r, "flags": _with_flag(r.get("flags"), "item_from_our_list")}
        if not prev and self.carry and _named(r) and (loose := self._loose_detail(m)):
            # DEC-189 (25 Nov: "A grade", then the offer two minutes later, and the grade was asked again): a detail the
            # trader sent just before, naming no item, is this offer's; what the offer states wins (DEC-060)
            r = self.carry(m, r, loose["record"]) or r
            r = {**r, "flags": _with_flag(r.get("flags"), "detail_from_previous_message")}
            self._save(loose, SUPERSEDED)
        status = HUMAN if buyers else status_for(r)
        if status == OPEN and not prev and not _listed({"record": r}) and self._buyer_active(m.chat_id, m.sent_at):
            # DEC-185 (25-26 Nov: the agent asked about offers a buyer was negotiating, once its pause ended): the buyer's
            status = HUMAN
            r = {**r, "reason": "; ".join(filter(None, [r.get("reason"), "a buyer is handling this chat"]))}
        after = None
        if status == ESCALATED and self._collects_first(r, prev):  # asked first, a person at the end (DEC-118)
            after, status = {"outcome": r.get("outcome"), "reason": r.get("reason") or ""}, OPEN
            r = {**r, "outcome": "incomplete", "tab": OFFERS_LOG}
        thread = prev["thread_id"] if prev else r["record_id"]
        offer = {"offer_id": r["record_id"], "chat_id": m.chat_id, "thread_id": thread, "status": "",
                 "record": {**r, "thread_id": thread}, "state": {**(dict(prev["state"]) if prev else new_state()), "after": after}}
        if which:
            offer["state"]["which"] = which  # asked first: that offer, or a new one (DEC-071)
            offer["record"]["sheet_hidden"] = True  # no row until it is settled (DEC-077)
        self._save(offer, status, **({} if status in ACTIVE else {"waiting": None}))  # an ended thread waits on nothing
        out.append(offer["record"])
        filed.append((offer["record"], offer["state"]))

    def _loose_detail(self, m: Message) -> dict | None:
        """DEC-189: the chat's offer, from conversation.loose_detail_minutes before this message, that names no item
        (no brand, model or processor) and holds only details: the grade, GST terms or a quantity."""
        within = timedelta(minutes=self.s.conversation.get("loose_detail_minutes", 10))
        for o in reversed(self.store.offers(m.chat_id, (OPEN, ESCALATED))):
            x = o["record"]
            if _named(x) or not x.get("sent_at") or x.get("message_id") == m.message_id:
                continue
            if not timedelta(0) <= m.sent_at - datetime.fromisoformat(x["sent_at"]) <= within:
                continue
            e = x.get("extracted") or {}
            if (x.get("condition") not in (None, "unknown") or (e.get("gst_terms") or "unknown") != "unknown"
                    or x.get("qty") or e.get("qty")):
                return o
        return None

    def _buyer_active(self, chat: str, at: datetime) -> bool:
        """DEC-185: a buyer wrote in this chat from the Business app within guardrails.buyer_active_hours."""
        hours = self.s.guardrails.get("buyer_active_hours")
        if not hours or chat.startswith(guardrails.GROUP):
            return False
        since = at - timedelta(hours=hours)
        return any(x.direction == "echo" and x.sent_at >= since
                   for x in self.store.chat_messages(chat, at + timedelta(seconds=1), 60))

    def _quiet_for(self, m: Message, filed: list[tuple[dict, dict]], out: list[dict], asks: list) -> int:
        """DEC-066: how long the trader must be quiet before the agent answers, decided from this message. Short
        (conversation.quiet_short_seconds) when it is complete: it answers all the agent asked of its offer, accepts
        or declines our counter, brings a new price after it, is an offer with model, price and quantity, a greeting or
        a question for NJT. Middling (quiet_partial_seconds, DEC-068) after half an answer to a joint question. Long
        (quiet_window_seconds) when more is likely coming: an offer without its price or quantity, a photo or file
        (they come in bursts), anything else."""
        c = self.s.conversation
        long = c["quiet_window_seconds"]
        short = min(c.get("quiet_short_seconds", long), long)
        partial = min(c.get("quiet_partial_seconds", long), long)
        if m.attachment_kind:
            return long
        if {r.get("intent") for r in out} & {"acceptance", "decline"}:
            return short
        if filed:
            ready = {_readiness(r, st) for r, st in filed}
            return short if ready == {"done"} else long if "more" in ready else partial
        return short if asks or replies.GREETING.match(m.text or "") else long

    def _quoted(self, m: Message) -> set[str]:
        """The offers (thread ids) a trader's message quotes: one of our messages about them, or one of their own
        offer messages."""
        if not m.reply_to:
            return set()
        quoted = {t for row in self.store.outgoing(("sent",), m.chat_id) if row["provider_message_id"] == m.reply_to
                  for t in row["offer_ids"]}
        return quoted | {o["thread_id"] for o in self.store.offers(m.chat_id, EVERY) if o["record"]["message_id"] == m.reply_to}

    def _link(self, r: dict, m: Message, pool: list[dict]) -> dict | list[dict] | None:
        """The offer an answer or revision continues (spec §6.2; DEC-073): the one it quotes; else told apart by what
        it names (a model number, else the brand; one model by processor, generation, RAM and storage: DEC-079), then
        the one our latest message was about (a counter or a question), then the one the trader was just talking about when every other is older than
        conversation.recent_offer_minutes (DEC-077), then an open offer before a Winning one. None: a new offer (it
        names another model). Several left: those offers; the trader is asked which."""
        if m.reply_to:  # quoting our ask or counter, or one of the trader's own offer messages
            quoted = self._quoted(m)
            if quoted:
                hit = [o for o in pool if o["thread_id"] in quoted]
                if not hit:
                    return None  # it quotes an offer that has ended: a new offer
                if len(hit) == 1:
                    return hit[0]
                pool = hit
        if r.get("intent") == "details_answer" and not _names_any(m.text, pool):  # DEC-240: our question and
            asked = [o for o in pool if o["state"].get("waiting") in ("ask", "check")  # another item's counter out:
                     and _answers(r, o["state"].get("field") or "")]  # the details go to the item asked for them
            if len(asked) == 1:
                return asked[0]
        if not _names_any(m.text, pool) and (countered := self._under_counter(m, pool)):
            pool = countered  # "27 with gst" after our counter or "your best price?": the countered offer (DEC-081)
            if len(pool) == 1:
                return pool[0]
        if words := _tokens(r):
            scores = {o["offer_id"]: len(words & _tokens(o["record"])) for o in pool}
            best = max(scores.values())
            pool = [o for o in pool if scores[o["offer_id"]] == best] if best else [o for o in pool if not _tokens(o["record"])]
            if not pool:
                return None  # another model: a new offer
        if (brand := _brand(r)) and len(pool) > 1:
            pool = [o for o in pool if _brand(o["record"]) == brand] or pool
        if len(pool) > 1 and any(_stated(r, TELLS)):  # one model: told apart by its specs, touch, screen (DEC-079, DEC-082)
            fits = {o["offer_id"]: _fit(r, o["record"]) for o in pool}
            if (best := max(fits.values())) >= 0:
                pool = [o for o in pool if fits[o["offer_id"]] == best]
        waiting = [o for o in pool if o["state"].get("waiting") and o["state"].get("since")]
        if len(pool) > 1 and waiting:  # what the trader answers: our latest message, a counter or a question
            last = max(o["state"]["since"] for o in waiting)
            pool = [o for o in waiting if o["state"]["since"] == last]
        if len(pool) > 1:  # real chats keep Winning offers for days: the one just discussed (DEC-077)
            window = timedelta(minutes=self.s.conversation.get("recent_offer_minutes", 30))
            pool = [o for o in pool if m.sent_at - _active(o) <= window] or pool
        if len(pool) > 1:
            pool = [o for o in pool if o["status"] == OPEN] or pool
        return pool[0] if len(pool) == 1 else pool

    def _under_counter(self, m: Message, pool: list[dict]) -> list[dict]:
        """The offers under our counter, when the agent's latest message the trader could be answering was that counter
        or our ask for their best price (DEC-081); else none."""
        said = [r for r in self.store.outgoing(("sent",), m.chat_id)
                if r["action"] in ANSWERABLE and datetime.fromisoformat(r["created_at"]) < m.sent_at]
        if not said or said[-1]["action"] not in ("counter_at_target", "ask_best_price"):
            return []
        return [o for o in pool if o["state"].get("waiting") == "counter"]

    def _reopen(self, r: dict, m: Message) -> tuple[dict | None, str | None]:
        """DEC-071: a new price naming no item, with no open offer in the chat, is for the trader's
        latest offer. When that ended (lost, or closed) within decide.reopen_within_hours of its last message, it
        opens again with the price: (that offer, None). Ended longer ago: (None, its thread), asked about first."""
        if r.get("intent") != "price_revision" or any((r.get("extracted") or {}).get(k) for k in ("brand", "model_raw", "cpu_tier")):
            return None, None
        offers = [o for o in self.store.offers(m.chat_id, (*LINKABLE, LOST_STATUS, ESCALATED, CLOSED))
                  if o["record"]["message_id"] != m.message_id and not _listed(o)]
        last = offers[-1] if offers else None
        if not last or last["status"] not in (LOST_STATUS, CLOSED):
            return None, None
        hours = (m.sent_at - datetime.fromisoformat(last["record"]["sent_at"])).total_seconds() / 3600
        return (last, None) if hours <= self.s.decide["reopen_within_hours"] else (None, last["thread_id"])

    def _latest(self, chat: str, thread: str) -> dict | None:
        """A thread's latest version, whatever its status (superseded versions aside)."""
        return next((o for o in reversed(self.store.offers(chat, (*LINKABLE, LOST_STATUS, ESCALATED, CLOSED)))
                     if o["thread_id"] == thread), None)

    def _which(self, o: dict, hours: float, now: datetime) -> bool:
        """The trader's answer to which offer their price is for. One earlier offer that ended (DEC-071: "is this for
        the <item> you sent earlier, or a new offer?"): "the earlier one" (conversation.which_offer_words) moves the
        price to it, which opens again; anything else keeps it a new offer; no answer within decide.ask_timeout_hours
        closes it, no person needed. Several open offers (DEC-073: "is this for the <A> or the <B>?"): the one the
        answer names (its model or brand) gets the price, each of them when it names several (DEC-141); "new" keeps it
        a new offer; an answer that names none, or no answer, goes to a person. True while it still waits."""
        st = o["state"]
        threads = st["which"] if isinstance(st["which"], list) else [st["which"]]
        options = [x for t in threads if (x := self._latest(o["chat_id"], t)) and x["offer_id"] != o["offer_id"]]
        several = len(threads) > 1
        replied = self.store.inbound_since(o["chat_id"], st["since"])
        if not replied:
            if hours <= self.s.decide["ask_timeout_hours"]:
                return True
            self._record(o, sheet_hidden=False)  # settled without an answer: its row shows (DEC-077)
            if several:
                self._hand_over(o["chat_id"], o, "asked which offer the price was for: no reply", now)
            else:
                self._record(o, reason="the trader didn't say whether the price was for their earlier offer or a new one")
                self._save(o, CLOSED, waiting=None)
            return False
        row = self.store.outgoing_by_id(st["reply_id"]) if st.get("reply_id") else None
        spec = ("; ".join(f"{n}: the {replies.label(x['record'])}" for n, x in enumerate(options, start=1)) + "; new: a new offer"
                + ("; when it is for several, their numbers separated by commas" if several else ""))
        result = self._meaning(row["edited_text"] or row["text"] if row else "Which offer is this price for?",
                               {"offer": spec}, replied)
        value = next((str(a.value).strip().lower() for a in (result.answers if result and not result.unclear else [])
                      if a.field == "offer" and a.value), "")
        picks = [int(n) for n in re.findall(r"\d+", value) if 1 <= int(n) <= len(options)] if value != "new" else []
        chosen = [options[n - 1] for n in dict.fromkeys(picks)][: len(options) if several else 1]
        if chosen:
            self._move(o, chosen)
            return False
        self._record(o, sheet_hidden=False)  # a new offer, or one for a person: its row shows (DEC-077)
        if several and value != "new":
            self._hand_over(o["chat_id"], o, "asked which offer the price was for: the reply didn't say", now,
                            quote=replied[-1].message_id)
            return False
        self._save(o, waiting=None)  # a new offer: asked for its details like any other
        return False

    def _meaning(self, question: str, fields: dict[str, str], replied: list[Message]):
        """DEC-076: one "what did they mean?" call; None without a model, or when the call failed."""
        if not self.interpreter:
            return None
        try:
            return self.interpreter(question, fields, [m.text or "" for m in replied])
        except Exception:
            self._count("what-did-they-mean check failed")
            return None

    def _understood(self, o: dict, st: dict, replied: list[Message], keys: list[str]) -> bool:
        """A reply that didn't settle the agent's questions, read once more for what it means (DEC-076), for every
        question still open (DEC-084). True when that settled something and the offer moved on."""
        fields = [p for k in keys for p in sorted(_lacking(o["record"], k)) if p in ANSWERS]
        if "gst_rate" in fields and self.carry:  # "18%" is read by code, before any AI call (PUR-CR-024)
            told = {gst.rate(m.text, asked=True) for m in replied} - {None}
            if len(told) == 1 and self._apply(o, replied[-1], {"gst_terms": f"plus_gst_{told.pop()}"}):
                return True
        row = self.store.outgoing_by_id(st["reply_id"]) if st.get("reply_id") else None
        if not (fields and row and self.carry):
            return False
        question = f"{row['edited_text'] or row['text']}\nANSWER FOR: {replies.label(o['record'])}"  # one item of the list (DEC-081)
        result = self._meaning(question, {f: ANSWERS[f][1] for f in fields}, replied)
        if not result or result.unclear:
            return False
        changes = {ANSWERS[a.field][0]: v for a in result.answers
                   if a.field in fields and (v := _meant(a.field, a.value)) is not None}
        mixed = [f"{a.field}_mixed" for a in result.answers if a.field in fields and str(a.value).strip().lower() == "mixed"]
        return bool(changes) and self._apply(o, replied[-1], changes, mixed)

    def _apply(self, o: dict, m: Message, changes: dict, flags: list[str] = ()) -> bool:
        """What the reply meant, laid over the offer as an answer would be, and priced again (DEC-076)."""
        before = o["record"].get("extracted") or {}
        reading = {k: None for k in ExtractedItem.model_fields} | {k: before[k] for k in READING_KEYS if k in before} | changes
        r = {**o["record"], "record_id": f"{m.message_id}-meant", "message_id": m.message_id, "intent": "details_answer",
             "extracted": reading}
        new = self.carry(m, r, o["record"])
        if not new:
            return False
        new = {**new, "thread_id": o["thread_id"], "flags": _with_flag(new.get("flags"), "reply_interpreted")}
        for flag in flags:  # DEC-187: "touch_mixed", "condition_mixed": for the buyer, on the Offers Log
            new["flags"] = _with_flag(new["flags"], flag)
        buyers = o["status"] == HUMAN  # read before it is superseded, as in _file
        self._save(o, SUPERSEDED)
        version = {"offer_id": new["record_id"], "chat_id": o["chat_id"], "thread_id": o["thread_id"], "status": "",
                   "record": new, "state": {**o["state"], "waiting": None}}
        status = HUMAN if buyers else status_for(new)
        self._save(version, status, **({} if status in ACTIVE else {"waiting": None}))
        self._count("reply read for its meaning")
        return True

    def _move(self, o: dict, targets: list[dict]) -> None:
        """The price the trader said is for other offers (one, or several, DEC-141): laid over each as a revision
        would be (one that had ended opens again); the offer the price came as closes."""
        m = self.store.get_message(o["record"]["message_id"])
        for target in targets:
            r = {**o["record"], "record_id": f"{o['record']['record_id']}-to-{target['thread_id']}"}
            if self.carry and m:
                r = self.carry(m, r, target["record"]) or r
            ended = target["status"] in (LOST_STATUS, CLOSED)
            flags = _with_flag(r.get("flags"), "reopened") if ended else r.get("flags")
            r = {**r, "flags": flags, "thread_id": target["thread_id"]}
            buyers = target["status"] == HUMAN  # read before it is superseded, as in _file
            self._save(target, SUPERSEDED)
            version = {"offer_id": r["record_id"], "chat_id": o["chat_id"], "thread_id": target["thread_id"], "status": "",
                       "record": r, "state": {**target["state"], "waiting": None}}
            status = HUMAN if buyers else status_for(r)
            self._save(version, status, **({} if status in ACTIVE else {"waiting": None}))
        names = ", ".join(dict.fromkeys(replies.label(t["record"]) for t in targets))
        self._record(o, reason=f"the trader said the price is for {names}")
        self._save(o, CLOSED, waiting=None, moved=True)

    def on_echo(self, m: Message, now: datetime) -> None:
        """A buyer wrote from the Business app: the chat is theirs for a while (spec §10, takeover). In a trader's group
        (DEC-125) a buyer is a member like the trader: see _group_buyer."""
        if (m.chat_id or "").startswith(guardrails.GROUP):
            return self._group_buyer(m, now)
        chat = m.chat_id or ("*" if self.s.conversation["unknown_echo"] == "pause_all" else "")
        if not chat:
            return
        called = bool(replies.CALL_HAPPENED.search(m.text or ""))  # 26 Nov: "as discussed on call": a deal, not an intro
        if chat != "*" and not self._live(chat, now) and not called:  # DEC-099: an intro or a check-in, not a takeover
            self._count("buyer messages to a quiet chat: no takeover")
            return
        until, current = now + timedelta(hours=self.s.guardrails["takeover_pause_hours"]), self.store.takeover_until(chat)
        if not current or datetime.fromisoformat(current) < until:  # never shortens a longer pause (buyer_has_it)
            self.store.set_takeover(chat, until.isoformat())
        self.store.clear_holds(None if chat == "*" else chat)  # the buyer answers instead
        self._cancel(None if chat == "*" else chat, "a person took over the chat", everything=True)
        for offer in self.store.offers(None if chat == "*" else chat, ACTIVE):
            self._save(offer, HUMAN)
        for a in self.store.asks(None if chat == "*" else chat, ("open", "replying", "needs_reply")):
            if chat == "*":  # an echo whose chat can't be told: no chat is known to be answered
                self.store.update_ask(a["ask_id"], status="needs_reply", action="every chat paused: a buyer wrote somewhere")
            else:
                self.store.update_ask(a["ask_id"], status="buyer_replied", action="a buyer replied")
        self._count("takeovers")

    def buyer_holds(self, now: datetime) -> None:
        """26 Nov, the Traders tab's buyer_has_it: a person has this trader (on a call, or in the app). Ticked: the chat
        is the buyer's until it is unticked: drafts cancelled, offers to the buyer, nothing sent (no questions,
        counters, reminders or requirement messages), everything still recorded. Unticked: the buyer's note
        (memory_notes) is read first. The offers they had are done: the agent takes the trader's new messages (those
        offers stay the buyer's). Not said: Trader Questions asks the buyer to write how they ended, and the trader
        stays with the buyer until a note says they are done. Only on a pass that read the Traders tab."""
        if not self.sheet_read:
            return
        held = self.store.buyer_holds()
        for chat, trader in self.traders.items():
            row, ticked = held.get(chat), guardrails._yes(trader.get("buyer_has_it"))
            state = (row or {}).get("state")
            if ticked and state != "held":
                self._take_for_buyer(chat, now)
            elif not ticked and state in ("held", "asked"):
                self._hand_back(chat, row, " ".join(str(trader.get("memory_notes") or "").split())[:1000], now)

    def _take_for_buyer(self, chat: str, now: datetime) -> None:
        why = "a buyer has this trader (buyer_has_it, Traders tab)"
        self.store.set_takeover(chat, BUYER_HOLD_UNTIL)
        self.store.clear_holds(chat)
        self._cancel(chat, why, everything=True)
        for offer in self.store.offers(chat, ACTIVE):
            self._save(offer, HUMAN)
        for a in self.store.asks(chat, ("open",)):
            self.store.update_ask(a["ask_id"], status="needs_reply", action=why)
        self.store.set_buyer_hold(chat, "held", now.isoformat(), now.isoformat())
        self._count("buyer_has_it: a buyer took the trader")

    def _hand_back(self, chat: str, row: dict, note: str, now: datetime) -> None:
        """buyer_has_it unticked: the agent carries on only when the buyer's note says the offers they had are done."""
        if row["state"] == "asked" and note == (row.get("note") or ""):
            return  # the same note that didn't say: still waiting for the buyer
        had = [o for o in self.store.offers(chat, (*ACTIVE, HUMAN, ESCALATED))][-10:]
        verdict, why = "unclear", "no note"
        if note and self.note_reader:
            offers = "\n".join(f"- {replies.label(o['record'])} ({STAGES.get(o['status'], o['status'])}, offered "
                               f"{_day(o['record'].get('sent_at'))})" for o in had) or "(none recorded)"
            text = (f"TODAY: {now.astimezone(IST):%d %b %Y %H:%M}\nTHE BUYER TOOK THE TRADER ON: {_day(row['since'])}\n"
                    f"OFFERS THE BUYER HAD:\n{offers}\n\nTHE BUYER'S NOTE:\n{note}")
            try:
                v = self.note_reader(text)
                verdict, why = v.offers_closed, " ".join((v.why or "").split())[:200]
            except Exception as e:
                verdict, why = "unclear", f"the note couldn't be read ({type(e).__name__})"
        ask_id = f"{chat}:buyer_hold:{row['since'][:16]}"
        if verdict == "yes":
            for o in self.store.offers(chat, ACTIVE):  # what came in meanwhile was the buyer's too
                self._save(o, HUMAN)
            self.store.set_takeover(chat, now.isoformat())
            self.store.set_buyer_hold(chat, "released", row["since"], now.isoformat(), note, f"yes: {why}")
            self.store.update_ask(ask_id, status="buyer_replied", action=f"the buyer's note says the offers are done "
                                                                           f"({why}): the agent takes new messages")
            self._count("buyer_has_it unticked: the note says done, the agent carries on")
            return
        last = next((m for m in reversed(self.store.chat_messages(chat, now + timedelta(seconds=1), 20))
                     if m.direction == "inbound"), None)
        action = (f"buyer_has_it unticked, but {'there is no note' if not note else 'the note does not say they are done: ' + why}"
                  f". The agent sends this trader nothing until memory_notes says how the offers ended (e.g. \"all "
                  f"closed\", \"bought\", \"dropped\")")
        self.store.add_ask(last.message_id if last else ask_id, chat, "buyer_hold",
                           "how did the offers you handled end? Write it in memory_notes on the Traders tab",
                           now.isoformat(), status="needs_reply", action=action, ask_id=ask_id)
        self.store.update_ask(ask_id, status="needs_reply", action=action)
        self.store.set_buyer_hold(chat, "asked", row["since"], now.isoformat(), note, f"{verdict}: {why}")
        self._count("buyer_has_it unticked: the note doesn't say, a buyer is asked")

    def _to_buyer(self, chat: str, why: str) -> int:
        """26 Nov: the chat's open offers are a person's (a call happened, or the trader asked for one): their unsent
        drafts cancelled; the agent never comes back to them. How many moved."""
        offers = self.store.offers(chat, ACTIVE)
        ids = {o["thread_id"] for o in offers}
        for row in self.store.outgoing(UNSENT, chat):
            if ids & set(row["offer_ids"] or []):
                self.store.update_outgoing(row["reply_id"], status="cancelled", detail=why)
                self._release(row)
        for o in offers:
            self._save(o, HUMAN)
        if offers:
            self._count(f"offers to a person: {why}")
        return len(offers)

    def _group_buyer(self, m: Message, now: datetime) -> None:
        """DEC-125: an NJT member wrote in a trader's group. Not a takeover of the group: the agent only holds its
        messages there for groups.buyer_quiet_minutes, so it never talks over a person, then carries on. An offer passes
        to the buyer only when the message touches it: it replies to the offer's message or to one of our messages
        about it, or names its model. That offer's unsent drafts are cancelled; the others stay with the agent."""
        chat = m.chat_id
        quiet = (getattr(self.s, "groups", None) or {}).get("buyer_quiet_minutes", 10)
        until, current = now + timedelta(minutes=quiet), self.store.takeover_until(chat)
        if not current or datetime.fromisoformat(current) < until:  # never shortens a longer pause
            self.store.set_takeover(chat, until.isoformat())
        ours = self.store.outgoing_by_id(m.reply_to) if m.reply_to else None
        quoted, text = set((ours or {}).get("offer_ids") or []), (m.text or "").lower()
        touched = []
        for o in self.store.offers(chat, ACTIVE):
            r = o["record"]
            model = str((r.get("extracted") or {}).get("model_raw") or "").strip().lower()
            named = len(model) >= 3 and re.search(rf"(?<!\w){re.escape(model)}(?!\w)", text)
            if (m.reply_to and r.get("message_id") == m.reply_to) or o["offer_id"] in quoted or named:
                touched.append(o)
        ids = {o["offer_id"] for o in touched}
        for row in self.store.outgoing(UNSENT, chat):
            if ids & set(row["offer_ids"] or []):
                self.store.update_outgoing(row["reply_id"], status="cancelled", detail="a buyer took this offer in the group")
                self._release(row)
        for o in touched:
            self._save(o, HUMAN)
        self._count("group buyer messages: " + ("offers taken" if touched else "held only"))

    def _paused_until(self, chat: str) -> datetime | None:
        """DEC-125: the Trader Groups row's paused_until (a date, or a date and time, India time), else None."""
        if not chat.startswith(guardrails.GROUP):
            return None
        value = str((self.traders.get(chat) or {}).get("paused_until") or "").strip()
        try:
            at = datetime.fromisoformat(value) if value else None
        except ValueError:
            return None
        return at if at is None or at.tzinfo else at.replace(tzinfo=IST)

    def _live(self, chat: str, now: datetime) -> bool:
        """DEC-099: whether a buyer's message from the Business app takes the chat over: the trader wrote there within
        conversation.echo_takeover_hours, or an offer or a question of theirs is open. A message into a quiet chat
        ("this is NJT's new number, please save it") is kept as context and the agent carries on; the buyer's next
        message, once the trader has answered, takes over. Without the setting every echo takes over."""
        hours = self.s.conversation.get("echo_takeover_hours")
        if hours is None:
            return True
        last = self.store.last_inbound_at(chat)
        if last and now - datetime.fromisoformat(last) <= timedelta(hours=hours):
            return True
        return bool(self.store.offers(chat, ACTIVE) or self.store.asks(chat, ("open", "replying", "needs_reply")))

    def on_status(self, message_id: str, status: str, error: str | None, now: datetime) -> None:
        """A delivery report on a message we sent (by WhatsApp's id, or our own client id)."""
        row = self.store.outgoing_by_id(message_id)
        if not row:
            return
        if row["status"] == "unconfirmed" and status not in UNDELIVERED:  # it did go: finish what the send started
            self._sent(row, row["edited_text"] or row["text"], message_id, now)
        elif status in UNDELIVERED and row["status"] == "sent":
            self.store.update_outgoing(row["reply_id"], status="undelivered", detail=f"not delivered: {error or status}")
            for o in self.store.offers(row["chat_id"], ACTIVE):
                if o["state"]["reply_id"] == row["reply_id"] and o["status"] == OPEN:
                    self._escalate(o, "needs_human", f"the agent's {plain.action(row['action']).lower()} wasn't delivered "
                                                     f"to the trader" + (f" (WhatsApp said: {error})" if error else ""))

    def _cancel(self, chat_id: str | None, why: str, everything: bool = False) -> None:
        """Cancel unsent drafts about offers: what they said may be out of date. Replies about no offer (the
        requirement list, an opt-out confirmation) and a lot's quote waiting for a buyer (DEC-116: about the lot, not
        the trader's latest message; _lot_quotes replaces it when its price changes) still go, unless a person took
        over: then nothing does."""
        for row in self.store.outgoing(UNSENT, chat_id):
            if (not row["offer_ids"] or row["action"] == "lot_quote") and not everything:
                continue
            self.store.update_outgoing(row["reply_id"], status="cancelled", detail=why)
            self._release(row)

    def _close_rows_without_a_lot(self) -> None:
        """DEC-107: a row of a stock list that belongs to no lot was made an offer by a build before lots (DEC-091):
        closed, with no question and no sheet row of its own (the list's own row covers it), its drafts cancelled."""
        old = [o for o in self.store.offers(None, ACTIVE) if _listed(o) and o["record"].get("item_index") is not None
               and not o["record"].get("lot_id")]
        ids = {o["offer_id"] for o in old}
        for row in self.store.outgoing(UNSENT):
            if ids & set(row["offer_ids"] or []):
                self.store.update_outgoing(row["reply_id"], status="cancelled",
                                           detail="a list's rows, read before lots: closed (the list's own row covers them)")
        for o in old:
            self._record(o, sheet_hidden=True, reason="a row of a stock list read before lots: the list's own row covers it")
            self._save(o, CLOSED, waiting=None, reply_id=None, pending=None)
            self._count("list rows from before lots closed")

    def _lot_quotes(self, now: datetime) -> None:
        """DEC-116: NJT's price for each open lot, drafted for a buyer in Approve Replies and sent only once one ticks
        approve (autonomy.lot_quote; never on its own). The price is the buyer's offer on the Lots row when there is
        one, else NJT's As Is quote when it covers every unit and the trader's ask isn't already within it. One draft
        per price: a new price replaces a draft not yet sent; a price that went is not drafted again."""
        how = mode(self.s, "lot_quote")
        if how == "off":
            return
        how = "approve" if how == "auto" else how
        days = (getattr(self.s, "lots", None) or {}).get("open_days", 14)
        window = timedelta(hours=self.s.conversation["window_hours"])
        for chat, rec in self.store.records_with("lot"):
            lot = rec["lot"]
            if now - datetime.fromisoformat(rec["sent_at"]) > timedelta(days=days):
                continue
            want, had = self._lot_price(rec["record_id"], lot), lot.get("quote")
            if had and want and (had["amount"], had["terms"]) == want[:2]:
                continue  # drafted already, sent or not
            draft = self.store.outgoing_by_id(had["reply_id"]) if had and not had.get("sent_at") else None
            unsent = draft if draft and draft["status"] in UNSENT else None
            if not want:
                if unsent:  # the buyer cleared their offer, or the trader now asks NJT's quote or less: a buyer decides
                    self.store.update_outgoing(unsent["reply_id"], status="cancelled",
                                               detail="no price to offer now: our_offer cleared, or their ask is within NJT's quote")
                    self.store.save_records([{**rec, "lot": {**lot, "quote": None}}])
                continue
            until, last = self.store.takeover_until(chat), self.store.last_inbound_at(chat)
            if (until and datetime.fromisoformat(until) > now) or not last or now - datetime.fromisoformat(last) > window:
                continue  # a person has the chat, or only a template could reach the trader now
            if guardrails.recipient_problems(guardrails.address(chat), self._context(chat, now)):
                continue
            if unsent:
                self.store.update_outgoing(unsent["reply_id"], status="cancelled", detail="replaced: a new offer for the lot")
            amount, terms, by = want
            text = replies.lot_quote(lot["units"], amount, terms, self.s.guardrails["subject_to_confirmation_text"],
                                     self.lang(chat, now))
            source = "your our_offer on the Lots tab" if by == "buyer" else "NJT's As Is quote"
            row = {"reply_id": f"{chat}-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}", "chat_id": chat, "phone": guardrails.address(chat),
                   "offer_ids": [rec["record_id"]], "action": "lot_quote", "mode": how, "text": text,
                   "status": "waiting" if how == "approve" else "suggested", "created_at": now.isoformat(),
                   "detail": f"NJT's price for the lot ({source}): tick approve to send it", "label_numbers": [],
                   "reply_to": rec["message_id"]}
            self.store.add_outgoing(row)
            words = f"{math.floor(amount / 1000) / 100:g} lakh {replies.LOT_TERMS[terms]}"
            self.store.save_records([{**rec, "lot": {**lot, "quote": {
                "reply_id": row["reply_id"], "amount": amount, "terms": terms, "by": by, "cap": amount, "words": words,
                "drafted_at": now.isoformat()}}}])
            self._count(f"lot_quote ({how})")

    def _lot_price(self, lot_id: str, lot: dict) -> tuple[float, str, str] | None:
        """DEC-116: (rupees, terms, by) to offer for a lot: the buyer's our_offer (in their terms, else the trader's,
        else GST included), else NJT's As Is quote in the trader's terms (cash: the quote / pricing.cash_gst_factor,
        DEC-054) when it covers every unit and the trader's ask isn't at or below it; None otherwise."""
        trader_terms = "cash" if lot.get("gst_terms") == "cash" else "gst"
        if mine := lots.buyer_offer(self.lot_offers.get(lot_id, "")):
            return mine[0], mine[1] or trader_terms, "buyer"
        if (not lot.get("quote_as_is") or lot.get("units_not_priced") or lot.get("units_not_read")
                or lot.get("units_match_file") is False):
            return None
        factor = self.s.pricing.cash_gst_factor
        theirs = lot.get("their_lot_price") or lots.lot_amount(lot.get("list_price") or "")
        if theirs and theirs * (factor if trader_terms == "cash" else 1) <= lot["quote_as_is"]:
            return None  # they already ask NJT's price or less: a buyer decides
        if trader_terms == "cash":
            return lot.get("cash_as_is") or lot["quote_as_is"] / factor, "cash", "njt"
        return lot["quote_as_is"], "gst", "njt"

    def _release(self, row: dict) -> list[dict]:
        """The offers a reply held, freed: nothing of it reached the trader."""
        held = [o for o in self.store.offers(row["chat_id"], ACTIVE) if o["state"]["reply_id"] == row["reply_id"]
                and o["state"]["waiting"] == "draft"]
        for o in held:
            self._save(o, waiting=None, reply_id=None, pending=None)
        return held

    # --- each run --------------------------------------------------------------------------------------

    def step(self, now: datetime) -> None:
        """For each chat past its quiet window: answer what the trader asked, settle what its offers waited on, then
        send the next message."""
        self._replies_in_flight(now)
        self._close_rows_without_a_lot()
        self._lot_quotes(now)
        open_asks = {a["chat_id"] for a in self.store.asks(None, ("open",))}
        holds = self.store.holds_due()
        for chat in sorted(set(self.store.chats_with_offers(ACTIVE)) | open_asks | set(holds)):
            with capture.context(chat_id=chat):  # its drafts' AI calls and records tied to the chat (the data capture)
                self._step_chat(chat, now, holds, open_asks)
        self._close_loops(now)  # one closing message per chat for what went to a person (DEC-118)

    def _step_chat(self, chat: str, now: datetime, holds: dict, open_asks: set) -> None:
        """One chat's turn in a pass: holding replies, the trader's questions, answers to our counters, then the
        next message."""
        until = self.store.takeover_until(chat)
        if until and datetime.fromisoformat(until) > now:
            return
        if until and (chat, until) not in _RELEASED and now - datetime.fromisoformat(until) < timedelta(days=1):
            _RELEASED.add((chat, until))  # the data capture: a buyer's pause ended, once per process
            capture.record("release", ids={"chat_id": chat}, payload={"until": until})
        if not self._quiet(chat, now):
            return
        if chat in holds:  # an offer or photo went to a person ("noted"), a list came ("got the list")
            for kind, held in sorted(holds[chat].items(), key=lambda kv: HOLD_ORDER.get(kv[0], len(HOLD_ORDER))):
                self._hold(chat, now, held, kind)  # one "will check and get back" for the burst (DEC-115)
            self.store.clear_holds(chat)
        if chat in open_asks and self._asks(chat, now):
            return  # the agent asked for their best price: that answer comes first
        self._answers_to_counters(chat, now)
        holding = set()
        for o in self.store.offers(chat, ACTIVE):
            if self._settle(o, now) and o["state"]["waiting"] in ("ask", "check", "draft"):
                holding.add(o["state"]["waiting"])  # one question at a time; a counter doesn't hold new offers back
        free = [o for o in self.store.offers(chat, ACTIVE) if not o["state"]["waiting"]]
        if not holding:
            self._next(chat, free, now)
        elif "draft" not in holding:  # DEC-240: a question out for one item holds no other item's counter
            self._next(chat, free, now, counters_only=True)
        elif self._with_a_buyer(chat):  # only a buyer's approval holds the chat: the recap still goes (DEC-081)
            self._thank(chat, [o for o in free if not self._unchecked(o)], now)
        self._nudge(chat, now)

    def _nudge(self, chat: str, now: datetime) -> None:
        """DEC-218 (NJT, 21 Nov: "don't let the conversation get killed"): the agent's last message asked the trader
        something (details, a counter, their best price, which offer) and they haven't written for
        conversation.nudge_after_minutes: one line, quoting it. Once per silence: no second until they write again.
        Never in a chat a buyer is in (25-27 Nov: the agent asked about offers buyers were negotiating, DEC-184,
        DEC-185): a buyer's message since ours or within guardrails.buyer_active_hours, an offer of theirs, a draft
        waiting for one (a pause or buyer_has_it never reaches here). Never for a lot, a Winning recap or a group;
        not at night (it comes in the morning, if all this still holds) or outside WhatsApp's 24 hours."""
        if not (due := self._nudge_due(chat, now)):
            return
        waits, latest = due
        ours = self.store.outgoing_by_id(latest["state"]["reply_id"]) if latest["state"].get("reply_id") else None
        text = replies.pick(replies.NUDGE, self.lang(chat, now), self._seed(chat))
        if self._out(chat, [], "nudge", None, text, now, reply_to=(ours or {}).get("provider_message_id")):
            for o in waits:
                self._save(o, nudged=o["state"]["since"], nudged_at=now.isoformat())
            self._count("stalled chat nudged")

    def _nudge_due(self, chat: str, now: datetime, ignore_night: bool = False) -> tuple[list[dict], dict] | None:
        """The chat's nudge may go now (DEC-218): (the offers waiting on our message, the latest); None when not.
        ignore_night: may go but for the night (it goes as the night ends, DEC-222)."""
        after = self.s.conversation.get("nudge_after_minutes")
        if not after or mode(self.s, "nudge") == "off" or chat.startswith(guardrails.GROUP):
            return None
        waits = [o for o in self.store.offers(chat, (OPEN,)) if o["state"]["waiting"] in NUDGED_WAITS and not self._lot(o)]
        if not waits or self.store.offers(chat, (HUMAN,)) or any(
                o["state"]["waiting"] == "draft" or self._lot(o) for o in self.store.offers(chat, ACTIVE)):
            return None
        latest = max(waits, key=lambda o: datetime.fromisoformat(o["state"]["since"]))
        since = datetime.fromisoformat(latest["state"]["since"])
        last = self.store.last_inbound_at(chat)
        heard = datetime.fromisoformat(last) if last else None
        if now - since < timedelta(minutes=after) or (heard and heard >= since):
            return None  # not stalled yet, or they wrote after it (re-asking covers that, DEC-078)
        if any(r["action"] == "nudge" and (not heard or datetime.fromisoformat(r["created_at"]) > heard)
               for r in self.store.outgoing(EVERY_SEND, chat)):
            return None  # nudged in this silence already
        hours = self.s.guardrails.get("buyer_active_hours") or 0
        if any(x.direction == "echo" and x.sent_at >= min(since, now - timedelta(hours=hours))
               for x in self.store.chat_messages(chat, now + timedelta(seconds=1), 60)):
            return None  # a buyer is in this chat
        window = timedelta(hours=self.s.conversation["window_hours"]) - timedelta(minutes=10)
        if not heard or now > heard + window:
            return None  # outside WhatsApp's 24 hours a free text can't go
        if self._night({"chat_id": chat, "mode": "auto", "action": "nudge"}, now):
            if not ignore_night or _morning(now, self.s.conversation["night_hours"][1]) > heard + window:
                return None  # the morning's first pass looks again (while the 24 hours last)
        return waits, latest

    def _timed_out(self, o: dict, st: dict, now: datetime, hours: float) -> bool:
        """No reply to our question for decide.ask_timeout_hours. DEC-222 (an evening question timed out at night and
        went to a person before its morning nudge): an offer not nudged yet, whose nudge can still go (now, or as the
        night ends), waits for it; one nudged goes to a person only conversation.nudge_handover_hours after its
        nudge at the earliest."""
        if hours <= self.s.decide["ask_timeout_hours"]:
            return False
        if st.get("nudged") and st.get("nudged") == st.get("since") and st.get("nudged_at"):
            grace = timedelta(hours=self.s.conversation.get("nudge_handover_hours", 4))
            return now - datetime.fromisoformat(st["nudged_at"]) > grace
        return not self._nudge_due(o["chat_id"], now, ignore_night=True)

    def _with_a_buyer(self, chat: str) -> bool:
        """Every message the chat waits on is a draft for a buyer (approve or suggest): no question to the trader."""
        waits = [o for o in self.store.offers(chat, ACTIVE) if o["state"]["waiting"] in ("ask", "check", "draft")]
        rows = [self.store.outgoing_by_id(o["state"]["reply_id"]) if o["state"]["waiting"] == "draft" else None for o in waits]
        return bool(waits) and all(row and row["mode"] in ("approve", "suggest") for row in rows)

    def _unchecked(self, o: dict) -> bool:
        """A Grade A offer with a check not asked yet (DEC-027): its recap follows its checks."""
        asked = {f for key in o["state"]["asked"] for f in key.split("+")}
        return o["record"].get("condition") == "grade_a" and any(
            not o["record"].get(f) and f not in asked for f in self.checks)

    def _answers_to_counters(self, chat: str, now: datetime) -> None:
        """Acceptances and declines, tied to the counter they answer (spec §6.2)."""
        since = [o["state"]["since"] for o in self.store.offers(chat, ACTIVE) if o["state"]["waiting"] == "counter"]
        for msg in self.store.inbound_since(chat, min(since, key=datetime.fromisoformat)) if since else []:
            records = self.store.records_for(msg.message_id)
            intents = {r.get("intent") for r in records}
            # DEC-071: "itna kam nahi hoga, thoda badhao" asks for a better price: a push on price, not a decline
            pushed = any(a.get("kind") in ("our_price", "best_price") for r in records for a in r.get("asks") or [])
            kind = "acceptance" if "acceptance" in intents else "decline" if "decline" in intents and not pushed else None
            waiting = [o for o in self.store.offers(chat, (OPEN,)) if o["state"]["waiting"] == "counter"
                       and datetime.fromisoformat(o["state"]["since"]) < msg.sent_at]
            if not kind or not waiting:
                continue
            quoted = self.store.outgoing_by_id(msg.reply_to) if msg.reply_to else None
            targets = [o for o in waiting if quoted and o["state"]["reply_id"] == quoted["reply_id"]]
            if not targets and len({o["state"]["reply_id"] for o in waiting}) == 1:
                targets = waiting  # the one counter message waiting (it may cover several items)
            if not targets:
                for o in waiting:
                    self._escalate(o, "needs_human", f"the trader's {kind} could be about more than one of our counters")
                continue
            for o in targets:
                self._accept(o) if kind == "acceptance" else self._lose(o, "trader_declined")
            if kind == "acceptance":  # the recap, at our counter's price (DEC-078)
                threads = {o["thread_id"] for o in targets}
                self._recap(chat, [o for o in self.store.offers(chat, ACTIVE) if o["thread_id"] in threads],
                            "accepted_reply", msg.message_id, now)
                continue
            self._out(chat, [], "declined_reply", None, replies.pick(replies.DECLINED, self.lang(chat, now), self._seed(chat)),
                      now, reply_to=msg.message_id)

    def _settle(self, o: dict, now: datetime) -> bool:
        """Resolve what an offer waited on. True while it still waits."""
        st, d = o["state"], self.s.decide
        if not st["waiting"]:
            return False
        if st["waiting"] == "draft":
            return True
        since = datetime.fromisoformat(st["since"])
        newer = datetime.fromisoformat(o["record"]["sent_at"]) > since  # a version that arrived after our message
        answered = newer or bool(self.store.inbound_since(o["chat_id"], st["since"]))
        hours = (now - since).total_seconds() / 3600
        if st["waiting"] == "ask" and st["field"] == "which":
            return self._which(o, hours, now)
        if st["waiting"] == "ask":
            return self._answered(o, st, hours, now)
        if st["waiting"] == "best":  # DEC-156: any reply ends the wait ("your price is high"); a new price is its own
            if answered:
                self._save(o, waiting=None)
                return False
            if hours > d["lost_after_hours"]:
                self._lose(o, "no_reply")
                return False
            return True
        if st["waiting"] == "check":  # any reply settles a Grade A check; the answer is in the Offers Log
            if answered or hours > d["ask_timeout_hours"]:
                self._save(o, waiting=None)
                return False
            return True
        if newer:  # a revised version after our counter: its own outcome decides (_next)
            self._save(o, waiting=None)
            return False
        if hours > d["lost_after_hours"]:
            self._lose(o, "no_reply")
            return False
        return True

    def _answered(self, o: dict, st: dict, hours: float, now: datetime) -> bool:
        """DEC-084: once the trader has replied to our questions, each one is checked: settled by what they wrote, read
        for its meaning (DEC-076), or still open; what is still open is asked again in the next message, with whatever
        else the offer now needs (DEC-078). A question asked decide.max_asks times, or any once the asking is stuck
        (decide.max_ask_rounds messages, decide.max_idle_replies replies in a row that settled nothing, or no reply
        within ask_timeout_hours), stops: a detail the price needs goes to a person (DEC-062), unless it has a safe
        default or is the trader's price (DEC-117, finish the flow: assumed, or our price first); a minor one is noted
        as not answered and the offer goes on. True while it still waits."""
        d = self.s.decide
        keys = [k for k in st["field"].split(",") if k]
        replied = self.store.inbound_since(o["chat_id"], st["since"])
        if not replied and not self._timed_out(o, st, now, hours):
            return True
        left = [k for k in keys if _lacking(o["record"], k)]
        if left and replied and self._understood(o, st, replied, left):  # what did they mean? (DEC-076)
            o = self._latest(o["chat_id"], o["thread_id"]) or o
            if o["status"] == ESCALATED:  # read so, it is a person's now: the trader hears it (DEC-149)
                self._told_escalated(o, now, replied[-1].message_id)
                return False
            left = [k for k in keys if _lacking(o["record"], k)]
        idle = 0 if len(left) < len(keys) else (st.get("idle") or 0) + 1
        times = st.get("ask_times") or {}
        stuck = not replied or idle >= d.get("max_idle_replies", 2) or (st.get("rounds") or 0) >= d.get("max_ask_rounds", 3)
        once = set(d.get("ask_once") or [])  # DEC-190: touch, graphics card, screen: asked once, then the default
        if "price_hidden" in _flags(o["record"]):  # DEC-213: a masked price, an open quote: asked once
            once.add("price")
        ended = [k for k in left if stuck or times.get(k, 0) >= (1 if set(k.split("+")) <= once else d.get("max_asks", 2))
                 or (k == "spec" and replied)
                 or (k == "price" and st.get("price_first"))]  # DEC-117: they asked for our rate instead
        rest = []  # DEC-154: no reply at all to the deal-breakers: the rest isn't asked either; it ends with them, as
        if not replied and self.first:  # before (one message held it all): assumed and priced, or a person
            rest = [k for k in self._needed(o, whole=True) if k not in left and k != "spec"]
            ended += rest
        if "spec" in ended:  # DEC-095: asked once; still not the model's specs: a person checks it
            found = (o["record"].get("spec_check") or {}).get("mismatches") or []
            self._hand_over(o["chat_id"], o, "the specs still don't match the model after a recheck: " + "; ".join(found),
                            now, quote=replied[-1].message_id if replied else None)
            return False
        first = False
        if needed := [k for k in ended if not set(k.split("+")) <= MINOR]:
            if not (went := self._finish(o, needed)):  # the trader hears it was noted (DEC-062)
                why = "no reply" if not replied else f"asked {max(times.get(k, 1) for k in needed)} times, not answered"
                self._hand_over(o["chat_id"], o, f"asked for {plain.fields(','.join(needed))}: {why}", now,
                                outcome="unclear_after_ask", quote=replied[-1].message_id if replied else None)
                return False
            o, first = went  # DEC-117: assumed and priced, or our price first
            if o["status"] == ESCALATED:  # priced so, it is a person's now: the trader hears it (DEC-149)
                self._told_escalated(o, now, replied[-1].message_id if replied else None)
                return False
        if minor := [k for k in ended if k not in needed]:  # noted as not answered: the offer goes on
            words = " / ".join(plain.fields(k) for k in minor)
            self._record(o, flags=_with_flag(o["record"].get("flags"), f"details_not_answered: {words}"))
        self._save(o, waiting=None, idle=idle, asked=[k for k in o["state"]["asked"] if k not in left or k in minor
                                                      or k in needed] + [k for k in rest if k in minor or k in needed],
                   **({"price_first": True} if first else {}))
        return False

    def _finish(self, o: dict, ended: list[str]) -> tuple[dict, bool] | None:
        """DEC-117 (finish the flow, DEC-085): questions that ran out, when every detail they still lack has a safe
        default (decide.assume_after_asks) or is the trader's price (negotiation.price_first): the defaults assumed and
        priced (a new version of the offer, through the pipeline), the price left for the agent to name first.
        (the offer to go on with, whether the agent names its price first); None: a person (conversation.finish_flow
        off, or a detail with no default)."""
        if not self.s.conversation.get("finish_flow") or o["state"].get("after"):  # only a person can price it
            return None
        lacking = set().union(*(_lacking(o["record"], k) for k in ended))
        price = "price" in lacking and self._price_first() != "off" and BAREBONE not in _flags(o["record"])  # DEC-244
        fill = sorted(p for p in lacking if p in (self.s.decide.get("assume_after_asks") or {}))
        if lacking - set(fill) - ({"price"} if price else set()):
            return None
        if fill and not (o := self._assumed(o, fill)):
            return None
        return o, price

    def _assumed(self, o: dict, fields: list[str]) -> dict | None:
        """DEC-117: the offer priced on what is assumed for these details: a new version of it, the old one superseded,
        as an answer read for its meaning is (DEC-076). None when it couldn't be priced so."""
        new = self.assume(o["record"], fields) if self.assume else None
        if not new or _missing(new) & set(fields):
            return None
        new = {**new, "record_id": f"{o['record']['record_id']}-assumed", "thread_id": o["thread_id"]}
        self._save(o, SUPERSEDED)
        version = {"offer_id": new["record_id"], "chat_id": o["chat_id"], "thread_id": o["thread_id"], "status": "",
                   "record": new, "state": {**o["state"], "waiting": None}}
        status = status_for(new)
        self._save(version, status, **({} if status in ACTIVE else {"waiting": None}))
        self._count("details assumed after the asks")
        return version

    def _price_first(self) -> str:
        """DEC-117: when the agent names its price to a trader who gives none: after_asks (their rate asked
        decide.max_asks times), when_asked (also as soon as they ask for ours), off (never: a person)."""
        if not self.s.conversation.get("finish_flow"):
            return "off"
        return str(self.s.negotiation.get("price_first") or "off")

    def _names_price(self, o: dict) -> bool:
        """DEC-117: an open offer the agent prices first: only the trader's price missing, a target, not a lot."""
        r = o["record"]
        return bool(o["state"].get("price_first") and o["status"] == OPEN and r.get("outcome") == "incomplete"
                    and _missing(r) == {"price"} and r.get("target_inr") and not self._lot(o)
                    and BAREBONE not in _flags(r))  # DEC-244: a buyer prices a barebone

    def _escalate(self, o: dict, outcome: str, reason: str) -> None:
        self._record(o, outcome=outcome, tab=ESCALATIONS, reason=reason)
        self._save(o, ESCALATED, waiting=None)
        self._count(outcome)

    def _accept(self, o: dict) -> None:
        price, r = o["state"]["last_counter"], o["record"]
        divisor = self.s.pricing.gst_compare_divisors.get(r.get("gst_terms") or "unknown", 1.0)
        ratio = price / divisor / r["target_inr"] if price and r.get("target_inr") else r.get("ratio")
        self._record(o, outcome="accepted_counter", tab=WINNING, their_price_inr=price, ratio=ratio,
                     flags=_with_flag(r.get("flags"), "accepted_our_counter"))
        self._save(o, WINNING_PENDING, waiting=None, thanked=True)  # the accepted reply thanks them (DEC-072)
        self._count("accepted our counter")

    def _lose(self, o: dict, reason: str) -> None:
        self._record(o, outcome="lost", tab=LOST, lost_reason=reason, last_counter_inr=o["state"]["last_counter"])
        self._save(o, LOST_STATUS, waiting=None)
        self._count(f"lost: {reason}")

    def _next(self, chat: str, free: list[dict], now: datetime, counters_only: bool = False) -> None:
        """The next message for offers not waiting on anything: an ask, else counters, else a Grade A check.
        counters_only: a question of ours is out for another item (DEC-240): its counters only, nothing asked."""
        open_ = [o for o in free if o["status"] == OPEN]
        if blocked := guardrails.recipient_problems(guardrails.address(chat), self._context(chat, now)):
            for o in open_:  # nothing the agent writes can reach this trader: a person takes every open offer
                r = o["record"]
                what = f"missing {plain.fields(r.get('missing'))}" if r.get("outcome") == "incomplete" else "above our price"
                self._escalate(o, "needs_human", f"{what}: the agent can't message this trader ({blocked[0]})")
            return
        for o in [o for o in free if o["status"] in ACTIVE and o["state"].get("which") and "which" not in o["state"]["asked"]
                  and not counters_only]:
            which = o["state"]["which"]  # which offer the price is for, first (DEC-071, DEC-073)
            options = [x["record"] for t in (which if isinstance(which, list) else [which]) if (x := self._latest(chat, t))]
            labels = [replies.label(x) for x in options]
            if len(set(labels)) < len(labels) <= replies.WHICH_LISTED:  # "the X or the X?": a person (DEC-082)
                self._hand_over(chat, o, f"the price could be for {len(labels)} offers that read the same ({labels[0]})", now)
                continue
            rate = bool((o["record"].get("extracted") or {}).get("price_text"))
            if options and self._out(chat, [o], "ask_missing", ("ask", "which", None),
                                     replies.which_offer(options, self.lang(chat, now), self._seed(chat), rate), now,
                                     label_models=[replies.label(x) for x in options], reply_to=o["record"]["message_id"]):
                return
        # 1. every question the offers need, in one message (DEC-084): deal-breakers first, DEC-027's checks once the
        # grade is known, the quantity; a stock list's items in a message of their own, after: theirs is a suggestion
        active = [o for o in free if o["status"] in ACTIVE and not counters_only]
        needs = {o["offer_id"]: self._needed(o) for o in active}
        for listed in (False, True):
            lacking = [o for o in active if needs[o["offer_id"]] and _listed(o) == listed]
            if not lacking:
                continue
            keys = sorted(dict.fromkeys(k for o in lacking for k in needs[o["offer_id"]]), key=self._rank)
            cap = self.s.decide.get("max_questions")  # DEC-190: at most this many in one message, the first in rank
            if cap and len(keys) > cap:
                keys = keys[:cap]
                lacking = [o for o in lacking if set(needs[o["offer_id"]]) & set(keys)]
                needs = {i: [k for k in ks if k in keys] for i, ks in needs.items()}
            # DEC-243: the items as the trader named them, and named even when one, if the quoted message held others
            questions = [(k, [self._worded(o) for o in lacking if k in needs[o["offer_id"]]]) for k in keys]
            checks = all(k in self.checks for k in keys)
            quoted = self._quote(lacking, "check" if checks else "detail")
            if self._out(chat, lacking, "grade_a_check" if checks else "ask_missing", None,
                         replies.ask_many(questions, self.lang(chat, now), self._seed(chat),
                                          again=self._asked_before(lacking, keys),
                                          more=any(o["state"].get("rounds") for o in lacking),
                                          named=self._names_items(chat, quoted)), now,
                         pending={o["offer_id"]: ("ask", ",".join(needs[o["offer_id"]]), None) for o in lacking},
                         reply_to=quoted):
                asked = {o["offer_id"] for o in lacking}  # DEC-240: the other items' counters go now, not after
                self._next(chat, [o for o in free if o["offer_id"] not in asked], now, counters_only=True)
                return
            break  # this ask couldn't go: nothing goes ahead of it
        asks_off = mode(self.s, "ask_missing") == "off"
        for o in [o for o in open_ if o["record"].get("outcome") == "incomplete" and not self._names_price(o)
                  and not counters_only]:
            missing = _missing(o["record"])
            left = any((k := self._ask_key(f, missing)) and k not in o["state"]["asked"] for f in self.asks)
            if asks_off or not left:  # a question still to ask, for this offer or another, waits for its turn
                why = "the agent's questions are switched off" if asks_off else "the agent has no question left for it"
                done = o["state"].get("after") and not missing  # collected: only why it needs a person (DEC-118)
                self._hand_over(chat, o, "" if done else f"missing {plain.fields(o['record'].get('missing'))}: {why}", now)
        cap = self.s.negotiation["max_agent_messages"]  # 2. counters on the ladder (DEC-083)
        for o in [o for o in open_ if o["record"].get("outcome") == "above_band" and self._lot(o) and not _listed(o)]:
            self._hand_over(chat, o, "above our price, with one price for the whole batch: a lot, so the agent sends no "
                                     "price; a buyer counters", now)  # a list's items stay with its buyer
        above = [o for o in open_ if (o["record"].get("outcome") == "above_band" or self._names_price(o))
                 and o["status"] == OPEN and not self._lot(o)]  # DEC-117: and no price of theirs, ours first
        # DEC-156 (NJT's feedback, 21 Nov): before our first counter, a price above our band hears "your price is
        # high, please share your best price", once per offer: no number, so it goes on its own; their answer, or
        # anything they write next, and the ladder goes on (DEC-083)
        high = [o for o in above if o["record"].get("outcome") == "above_band" and not o["state"]["counters"]
                and not o["state"].get("high_asked") and o["record"].get("their_price_inr")]
        if high and mode(self.s, "price_high") != "off" and self._out(
                chat, high, "price_high", ("best", None, None),
                replies.price_high([self._worded(o) for o in high], self.lang(chat, now), self._seed(chat),
                                   self._names_items(chat, quoted := self._counter_quote(high))), now,
                label_models=[replies.name(self._worded(o)) for o in high], reply_to=quoted):
            for o in self.store.offers(chat, ACTIVE):
                if o["offer_id"] in {h["offer_id"] for h in high}:
                    self._save(o, high_asked=True)
            return
        steps = {o["offer_id"]: self._step(o) for o in above}
        for o in [o for o in above if steps[o["offer_id"]][1] == "person" or o["state"]["counters"] >= cap]:
            del steps[o["offer_id"]]  # still pushing after our best, or after our holds (DEC-063, DEC-086)
            self._hand_over(chat, o, self._negotiation(o), now, outcome="needs_negotiation", hold="question")
        lines = [(o, p) for o in sorted(above, key=self._trader_order)  # in the order they offered them (2E, DEC-240)
                 if o["offer_id"] in steps and (p := self._prices(o, steps[o["offer_id"]][0]))]
        moves = {steps[o["offer_id"]][1] for o, _ in lines}
        move = next(iter(moves)) if len(moves) == 1 else "revised"
        how, why = mode(self.s, "counter_at_target"), None
        if lines and how in ("approve", "auto"):  # DEC-046: on its own only when every gate holds, whatever the mode
            gates = list(dict.fromkeys(w for o, _ in lines for w in guardrails.counter_gates(
                o["record"], o["state"]["counters"], self.traders.get(chat), self.s)))
            how, why = ("approve", f"{APPROVAL} because " + "; ".join(gates)) if gates else ("auto", None)
        quoted = self._counter_quote([o for o, _ in lines]) if lines else None
        if lines and self._out(chat, [o for o, _ in lines], "counter_at_target", None,
                               replies.counter([(self._worded(o), p[0], self._was(o) if steps[o["offer_id"]][1] == "hold"
                                                 else None) for o, p in lines],
                                               self.s.guardrails["subject_to_confirmation_text"], self.lang(chat, now),
                                               self._seed(chat), move, self._names_items(chat, quoted)),
                               now, pending={o["offer_id"]: ("counter", None, (*p, steps[o["offer_id"]][0],
                                                                         self._comparable(o) if o["record"].get("their_price_inr") else None))
                                             for o, p in lines}, how=how, detail=why and self._approval_note(why, lines),
                               reply_to=quoted):
            return
        if not counters_only:
            self._thank(chat, free, now)  # 3. nothing else to say: a Winning offer hears back

    @staticmethod
    def _asked_before(offers: list[dict], keys: list[str]) -> bool:
        """Whether this message asks again something an earlier one asked ("Still need:"), not only new questions (DEC-154)."""
        seen = {p for o in offers for k, n in (o["state"].get("ask_times") or {}).items() if n for p in k.split("+")}
        return any(set(k.split("+")) & seen for k in keys)

    def _thank(self, chat: str, free: list[dict], now: datetime) -> None:
        """DEC-072: an offer that reached Winning on the trader's own price, revised or new, hears what
        one that accepted our counter hears: "Thanks sir, will get back to you shortly". Once, after its Grade A checks,
        quoting the message that won it; never a price: a buyer confirms in the Winning tab."""
        won = [o for o in free if o["status"] == WINNING_PENDING and not o["state"].get("thanked") and not _listed(o)]
        if not won:
            return
        self._recap(chat, won, "winning_reply", won[-1]["record"]["message_id"], now)

    def _recap(self, chat: str, won: list[dict], action: str, reply_to: str, now: datetime) -> None:
        """DEC-078: the offer restated as the agent has it (config, answers, quantity, price), subject to
        confirmation, so a misread detail is caught before NJT acts. Once: a blocked one goes when sending is allowed."""
        records = [self._worded(o) for o in won]  # their GST words (DEC-240); the recap names the item our way
        priced = [o for o in won if not self._lot(o)]  # a lot's line carries no price (DEC-026): not checked as one
        self._out(chat, priced, action, None, replies.recap(records, self.s.guardrails["subject_to_confirmation_text"],
                                                            self.lang(chat, now)),
                  now, reply_to=reply_to, label_models=[replies.label(r) for r in records])
        threads = {o["thread_id"] for o in won}
        for o in self.store.offers(chat, ACTIVE):  # as saved now: the send may have moved them on
            if o["thread_id"] in threads:
                self._save(o, thanked=True)

    # --- what the trader asked (DEC-046) -----------------------------------------------------------------

    def _asks(self, chat: str, now: datetime) -> bool:
        """Answer the chat's open questions, oldest first: the requirement list, a request for their best price, or
        an LLM-drafted reply to a plain question; anything else goes to a person (Trader Questions) with a holding reply.
        A question counts as answered only once its reply went (_replies_in_flight): never silently. True when the
        agent asked for their best price: that holds the chat."""
        window = timedelta(hours=self.s.conversation["window_hours"])
        for a in self.store.asks(chat, ("open",)):
            kind = a["kind"]
            if now - datetime.fromisoformat(a["created_at"]) > window:
                self._needs_reply(a, "too late for the agent to answer: WhatsApp's 24 hours since their message have passed", now, hold=False)
            elif kind in FAQ_ASKS and self._faq(chat, a, now):
                pass  # NJT's own answer, from the FAQ tab
            elif kind in LIST_ASKS:  # njt/pushes.py made the list when the message came in, unless one went today
                lists = [r for r in self.store.outgoing(EVERY_SEND, chat)
                         if r["action"] == "requirement_list"
                         and datetime.fromisoformat(r["created_at"]) >= datetime.fromisoformat(a["created_at"])]
                if lists:
                    self._replying(a, lists[-1]["reply_id"], "the requirement list")
                else:
                    self._needs_reply(a, "no requirement list could go (none to send, it went earlier today, or the "
                                         "agent can't message this trader)", now)
            elif kind in ("our_price", "best_price") and (pushed := self._countered(chat, a.get("about"))):
                # a push on price after our counter (DEC-063): our rate once more, then a person. DEC-127: with
                # negotiation.climb_on_push, two pushes without a number per step: the first after each counter hears
                # "What's your best price?", the second gets the next step
                climb = bool(self.s.negotiation.get("climb_on_push"))
                if any(self._step(o)[1] == "person" or o["state"]["counters"] >= self.s.negotiation["max_agent_messages"]
                       for o in pushed):
                    for o in pushed:
                        self._hand_over(chat, o, self._negotiation(o), now, outcome="needs_negotiation", hold="question",
                                        quote=a["message_id"])
                    self.store.update_ask(a["ask_id"], status="with_offer",
                                          action="part of the negotiation handed to a person (Escalations)")
                elif (kind == "best_price" or climb) and (rid := self._best_price(chat, now, a["message_id"])):
                    self._replying(a, rid, "asked for their best price")
                    return True
                else:  # released: the next step counters again ("our rate stays at …", or DEC-127's step up)
                    for o in pushed:
                        self._save(o, waiting=None, **({"pushed": True} if climb and self._numberless(o) else {}))
                    self.store.update_ask(a["ask_id"], status="answered", action="the agent's counter answers it")
            elif kind == "best_price":
                if rid := self._best_price(chat, now, a["message_id"]):
                    self._replying(a, rid, "asked for their best price")
                    return True
                self._needs_reply(a, "no counter of ours waiting for it, or already asked once", now)
            elif kind == "our_price" and (asking := self._asking_price(chat, a.get("about"))):
                # DEC-117: "rate you tell" while the agent waits for theirs: part of the offer, not a person's
                if self._price_first() == "when_asked":
                    for o in asking:  # their rate is no longer asked: ours goes once nothing else is missing
                        self._save(o, price_first=True)
                    self.store.update_ask(a["ask_id"], status="answered", action="the agent's price answers it")
                else:
                    self.store.update_ask(a["ask_id"], status="with_offer",
                                          action="the agent asks for their rate, and names its own once that goes unanswered")
            elif kind == "our_price":
                cap = self.s.negotiation["max_agent_messages"]
                if any(o["record"].get("outcome") == "above_band" and not self._lot(o) and o["state"]["counters"] < cap
                       and not o["state"]["waiting"] and (not a.get("about") or o["thread_id"] == a["about"])
                       for o in self.store.offers(chat, (OPEN,))):
                    self.store.update_ask(a["ask_id"], status="answered", action="the agent's counter answers it")
                else:
                    self._needs_reply(a, "no offer of theirs the agent will counter", now)
            elif kind == "other" and self.drafter and mode(self.s, "llm_reply") != "off":
                self._llm_reply(chat, a, now)
            else:
                self._needs_reply(a, "only a person can answer this", now)
        return False

    def _asking_price(self, chat: str, about: str | None) -> list[dict]:
        """DEC-117: the chat's open offers whose price the agent is asking for (with finish_flow): the trader's own
        question about our price belongs to them."""
        if self._price_first() == "off":
            return []
        return [o for o in self.store.offers(chat, (OPEN,)) if "price" in _missing(o["record"]) and not self._lot(o)
                and BAREBONE not in _flags(o["record"]) and (not about or o["thread_id"] == about)]

    def _replying(self, a: dict, reply_id: str, what: str) -> None:
        self.store.update_ask(a["ask_id"], status="replying", reply_id=reply_id, action=what)

    def _replies_in_flight(self, now: datetime) -> None:
        """A question's reply went: answered. It was cancelled, expired, failed for good, wasn't delivered or its
        send can't be confirmed: the question goes to a person. A draft still waiting for a buyer stays as it is."""
        for a in self.store.asks(None, ("replying",)):
            row = self.store.outgoing_by_id(a["reply_id"]) if a["reply_id"] else None
            status = row["status"] if row else "missing"
            dead = status in ("cancelled", "expired", "undelivered", "unconfirmed", "missing") or (
                status == "failed" and row["attempts"] >= self.s.conversation["send_retries"])
            if status == "sent":
                self.store.update_ask(a["ask_id"], status="answered", action=f"{a['action']}: sent")
            elif dead:  # the holding reply went with the draft (DEC-177): not a second one
                held = any(r["action"] in BURST_HOLDS and r["reply_to"] == a["message_id"] and r["status"] == "sent"
                           for r in self.store.outgoing(EVERY_SEND, a["chat_id"]))
                self._needs_reply(a, f"{a['action']}: {plain.send_status(status).lower()}", now, hold=not held)

    def _best_price(self, chat: str, now: datetime, reply_to: str | None = None) -> str | None:
        """After our counter, "thoda badhao": ask once for their best price, quoting their request (never a price)."""
        waiting = [o for o in self.store.offers(chat, (OPEN,)) if o["state"]["waiting"] == "counter"]
        if not waiting:
            return None
        since = min(o["state"]["since"] for o in waiting)
        if any(r["action"] == "ask_best_price" and r["created_at"] >= since for r in self.store.outgoing(EVERY_SEND, chat)):
            return None
        records = [o["record"] for o in waiting]  # DEC-127: once per counter; the next push without a number climbs
        return self._out(chat, [], "ask_best_price", None, replies.best_price(records, self.lang(chat, now), self._seed(chat)),
                         now, label_models=[replies.label(r) for r in records], reply_to=reply_to)

    def _numberless(self, o: dict) -> bool:
        """DEC-127: the trader's price is what it was at our last counter (they pushed without a new number)."""
        before = o["state"].get("their_at_counter")
        return before is None or abs(self._comparable(o) - before) < 0.5

    def _faq(self, chat: str, a: dict, now: datetime) -> bool:
        """26 Nov: a question one of NJT's FAQ rows answers: the model picks the row, the agent sends NJT's own answer
        word for word (in Hinglish when the row has one and the trader writes so), a buyer's tick first while
        autonomy.faq_reply is approve. An answer the guardrails stop (it names a price, or reads like a commitment:
        payment, PO…) goes to a person, saying why, so NJT can reword it. False when no row answers it."""
        if not (self.faqs and self.faq_picker) or mode(self.s, "faq_reply") == "off":
            return False
        m = self.store.get_message(a["message_id"])
        if m is None:
            return False
        try:
            pick = self.faq_picker(m, a.get("summary") or "", [f["question"] for f in self.faqs])
        except Exception as e:
            self._count(f"faq: couldn't pick ({type(e).__name__})")
            return False
        if pick is None or not 0 <= pick < len(self.faqs):
            return False
        faq, lang = self.faqs[pick], self.lang(chat, now)
        text = " ".join((faq.get("answer_hinglish") if lang == "hi" and faq.get("answer_hinglish") else faq["answer"]).split())
        if blocked := guardrails.content_problems(guardrails.Outgoing(guardrails.address(chat), text, "faq_reply"),
                                                  self._context(chat, now)):
            self._needs_reply(a, f"NJT's FAQ answer to \"{faq['question'][:80]}\" can't go ({blocked[0]}); reword it on "
                                 f"the FAQ tab", now)
            return True
        rid = self._out(chat, [], "faq_reply", None, text, now, detail=f"FAQ: {faq['question']}"[:200],
                        reply_to=a["message_id"])
        if rid:
            self._replying(a, rid, f"NJT's FAQ answer ({plain.mode(mode(self.s, 'faq_reply')).lower()})")
        else:
            self._needs_reply(a, "NJT's FAQ answer couldn't be made", now)
        self._count("faq answers")
        return True

    def _llm_reply(self, chat: str, a: dict, now: datetime) -> None:
        if blocked := guardrails.recipient_problems(guardrails.address(chat), self._context(chat, now)):
            self._needs_reply(a, f"the agent can't message this trader ({blocked[0]})", now)
            return
        m = self.store.get_message(a["message_id"])
        try:
            draft = self.drafter(m, self.store.chat_messages(chat, m.sent_at, self.s.extraction.previous_messages_context,
                                                             m.message_id)).parsed
        except Exception as e:
            self._needs_reply(a, f"the agent couldn't write a reply (a technical error: {type(e).__name__})", now)
            return
        if not (draft.can_answer and draft.text):
            self._needs_reply(a, "it needs facts the agent doesn't have", now)
        elif rid := self._out(chat, [], "llm_reply", None, draft.text.strip(), now, detail=f"answers: {a['summary']}"[:200],
                              reply_to=a["message_id"]):
            self._replying(a, rid, f"a reply in the agent's own words ({plain.mode(mode(self.s, 'llm_reply')).lower()})")
        else:
            self._needs_reply(a, "the agent's own replies are switched off", now)

    def _needs_reply(self, a: dict, why: str, now: datetime, hold: bool = True) -> None:
        """A question only a person can answer: the Trader Questions tab, and a holding reply (DEC-058)."""
        held = hold and self._hold(a["chat_id"], now, a["message_id"], "question")
        self.store.update_ask(a["ask_id"], status="needs_reply", action=("holding reply sent; " if held else "") + why)
        self._count("questions for a person")

    def _hold(self, chat: str, now: datetime, reply_to: str | None, kind: str) -> bool:
        """A holding reply of this kind quoting the trader's message (DEC-058). One within
        conversation.hold_same_kind_minutes, with nothing sent since, covers this one (five photos in a row: one
        "noted"; DEC-082), whatever its kind among a list, an offer or photo and a question (DEC-115: one "will check
        and get back" for a burst)."""
        action, texts = HOLDS[kind]
        if kind == "not_needed":  # the offers of that message NJT doesn't need, named unless they were all of it
            items = [o for o in self.store.offers(chat, (OPEN, WINNING_PENDING, LOST_STATUS, ESCALATED, HUMAN, CLOSED))
                     if o["record"].get("message_id") == reply_to]
            told = {r["reply_to"] for r in self.store.outgoing(EVERY_SEND, chat)
                    if r["action"] == action and r["status"] in ("sent", "waiting", "sending") and r["reply_to"]}
            # once per item (28 Nov): an item said again (its offer, or the same item read as a new one) isn't told twice
            unwanted = [o["record"] for o in items if o["record"].get("outcome") == "not_in_demand"
                        and not (self._said_in(chat, o) - {reply_to}) & told]
            if not unwanted:
                return False
            text = replies.not_needed(unwanted, len(unwanted) == len(items), self.lang(chat, now), self._seed(chat))
            return bool(self._out(chat, [], action, None, text, now, reply_to=reply_to,
                                  label_models=[replies.label(r) for r in unwanted]))
        if kind == "greeting":  # the trader's hello (DEC-068)
            if self.s.conversation.get("greetings") and not self._greeting_due(chat, now, pushes=False):
                return False  # the agent has greeted this conversation already
            if self.store.offers(chat, ACTIVE) or any(datetime.fromisoformat(r["created_at"]).astimezone(IST).date()
                                                      == now.astimezone(IST).date()
                                                      for r in self.store.outgoing(EVERY_SEND, chat)):
                texts = replies.HELLO  # mid-conversation: just "Hello sir!"
        if kind == "no_stock":  # DEC-232: once per requirement round (pushes.every_days), not after every list
            days = float((getattr(self.s, "pushes", None) or {}).get("every_days", 3))
            if any(r["action"] == action and now - datetime.fromisoformat(r["created_at"]) < timedelta(days=days)
                   for r in self.store.outgoing(EVERY_SEND, chat)):
                return False
        within = timedelta(minutes=self.s.conversation.get("hold_same_kind_minutes", 10))
        sent = self.store.outgoing(EVERY_SEND, chat)
        if kind == "offer" and reply_to and any(r["action"] == HOLDS["no_stock"][0] and r["reply_to"] == reply_to
                                                for r in sent):
            return False  # "let us know, or share the list" answered this message: no "noted" as well (DEC-236)
        covering = BURST_HOLDS if action in BURST_HOLDS else {action}
        if kind == "offer":  # "stock hai"'s models question just went: no "noted" as well (one reply, 28 Nov)
            covering = covering | {"stock_reply"}
        last = next((r for r in reversed(sent) if r["action"] in covering
                     and now - datetime.fromisoformat(r["created_at"]) < within), None)
        if last and kind not in WHO_KINDS and not [r for r in sent if datetime.fromisoformat(r["created_at"])
                                         > datetime.fromisoformat(last["created_at"])]:
            return False  # a burst: nothing went since that one, so it covers this one too (DEC-082); never who we
            # are: asked again, it is answered again (DEC-144)
        text = replies.pick(texts, self.lang(chat, now), self._seed(chat))
        lot = (next((r for r in self.store.records_for(reply_to) if r.get("lot")), None)
               if kind in ("list", "offer") and reply_to else None)  # a lot, a file's or a text's (DEC-094)
        facts = []
        if lot and mode(self.s, "lot_facts") != "off" and not lot["lot"].get("asked_at"):
            # DEC-091: the lot's facts its caption didn't give, asked once, in the same message
            said = " ".join(filter(None, [(self.store.get_message(reply_to) or Message.model_construct(text="")).text,
                                          lot["lot"].get("list_price")]))
            facts = [f for f in lots.FACTS if f not in lots.stated(said)]
            # DEC-191 (NJT's feedback, G3): a list with no prices is asked the rate, and every list photos, once
            if not lot["lot"].get("their_units") and not lot["lot"].get("list_price"):
                facts = ["rate", *facts]
            facts.append("list_photos")
            text = replies.lot_hold(facts, self.lang(chat, now), self._seed(chat), texts)
        elif kind == "offer" and reply_to and mode(self.s, "lot_facts") != "off" and self._large_first() \
                and (big := self._large_lot_facts(chat, reply_to)) is not None:
            text = replies.lot_hold(big, self.lang(chat, now), self._seed(chat), texts)  # a large lot (DEC-143)
        sent = self._out(chat, [], action, None, text, now, reply_to=None if kind == "greeting" else reply_to)
        if sent and lot and facts:
            self.store.save_records([{**lot, "lot": {**lot["lot"], "asked": facts, "asked_at": now.isoformat()}}])
        return bool(sent)

    def _open_lot(self, m: Message) -> dict | None:
        """DEC-091: the chat's latest lot from the last lots.open_days days (its own record), if any."""
        days = (getattr(self.s, "lots", None) or {}).get("open_days", 14)
        for x in reversed(self.store.chat_messages(m.chat_id, m.sent_at, 60)):
            if m.sent_at - x.sent_at > timedelta(days=days):
                break
            if x.message_id != m.message_id and x.direction == "inbound":  # a file's lot, or a text's (DEC-094)
                if own := next((r for r in self.store.records_for(x.message_id) if r.get("lot")), None):
                    return own
        return None

    def _for_lot(self, m: Message, records: list[dict], lot: dict) -> bool:
        """DEC-091: a message about the chat's lot, not an offer: it names no device, and it quotes the lot or our
        reply to it, or says lakhs, "lot" or a lot fact, or (no other offer open) comes while the lot's questions are
        recent. A new list is a lot of its own; a device named is an offer as ever. A price for a whole batch that
        names no device ("full lot 12.5Lkhs incl"), read as a lot written as text (DEC-094), is about the
        chat's lot (DEC-108)."""
        if _list_sent(m, records):  # a new list: a lot of its own; the same file again: that lot (DEC-112, DEC-121)
            return self._same_file(m, lot)
        if any(r.get("item_index") is not None and ((r.get("extracted") or {}).get("model_raw")
                                                    or (r.get("extracted") or {}).get("cpu_tier")) for r in records):
            return False
        if m.reply_to and (m.reply_to == lot["message_id"]
                           or (self.store.outgoing_by_id(m.reply_to) or {}).get("action") == "list_hold"):
            return True
        if lots.about_lot(m.text or ""):
            return True
        asked = lot["lot"].get("asked_at")
        window = timedelta(hours=self.s.decide.get("ask_timeout_hours", 12))
        return bool(asked and m.sent_at - datetime.fromisoformat(asked) < window
                    and not self.store.offers(m.chat_id, LINKABLE))

    def _same_file(self, m: Message, lot: dict) -> bool:
        """DEC-112: this message's file has the same bytes as the file the lot was read from (DEC-225: any of the
        pictures it was read from)."""
        digest = _digest(m.media_ref)
        ids = [p["message_id"] for p in (lot.get("lot") or {}).get("pictures") or []] or [lot["message_id"]]
        return bool(digest) and any((x := self.store.get_message(i)) and _digest(x.media_ref) == digest for i in ids)

    def _lot_note(self, m: Message, records: list[dict], lot: dict) -> list[dict]:
        """DEC-091: the trader's message on the lot's row (latest, their price for the lot, GST terms, full lot or
        part); this message's records tied to the lot, so they make no offer and no sheet row of their own."""
        said = m.text or ""
        if _list_sent(m, records):  # the same list sent again (DEC-112, DEC-121)
            said = "the same list sent again" + (f": {said}" if said else "")
        self.store.save_records([{**lot, "lot": lots.noted(lot["lot"], said, m.sent_at.isoformat())}])
        why = f"about the lot {lot['lot'].get('lot_ref') or lot['record_id']}"
        return [{**r, "lot_id": lot["record_id"], "lot": None, "outcome": "lot_note", "tab": OFFERS_LOG, "reason": why}
                for r in records]  # no lot of its own (DEC-108): the chat's lot stays the latest

    def _burst(self, m: Message, records: list[dict]) -> dict | None:
        """DEC-225: the lot a picture of a list continues. Pictures of a list sent together are one list, one lot:
        the same sender, each within documents.join_picture_gap_seconds of the one before, no caption after the
        first, nothing else from the trader in between, the lot not yet quoted to them. The same picture again is
        that lot, as before (DEC-112). None: a lot of its own."""
        d = self.s.documents
        gap = float(d.get("join_picture_gap_seconds") or 0)
        if not (d.get("join_picture_bursts") and gap) or m.attachment_kind != "photo" or (m.text or "").strip() \
                or not any(r.get("lot") for r in records):
            return None
        lot = self.store.latest_lot(m.chat_id, m.sent_at, m.message_id)
        if not lot or lot.get("attachment_kind") != "photo" or lot["lot"].get("quote") or self._same_file(m, lot):
            return None
        parts = lot["lot"].get("pictures") or [{"message_id": lot["message_id"], "sent_at": lot["sent_at"]}]
        last = max(_aware(p["sent_at"]) for p in parts)
        if not timedelta(0) <= _aware(m.sent_at) - last <= timedelta(seconds=gap):
            return None
        first = self.store.get_message(lot["message_id"])
        if not first or (first.sender_phone or first.sender) != (m.sender_phone or m.sender):
            return None
        ids = {p["message_id"] for p in parts} | {m.message_id}
        for x in self.store.chat_messages_between(m.chat_id, last, _aware(m.sent_at)):
            if x.message_id not in ids and x.direction == "inbound" \
                    and (x.attachment_kind != "photo" or (x.text or "").strip()):
                return None  # the trader wrote, or sent a file or a captioned picture, in between: a list of its own
        return lot

    def _join(self, m: Message, records: list[dict], lot: dict) -> list[dict]:
        """DEC-225: this picture's lines join the lot of the pictures sent with it: one Offers Log row, one Lots row
        and one quotation for the whole list (its Ref Sheet says which picture each line came from), the totals over
        every picture. This picture's records are the lot's, with no row of their own; its lot is no lot."""
        own = next(r for r in records if r.get("lot"))
        info = dict(lot["lot"])
        parts = info.get("pictures") or [{"message_id": lot["message_id"], "sent_at": lot["sent_at"],
                                           "units": info.get("units"), "lines": info.get("lines")}]
        n = len(parts) + 1
        rows = self.store.lot_rows(lot["record_id"])
        if n == 2:  # the first picture's lines named as such, now that there are more
            rows = [_picture(r, 1) for r in rows]
        mine = {r["record_id"]: _picture({**r, "lot_id": lot["record_id"]}, n)
                for r in records if r.get("item_index") is not None}
        info["pictures"] = [*parts, {"message_id": m.message_id, "sent_at": m.sent_at.isoformat(),
                                     "units": own["lot"].get("units"), "lines": own["lot"].get("lines")}]
        every = [*rows, *mine.values()]
        first = self.store.get_message(lot["message_id"]) or m
        new = self.requote(first, info, every) if self.requote else None
        if new is None:  # no quotation writer here (an offline check): the totals over every picture
            new = {**info, **lots.summary(lots.quote_lines(every), self.s.pricing.cash_gst_factor)}
        self.store.save_records([{**lot, "lot": new}, *(rows if n == 2 else [])])
        when = _aware(lot["sent_at"]).astimezone(IST)
        why = (f"picture {n} of the list sent at {when:%d %b %H:%M:%S}, sent with it: its "
               f"{own['lot'].get('units') or 0} units are in that lot's quotation")
        return [{**r, "lot": None, "lot_id": lot["record_id"], "outcome": "lot_joined", "tab": OFFERS_LOG, "reason": why}
                if r is own else mine.get(r["record_id"]) or {**r, "lot_id": lot["record_id"]} for r in records]

    def lang(self, chat: str, now: datetime) -> str:
        """The language the agent writes in for this chat (DEC-056): the Traders tab's language column, else
        conversation.reply_language, else (auto) the trader's own newest messages."""
        fixed = LANGUAGES.get(str((self.traders.get(chat) or {}).get("language") or "").strip().lower()) or LANGUAGES.get(
            str(self.s.conversation.get("reply_language") or "auto").lower())
        if fixed:
            return fixed
        if (self.s.memory if isinstance(getattr(self.s, "memory", None), dict) else {}).get("enabled"):
            key = memory.trader_key(chat, self.group_rows, self.store)  # what the trader said about language
            said = {f["subject"]: f["value"] for f in self.store.memory_facts(key, now.isoformat()) if f["kind"] == "profile"}
            if spoken := LANGUAGES.get({"hindi": "hinglish"}.get(said.get("language"), said.get("language") or "")):
                return spoken
        return replies.language([m.text or "" for m in self.store.chat_messages(chat, now, 10) if m.direction == "inbound"])

    def remind_promises(self, now: datetime) -> None:
        """Memory (design 24 Nov 2026): a trader's promise gets up to memory.reminders_max reminders, 2 days apart
        (memory.reminders_due): plain text inside their 24 hours, sent at once or not at all; outside, the
        memory.reminder_template once Meta has approved it. In a group, or when it can't go, a Trader Questions row
        for a person. Not in quiet hours, on a Sunday or a holiday, while a person has the chat, while the trader has
        just written, with AGENT_SENDING_ENABLED off, or to a trader who opted out. Each reminder is counted before
        anything goes."""
        c = self.s.memory if isinstance(getattr(self.s, "memory", None), dict) else {}
        if not (c.get("enabled") and c.get("reminders")):
            return
        due = memory.reminders_due(self.store, now, self.s.conversation["window_hours"],
                                   (self.s.alerts or {}).get("quiet_hours"), c, holidays.all_holidays(self.s))
        for d in [d for d in due if d["late"]]:  # days past its time (sending was off): skipped, never sent stale
            self._reminded([d["fact"]], now, "skipped, late", c)
            self._count("promise reminder: skipped, late")
        opted_out = self.store.opted_out()
        for batch in memory.reminder_batches([d for d in due if not d["late"]]):  # one message names everything due in the chat
            chat, facts = batch["chat_id"], batch["facts"]
            until = self.store.takeover_until(chat)
            if until and datetime.fromisoformat(until) > now:
                continue  # a person has the chat: tried again after
            context = self._context(chat, now)
            if not context.kill_env:
                return  # AGENT_SENDING_ENABLED is off: nothing goes, and nothing is used up
            if self._newer(chat):
                continue  # the trader just wrote: once memory has read it (reminders_due waits for that)
            if (guardrails.chat_key(chat) in opted_out
                    and not guardrails._yes((context.trader or {}).get("opted_in"))):  # STOP, "wrong number" (DEC-136, DEC-150)
                self._reminded(facts, now, "skipped, opted out", c)
                self._count("promise reminder: skipped, opted out")
                continue
            whats, lang = [f["subject"] for f in facts], self.lang(chat, now)
            self._reminded(facts, now, "reserved", c)  # counted before anything goes: a crash after a send never repeats it
            if chat.startswith(guardrails.GROUP):  # never in a group: a person follows up there
                how = self._promise_for_person(batch, whats, now, "In a group")
            elif batch["inside"]:
                how = (self._remind_now(chat, facts, whats, lang, now)
                       or self._promise_for_person(batch, whats, now, "The reminder couldn't go"))
            elif c.get("reminder_template"):  # the DM number's templates, in their language
                how = self._remind_by_template(chat, replies.promised(whats, lang),
                                               c["reminder_template"] + ("_hi" if lang == "hi" else ""), now)
                if how != "template sent":
                    how = self._promise_for_person(batch, whats, now, f"The reminder couldn't go ({how})")
            else:
                how = self._promise_for_person(batch, whats, now, "Outside WhatsApp's 24 hours")
            for f in facts:
                self.store.mark_reminded(f["fact_id"], now.isoformat(), how, count=False)  # what came of it
            self._count(f"promise reminder: {how}")

    def _reminded(self, facts: list[dict], now: datetime, how: str, c: dict) -> None:
        """A reminder used for each of these promises, each kept until as long after its last reminder."""
        for f in facts:
            self.store.mark_reminded(f["fact_id"], now.isoformat(), how,
                                     expires_at=memory.expiry_after_reminder(f, now, c))

    def _remind_now(self, chat: str, facts: list[dict], whats: list[str], lang: str, now: datetime) -> str | None:
        """Inside the trader's 24 hours: plain text, sent now or not at all (left waiting, a later pass would send it
        without the reminder's own holds). What came of it; None when it couldn't go."""
        made = self._out(chat, [], "promise_reminder", None, replies.promise_reminder(whats, lang), now,
                         label_models=whats, reply_to=facts[0]["source_message_id"])
        row = self.store.outgoing_by_id(made) if made else None
        if row is None:
            return None
        if row["status"] in ("sent", "unconfirmed"):
            return row["status"]
        if row["mode"] != "auto" and row["status"] in ("waiting", "suggested"):
            return f"for a buyer ({row['mode']})"  # autonomy.promise_reminder set to approve or suggest
        self.store.update_outgoing(made, status="cancelled", detail=f"a promise reminder goes at once or not at all "
                                                                    f"({row['status']})")
        return None

    def _promise_for_person(self, batch: dict, whats: list[str], now: datetime, why: str) -> str:
        """A Trader Questions row: the promise's time has passed and the agent can't remind them itself."""
        first = batch["facts"][0]
        self.store.add_ask(first["source_message_id"], batch["chat_id"], "promise_due" if batch["number"] == 1 else "promise_due_2",
                           f"Said they would send or do: {replies.promised(whats)}; the time has passed, no word yet. "
                           f"{why}: a person follows up", now.isoformat(), status="needs_reply", action=why,
                           ask_id=f"{first['source_message_id']}:promise:{first['fact_id'][:10]}:{batch['number']}")
        return "for a person"

    def _remind_by_template(self, chat: str, what: str, template: str, now: datetime) -> str:
        """A promise's reminder outside the trader's 24 hours: the approved template, through the guardrails (only to
        a trader opted in, Hard rule 1), recorded like every send."""
        to = guardrails.address(chat)
        greet = self.s.pushes.get("greet_as") or "Sir"
        context = self._context(chat, now)
        context.label_numbers = guardrails.label_numbers([what])
        preview = (f"Namaste {greet} ji, aapne {what} ke baare mein bola tha." if template.endswith("_hi")
                   else f"Hi {greet} ji, following up on the {what} you mentioned.")
        if problems := guardrails.problems(guardrails.Outgoing(to, preview, "promise_reminder", template=True), context):
            self._count(f"promise reminder blocked: {problems[0]}")
            return f"blocked: {problems[0]}"
        row = {"reply_id": f"{chat}-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}", "chat_id": chat, "phone": to,
               "offer_ids": [], "action": "promise_reminder", "mode": "auto", "text": preview, "status": "sending",
               "detail": f"template {template}", "created_at": now.isoformat(),
               "label_numbers": sorted(context.label_numbers), "reply_to": None}
        self.store.add_outgoing(row)
        try:
            provider_id = self.ch.send_template(to, template, self.s.pushes.get("language", "en"), [greet, what],
                                                client_id=row["reply_id"])
        except Exception as e:
            self.store.update_outgoing(row["reply_id"], status="failed", detail=f"{type(e).__name__}: {e}"[:300])
            return "template failed"
        self.store.update_outgoing(row["reply_id"], status="sent", provider_message_id=provider_id, sent_at=now.isoformat())
        self.store.add_message(Message(message_id=provider_id, source="live", chat_id=chat, chat_name=to,
                                       sender="NJT agent", sender_role="agent", direction="outbound", sent_at=now,
                                       text=preview, msg_type="text"))
        return "template sent"

    def _timing(self, row: dict, now: datetime) -> None:
        """DEC-222 (4): how long the trader waited for this message and why, in the capture: from their last message
        before it was made (a burst's last: the agent waits for them to finish on purpose) to its send. waited_for:
        agent-started (not an answer: a nudge, a reminder, a list, or made over an hour after they wrote with no buyer
        between), a buyer's tick (approve or suggest), a buyer's pause (a buyer wrote between their message and it),
        then why a send was held (night, the trader wrote again, blocked, refused), a retry; none: only the quiet
        window, the reading and the passes. Never raises."""
        try:
            made = _aware(row["created_at"])
            last = self.store.last_inbound_before(row["chat_id"], made)
            trader = _aware(last) if last else None
            held = sorted(_HELD.pop(row["reply_id"], ()))
            buyer = trader is not None and any(
                m.direction == "echo" and trader <= _aware(m.sent_at) <= made
                for m in self.store.chat_messages(row["chat_id"], made + timedelta(seconds=1), 40))
            started = row["action"] in AGENT_STARTED or trader is None or (made - trader > timedelta(hours=1) and not buyer)
            attempts = int(row.get("attempts") or 0)
            why = ("agent-started" if started else "a buyer's tick" if row.get("mode") in ("approve", "suggest") else
                   "a buyer's pause" if buyer else held[0] if held else "a retry" if attempts > 1 else None)
            secs = lambda a, b: round((b - a).total_seconds(), 1) if a and b else None  # noqa: E731
            capture.record("reply_timing", ids={"chat_id": row["chat_id"], "reply_id": row["reply_id"]},
                           payload={"action": row["action"], "mode": row.get("mode"), "trader_at": last,
                                    "made_at": row["created_at"], "waited_for": why, "held": held},
                           metrics={"reply_seconds": secs(trader, now), "made_seconds": secs(trader, made),
                                    "sent_after_made_seconds": secs(made, now), "attempts": attempts})
        except Exception as e:  # the log never stops a send
            capture.record("error", payload={"where": "reply timing", "error": type(e).__name__})

    def _seed(self, chat: str) -> int:
        """Which phrasing comes next: the chat's messages so far, so two in a row differ."""
        return len(self.store.outgoing(EVERY_SEND, chat))

    def _needed(self, o: dict, whole: bool = False) -> list[str]:
        """DEC-084: the questions this offer still needs, in the configured order: its missing details (an open offer),
        DEC-027's checks once it is Grade A, and the quantity (DEC-056); none already asked and still awaited, or given
        up. The deal-breakers first (DEC-154), unless `whole`: every one."""
        r, asked = o["record"], o["state"]["asked"]
        done = {p for k in asked for p in k.split("+")}
        missing = _missing(r) if o["status"] == OPEN else set()
        if o["state"].get("price_first"):  # DEC-117: the agent names its price; theirs is no longer asked
            missing.discard("price")
        keys: list[str] = []
        for field in self.order:
            if field in self.checks:
                key = field if (r.get("condition") == "grade_a" and not r.get(field) and field not in done
                                and _check_fits(field, r)) else None
            else:
                key = self._ask_key(field, missing)
                key = key if key not in asked else None
            if key and key not in keys:
                keys.append(key)
        if self.s.decide.get("ask_quantity") and not r.get("qty") and "qty" not in asked:
            keys.append("qty")
        if ((getattr(self.s, "specs", None) or {}).get("recheck", True) and "spec" not in asked
                and (r.get("spec_check") or {}).get("status") == "mismatch"):
            keys.insert(0, "spec")  # DEC-095: the trader rechecks first, before any counter or recap; once
        if BAREBONE in _flags(r):  # DEC-244: the deal terms only (no checks, no spec recheck): a buyer prices it
            keys = [k for k in keys if set(k.split("+")) & self.deal]
        return keys if whole else self._first_round(o, keys)

    def _first_round(self, o: dict, keys: list[str]) -> list[str]:
        """DEC-154: the deal-breakers first (decide.ask_first: the rate, grade and working, GST, quantity; what the item
        is too when the offer names no model or brand). While one the price needs has never been asked, the message
        asks only those; once they went, the next message asks what is left of them and everything else. With no
        deal-breaker the price needs left to ask, everything goes together, as before."""
        if not self.first:
            return keys
        r = o["record"]
        ex = r.get("extracted") or {}
        first = self.first | (self.unnamed if not (ex.get("model_raw") or ex.get("brand") or r.get("brand")) else set())
        head = [k for k in keys if set(k.split("+")) & first]
        seen = {p for k, n in (o["state"].get("ask_times") or {}).items() if n for p in k.split("+")}
        if any(not set(k.split("+")) & seen and not set(k.split("+")) <= MINOR for k in head):
            return head
        return head + [k for k in keys if k not in head]

    def _rank(self, key: str) -> tuple[int, int]:
        """A question's place in the message: the deal-breakers first (DEC-154), then the configured order."""
        first = key.split("+")[0]
        return (0 if set(key.split("+")) & (self.first | self.unnamed) else 1,
                self.order.index(first) if first in self.order else len(self.order))

    def _ask_key(self, field: str, missing: set[str]) -> str | None:
        """The question that covers this field: its pair when every part is missing, else the field alone."""
        if field not in missing:
            return None
        pair = self.pairs.get(field)
        return pair if pair and set(pair.split("+")) <= missing else field

    def _stop_list(self, m: Message, number: str | None) -> None:
        """DEC-155: another number given to message (a referral, DEC-153): the requirement messages to this number
        stop, whether they meant instead of it or as well (a person ticks opted_in again for both). Unticked on the
        Traders tab with a dated note, as a trader's own changes are (DEC-098); at once for this run, and the daily
        list skips them until the tab shows it (pushes.recipients). Replies to their own messages go on."""
        note = f"gave another number ({number}) on {m.sent_at.astimezone(IST):%d %b}: requirement messages stopped"
        self.store.add_trader_update(f"{m.message_id}:stop", m.chat_id, m.sent_at.isoformat(), {"opted_in": False},
                                     note, "DEC-155")
        if (trader := self.traders.get(m.chat_id)) is not None:
            self.traders[m.chat_id] = {**trader, "opted_in": "FALSE"}
        self._count("requirement messages stopped: another number given")

    def _lot(self, o: dict) -> bool:
        """DEC-061: a lot, which never gets a price from the agent, is decided by the offer, not the trader: a stock
        list (a file, or a list pasted as text) or one price for the whole batch. A lot seller's other offers are
        countered, each approved by a buyer (guardrails.counter_gates)."""
        return _listed(o) or (o["record"].get("extracted") or {}).get("price_kind") == "lot"

    def _hand_over(self, chat: str, o: dict, reason: str, now: datetime, outcome: str = "needs_human",
                   hold: str = "offer", quote: str | None = None) -> None:
        """An offer the agent can't take further goes to a person (Escalations), and the trader hears it was noted
        (DEC-056, DEC-058, DEC-062): never left waiting silently. The holding reply quotes `quote`, else the message
        the offer's latest version came in. With finish_flow (DEC-118): an offer collected first goes with why it
        needed a person in the first place; one the agent asked about or countered goes with a note of what was
        stated, assumed and not answered, and the trader hears one closing message for the chat's offers handed over
        in this pass (the offer as the agent has it, what is still to check, no price) instead of "noted"."""
        if after := o["state"].get("after"):
            outcome, reason = after.get("outcome") or outcome, "; ".join(filter(None, [after.get("reason"), reason]))
        if (self.s.conversation.get("finish_flow") and (o["state"]["asked"] or o["state"]["counters"])
                and mode(self.s, "handover_reply") != "off"):
            self._escalate(o, outcome, self._handover_note(o, reason))
            self._closing.setdefault(chat, []).append((o, quote))
            return
        self._escalate(o, outcome, reason)
        self._hold(chat, now, quote or o["record"]["message_id"], hold)

    def _told_escalated(self, o: dict, now: datetime, quote: str | None) -> None:
        """DEC-149: an offer the agent's own repricing sent to a person (details assumed after the asks, DEC-117; a
        reply read for its meaning, DEC-076) went silently: "1000 pcs" in an answer made a large lot and the trader
        heard nothing. Now as any hand-over: a large lot's facts message (DEC-143), else the closing message (DEC-118)."""
        r = o["record"]
        if r.get("outcome") == "large_lot" and self._large_first():
            self.store.set_hold(o["chat_id"], "offer", r["message_id"])  # "Noted sir" and the lot's facts, next pass
            return
        why = plain.outcome(r.get("outcome")) + (f": {plain.clean(r['reason'])}" if r.get("reason") else "")
        self._hand_over(o["chat_id"], o, why, now, outcome=r.get("outcome") or "needs_human", quote=quote)

    def _handover_note(self, o: dict, reason: str) -> str:
        """DEC-118: what a buyer needs to take an offer over, once: why it ended, what the trader stated, what the agent
        assumed and what wasn't answered; our target and the most we can pay when no counter already said them."""
        r, st = o["record"], o["state"]
        parts = [reason.rstrip("."), f"Stated: {replies.recap_line(r)}"]
        if words := replies.assumed(r):
            parts.append(f"Assumed: {words}")
        if left := [k for k in st["asked"] if _lacking(r, k)]:
            parts.append(f"Not answered: {plain.fields(','.join(left))}")
        if not st["counters"] and (p := self._prices(o)):
            divisor = self.s.pricing.gst_compare_divisors.get(r.get("gst_terms") or "unknown", 1.0)
            parts.append(f"Our target: {replies.shorthand(round(r['target_inr'] * divisor))}; the most we can pay: "
                         f"{replies.shorthand(round(p[1]))}{replies.GST_WORDS['en'].get(r.get('gst_terms') or '', '')}")
        return ". ".join(parts) + "."

    def _close_loops(self, now: datetime) -> None:
        """DEC-118: one closing message per chat for the offers handed over in this pass (_hand_over)."""
        for chat, handed in self._closing.items():
            records = [o["record"] for o, _ in handed]
            todo = {r["record_id"]: plain.fields(",".join(k for k in o["state"]["asked"] if _lacking(r, k)))
                    for (o, _), r in zip(handed, records)}
            quotes = {q or o["record"]["message_id"] for o, q in handed}
            self._out(chat, [], "handover_reply", None, replies.closing(records, todo, self.lang(chat, now)), now,
                      reply_to=quotes.pop() if len(quotes) == 1 else None, label_models=[replies.label(r) for r in records])
        self._closing = {}

    def _collects_first(self, r: dict, prev: dict | None) -> bool:
        """DEC-118 (finish the flow, DEC-085): an offer only a person can price (Ask NJT, Grade B, an impossible
        config, a large lot) is asked what it lacks first and handed over once, at the end: when it lacks something
        the agent can ask, or the agent was already asking about it. Never a stock list's row. Not a large lot with
        decide.large_lot_first facts (DEC-143): a buyer at once, the trader asked only the lot's facts."""
        if not self.s.conversation.get("finish_flow") or r.get("item_index") is None or _listed({"record": r}):
            return False
        kinds = ("ask_njt",) if self._large_first() else ("ask_njt", "large_lot")
        only_a_person = (r.get("outcome") in kinds or r.get("status") == "grade_b"
                         or "impossible_config" in _flags(r))
        talked = bool(prev and (prev["state"]["asked"] or prev["state"]["counters"]))
        return only_a_person and bool(_missing(r) or talked)

    def _large_first(self) -> bool:
        """DEC-143: a large lot goes to a buyer at once, with one message asking the lot's facts."""
        return (self.s.decide.get("large_lot_first") or "collect") == "facts"

    def _large_lot_facts(self, chat: str, reply_to: str) -> list[str] | None:
        """DEC-143: the facts a message's large lots didn't give (the rate when any has none, then cash or GST bill,
        where the material is, full lot or part); None when the message offered no large lot."""
        everything = (OPEN, WINNING_PENDING, LOST_STATUS, ESCALATED, HUMAN, CLOSED)
        offers = [o for o in self.store.offers(chat, everything)
                  if o["record"].get("message_id") == reply_to and o["record"].get("outcome") == "large_lot"]
        if not offers:
            return None
        big = [o["record"] for o in offers]
        # DEC-180 (23 Nov: a price "+ tax", then "Cash or with GST bill?"; 20-21 Nov the same facts asked twice): what
        # any message of the offer gave, or its record holds, isn't asked; a fact asked once for it isn't asked again
        versions = [v for o in offers for v in self._versions(o)]
        ids = set().union(*(self._said_in(chat, o) for o in offers)) | {reply_to}
        said = " ".join(m.text or "" for i in ids if (m := self.store.get_message(i)))
        known = lots.stated(said)
        if any(((v.get("extracted") or {}).get("gst_terms") or v.get("gst_terms") or "unknown") != "unknown" for v in versions):
            known.add("gst")  # as read from the trader's words (or remembered terms, DEC-164)
        if any(v.get("location") or (v.get("extracted") or {}).get("location") for v in versions):
            known.add("location")
        asked = {f for r in self.store.outgoing(EVERY_SEND, chat) if r["reply_to"] in ids and r["action"] == "offer_hold"
                 for f in (*lots.FACTS, "rate", "photos") if any(w and w in (r["text"] or "") for w in replies.LOT_FACTS[f].values())}
        rate = ["rate"] if any(r.get("their_price_inr") is None for r in big) and "rate" not in asked else []
        # DEC-188: photos and the QC-done list, unless the trader sent pictures of it already
        photos = [] if "photos" in asked or any(
            (m := self.store.get_message(i)) and m.msg_type in ("image", "video") for i in ids) else ["photos"]
        return rate + [f for f in lots.FACTS if f not in known and f not in asked] + photos

    def _said_in(self, chat: str, o: dict) -> set[str]:
        """28 Nov: the messages an item was said in: its offer's versions, and any offer of the chat with the same
        label (the item said again, read as a new offer), within lots.open_days."""
        days = (getattr(self.s, "lots", None) or {}).get("open_days", 14)
        since = (datetime.fromisoformat(o["record"]["sent_at"]) - timedelta(days=days)).isoformat() \
            if o["record"].get("sent_at") else ""
        name = replies.label(o["record"])
        same = [x["record"] for x in self.store.offers(chat, EVERY)
                if replies.label(x["record"]) == name and (x["record"].get("sent_at") or "") >= since]
        return {r.get("message_id") for r in [*self._versions(o), *same] if r.get("message_id")}

    def _countered(self, chat: str, about: str | None = None) -> list[dict]:
        """The chat's offers we have countered and that are still above the band: a negotiation in progress. Only
        the offer a question quotes, when it quotes one (26 Oct)."""
        return [o for o in self.store.offers(chat, (OPEN,)) if o["state"]["counters"] and not self._lot(o)
                and o["record"].get("outcome") == "above_band" and o["state"]["waiting"] in ("counter", None)
                and (not about or o["thread_id"] == about)]

    def _versions(self, o: dict) -> list[dict]:
        """The offer's versions' records in the order the trader sent them: the thread as the trader built it."""
        return sorted((v["record"] for v in self.store.offers(o["chat_id"], EVERY) if v["thread_id"] == o["thread_id"]),
                      key=lambda r: r.get("sent_at") or "") or [o["record"]]

    def _worded(self, o: dict) -> dict:
        """The offer's record as our messages name it (DEC-240): said_as, the item in the trader's own words from the
        line that offered it (the thread's first version); gst_said "taxpaid" when the trader writes "tp" or "tax paid"
        more often than "incl GST". The same at drafting and at sending, so the guardrails find each line's item.
        Our label instead once the trader changed a spec their line named (a corrected RAM, another model)."""
        first, now = self._versions(o)[0], o["record"]
        was, is_ = first.get("extracted") or {}, now.get("extracted") or {}
        same = all(was.get(k) is None or is_.get(k) is None or was[k] == is_[k]
                   for k in ("brand", "model_raw", "cpu_tier", "cpu_gen", "ram_gb", "storage_gb"))
        said = replies.said_as(was.get("raw_span"), first, now.get("condition")) if same else None
        return {**o["record"], "said_as": said, "gst_said": "taxpaid" if self._says_tax_paid(o["chat_id"]) else None}

    def _says_tax_paid(self, chat: str) -> bool:
        """DEC-240 (9 Dec: GST included in the words the trader uses): the trader's
        own messages, the last 200, say GST included as "tp" / "tax paid" more often than "incl GST" / "with GST"."""
        texts = [m.text or "" for m in self.store.chat_messages(chat, datetime(9999, 1, 1, tzinfo=timezone.utc), 200)
                 if m.direction == "inbound"]
        paid = sum(len(replies.SAYS_TAX_PAID.findall(t)) for t in texts)
        return paid > sum(len(replies.SAYS_INCL_GST.findall(t)) for t in texts)

    def _trader_order(self, o: dict) -> tuple:
        """Where the trader offered the item: their message's time, then its line (2E, DEC-240)."""
        first = self._versions(o)[0]
        return first.get("sent_at") or "", first.get("item_index") or 0

    def _names_items(self, chat: str, quoted: str | None) -> bool:
        """DEC-238 (9 Dec: "for this" quoted a four-line offer and was read as its first line's price): the message a
        reply quotes made more than one offer, so a reply about one of them names it."""
        return bool(quoted) and len({v["thread_id"] for v in self.store.offers(chat, EVERY)
                                     if v["record"].get("message_id") == quoted}) > 1

    @staticmethod
    def _approval_note(why: str, lines: list[tuple]) -> str:
        """DEC-238 (9 Dec: a buyer approved "0.3k for this" not seeing which item or how far below their price): the
        Approve Replies row says why it waits for a tick (first, as _keep expects), then per item what the trader
        asked and our target."""
        items = "; ".join(
            f"{replies.label(o['record'])}: their price {replies.shorthand(o['record']['their_price_inr'])}"
            f"{', ' + str(o['record'].get('qty')) + ' pcs' if o['record'].get('qty') else ''}, our cash target "
            f"{replies.shorthand(o['record']['target_inr'])}" if o["record"].get("their_price_inr") and o["record"].get("target_inr")
            else replies.label(o["record"]) for o, _ in lines)
        return f"{why}. {items}"

    def _counter_quote(self, offers: list[dict]) -> str | None:
        """DEC-086: the trader message a counter answers: their question about our price since our last counter ("what
        can you offer me?"), when it came after the price they stated; else where they stated it."""
        stated = self._quote(offers, "price")
        since = max((o["state"]["since"] for o in offers if o["state"].get("counters") and o["state"].get("since")), default=None)
        if not since:
            return stated
        price_asks = {a["message_id"] for a in self.store.asks(offers[0]["chat_id"], ASK_STATUSES)
                      if a["kind"] in ("our_price", "best_price")}
        asked = [m for m in self.store.inbound_since(offers[0]["chat_id"], since) if m.message_id in price_asks]
        at = next((v.get("sent_at") for o in offers for v in self._versions(o) if v.get("message_id") == stated), None)
        if asked and (not at or asked[-1].sent_at > datetime.fromisoformat(at)):
            return asked[-1].message_id
        return stated

    def _quote(self, offers: list[dict], about: str) -> str | None:
        """The trader message an agent message about these offers quotes (26 Oct): a question about the offer
        ("detail") quotes the offer itself; a Grade A check ("check") quotes where the trader said Grade A; a counter
        ("price") quotes where they stated the price it answers. None when the offers point to different messages."""
        ids = set()
        for o in offers:
            versions = self._versions(o)
            hit = versions[0]
            if about == "check":
                hit = next((v for v in versions if v.get("condition") == "grade_a"), versions[-1])
            elif about == "price":  # where the price was stated: not an answer that only gave the GST terms (DEC-086)
                seen = None
                for v in versions:
                    stated = (v.get("extracted") or {}).get("price_text")
                    if stated and stated != seen:
                        hit, seen = v, stated
            ids.add(hit["message_id"])
        return ids.pop() if len(ids) == 1 else None

    def _was(self, o: dict) -> tuple[float, str] | None:
        """Our last counter and its GST terms, when the trader has since changed theirs: the repeat names both."""
        st = o["state"]
        if st.get("counters") and st.get("last_counter") and st.get("last_terms") \
                and st["last_terms"] != (o["record"].get("gst_terms") or "unknown"):
            return st["last_counter"], st["last_terms"]
        return None

    def _negotiation(self, o: dict) -> str:
        """DEC-063: what a buyer needs to take over a negotiation: the trader's prices so far, our counters, the
        target and walk-away (per piece, in the trader's terms), and their last message. In a buyer's words (DEC-069)."""
        r, st = o["record"], o["state"]
        words = replies.GST_WORDS["en"]
        asked, seen = [], None
        for v in self._versions(o):
            stated = (v.get("their_price_inr"), v.get("gst_terms"))
            if stated[0] and stated != seen:
                asked.append(f"{replies.shorthand(stated[0])}{words.get(stated[1] or '', '')}")
                seen = stated
        offered = st.get("offered") or ([st["last_counter"]] if st.get("last_counter") else [])
        ours = ", then ".join(replies.shorthand(p) for p in offered) + words.get(st.get("last_terms") or "", "") if offered else "?"
        prices = self._prices(o)
        divisor = self.s.pricing.gst_compare_divisors.get(r.get("gst_terms") or "unknown", 1.0)
        target = round(r["target_inr"] * divisor) if r.get("target_inr") else None  # in their terms, not our first step (DEC-086)
        limits = (f" Our target is {replies.shorthand(target)}; the most we can pay is "
                  f"{replies.shorthand(round(prices[1]))}{words.get(r.get('gst_terms') or '', '')}.") if prices and target else ""
        last = next((m.text for m in reversed(self.store.chat_messages(o["chat_id"], datetime.max.replace(tzinfo=timezone.utc), 5))
                     if m.direction == "inbound" and m.text), "")
        return (f"Still above our price after our {st['counters']} counters (we offered {ours}). Their prices: "
                f"{', then '.join(asked) or '?'}.{limits} Their last message: \"{last[:100]}\".")

    def _prices(self, o: dict, step: int = 0) -> tuple[float, float] | None:
        """(counter, walk-away) per piece in the trader's terms at this step of the ladder (DEC-083)."""
        n, p = self.s.negotiation, self.s.pricing
        ladder = n["ladder"]
        return replies.counter_prices(o["record"], p.gst_compare_divisors, ladder[min(step, len(ladder) - 1)],
                                      p.tolerance_pct, n["walk_away_factor"])

    def _comparable(self, o: dict) -> float:
        """The trader's price as NJT compares it (DEC-054): per piece, in the cash target's terms."""
        r = o["record"]
        return (r.get("their_price_inr") or 0) / self.s.pricing.gst_compare_divisors.get(r.get("gst_terms") or "unknown", 1.0)

    def _step(self, o: dict) -> tuple[int, str]:
        """DEC-083, DEC-086: the ladder's step for this offer's next counter, and how it moves: first; up (the trader
        came down since our last counter); best (up to the last step); hold (they didn't: our rate stays, using no
        step); person (still pushing after our best, or after negotiation.max_holds holds in a row). DEC-127: a push
        on price without a number after we asked their best price since our last counter (negotiation.climb_on_push)
        earns the next step too: two pushes per step."""
        st, n = o["state"], self.s.negotiation
        top = len(n["ladder"]) - 1
        if not st["counters"]:
            return 0, "first"
        last, before = st.get("step") or 0, st.get("their_at_counter")
        if last >= top:
            return last, "person"
        if before is not None and self._comparable(o) < before - 0.5:
            return last + 1, "best" if last + 1 == top else "up"
        if st.get("pushed") and n.get("climb_on_push"):
            return last + 1, "best" if last + 1 == top else "up"
        if (st.get("holds") or 0) >= n.get("max_holds", 2):
            return last, "person"
        return last, "hold"  # not knowing (a counter from before the ladder) holds too: never a step not earned

    # --- outgoing --------------------------------------------------------------------------------------

    def _out(self, chat: str, offers: list[dict], action: str, wait: tuple | None, text: str, now: datetime,
             pending: dict | None = None, label_models: list[str] | None = None, defer: bool = False,
             how: str | None = None, detail: str | None = None, reply_to: str | None = None) -> str | None:
        """A message for these offers: recorded, then sent (auto) or left for a buyer (approve, suggest).
        defer: an automatic message waits for the chat's quiet window (sent by drafts()). how: the mode, when the
        caller decided it (a counter that passed every gate). detail: why a buyer sees it. The new row's reply id;
        None when nothing was made (autonomy off, or the recipient could never get it). reply_to: the trader's message
        it quotes; for offers that all came in one message, that message."""
        how = how or mode(self.s, action)
        if how != "off" and any(_listed(o) for o in offers):  # a stock list's items: suggest only (§10), whatever the config says
            how = "off" if mode(self.s, "document_items") == "off" else "suggest"
        if how == "off":
            return None
        context = self._context(chat, now)
        if blocked := guardrails.recipient_problems(guardrails.address(chat), context):
            self._count(f"not drafted: {blocked[0]}")
            return None
        if not context.last_inbound_at or now - context.last_inbound_at > timedelta(hours=context.window_hours):
            # 11 Dec: a Winning offer's check came due as the trader's 24 hours ran out: drafted, blocked, expired and
            # drafted again at every pass (272 times in 45 minutes). Past the 24 hours nothing can go, so nothing is
            # drafted: an open offer goes to a person, as an expired draft's did; a Winning one stays Winning, and
            # what it waits for goes once the trader writes again
            for o in offers:
                if o["status"] == OPEN:
                    self._escalate(o, "needs_human", f"the agent's {plain.action(action).lower()} couldn't go out "
                                                     "within WhatsApp's 24 hours")
            if (chat, action, context.last_inbound_at) not in _OUTSIDE:  # once, not at every pass
                _OUTSIDE.add((chat, action, context.last_inbound_at))
                self._count(f"not drafted: outside WhatsApp's 24 hours ({action})")
            return None
        if how == "auto" and not defer and not self._newer(chat):
            self._greet(chat, action, now)  # a draft for a buyer is greeted when it goes (send), never ahead of it (DEC-132)
        row = {"reply_id": f"{chat}-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}", "chat_id": chat, "phone": guardrails.address(chat),
               "offer_ids": [o["thread_id"] for o in offers], "action": action, "mode": how, "text": text,
               "status": {"auto": "waiting", "approve": "waiting"}.get(how, "suggested"), "detail": detail,
               "created_at": now.isoformat(), "label_numbers": sorted(guardrails.label_numbers(label_models or [])),
               "reply_to": reply_to or (sent[0] if len(sent := [*{o["record"]["message_id"] for o in offers}]) == 1 else None)}
        self.store.add_outgoing(row)
        for o in offers:
            self._save(o, waiting="draft", reply_id=row["reply_id"], pending=(pending or {}).get(o["offer_id"]) or wait)
        self._count(f"{action} ({how})")
        if how == "auto" and not defer:
            self.send(row, text, now)
            for o in self.store.offers(chat, ACTIVE):  # as saved now: a send that went moved them on (_sent)
                if o["state"]["reply_id"] == row["reply_id"] and o["state"]["waiting"] == "draft":
                    self._save(o)  # held by the guardrails: its status says so
        elif how in ("approve", "suggest") and action in AWAITED and not any(_listed(o) for o in offers):
            # DEC-177 (11 drafts waited for a buyer's tick 18-27 Nov, none got it; the holding reply came only once a draft
            # expired, after WhatsApp's 24 hours, so it couldn't go either): the trader hears "will check" at once
            self._hold(chat, now, row["reply_to"], AWAITED[action])
        return row["reply_id"]

    def _greet(self, chat: str, action: str, now: datetime) -> None:
        """DEC-067, DEC-069: before the agent's first message to a trader each day, a greeting of its own for the time
        of day ("Good morning sir!"; "Hello sir!" before 05:00 and from 21:00, India time); before its first after a
        pause of conversation.greet_after_pause_hours, "Hello sir!". Once per day or pause: a hello back to the trader's
        own greeting counts. Never before that hello itself or an opt-out confirmation."""
        if not self.s.conversation.get("greetings") or action in ("acknowledge", "opt_out_confirmation", "greeting"):
            return
        if not (part := self._greeting_due(chat, now)):
            return
        text = replies.day_greeting(self.lang(chat, now), part)
        row = {"reply_id": f"{chat}-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}", "chat_id": chat, "phone": guardrails.address(chat),
               "offer_ids": [], "action": "greeting", "mode": "auto", "text": text, "status": "waiting", "detail": None,
               "created_at": now.isoformat(), "label_numbers": [], "reply_to": None}
        self.store.add_outgoing(row)
        self._count("greeting (auto)")
        self.send(row, text, now)

    def _greeting_due(self, chat: str, now: datetime, pushes: bool = True) -> str | None:
        """DEC-067: which greeting the agent's next message to this chat opens with: the time of day ("morning",
        "afternoon", "evening", else "other") when it hasn't greeted today, "other" ("Hello") after a pause of
        conversation.greet_after_pause_hours since its last greeting; None when it has greeted already. A requirement
        message that went to them counts: it opens with the greeting itself (DEC-135); not for the hello back to
        theirs (pushes False), which still asks for their stock."""
        local = now.astimezone(IST)
        greets = [datetime.fromisoformat(r["created_at"]) for r in self.store.outgoing(EVERY_SEND, chat)
                  if r["action"] == "acknowledge" or replies.GREETED.match(r["edited_text"] or r["text"] or "")]
        pushed = [datetime.fromisoformat(p["sent_at"] or p["created_at"])
                  for p in self.store.pushes("chat_id = ? AND status IN ('sent', 'unconfirmed')", (chat,))]
        greets = sorted([*greets, *(t for t in pushed if t <= now and pushes)])
        today = [g for g in greets if g.astimezone(IST).date() == local.date()]
        if not today:
            hour = local.hour
            return "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening" if 17 <= hour < 21 else "other"
        since = [today[-1], *(m.sent_at for m in self.store.chat_messages(chat, now + timedelta(seconds=1), 50)
                               if m.sent_at > today[-1])]
        pause = timedelta(hours=self.s.conversation.get("greet_after_pause_hours") or 24)
        return "other" if any(b - a >= pause for a, b in zip(since, since[1:])) else None

    def _newer(self, chat: str) -> bool:
        """DEC-132: a message from this chat came in since the run began and isn't read yet: hold what would go now."""
        return chat in self.busy or bool(self.newer and self.newer(chat))

    def _quiet(self, chat: str, now: datetime) -> bool:
        """The trader has been quiet long enough for the agent to answer: the window their newest message set
        (DEC-066), else conversation.quiet_window_seconds."""
        if chat in self.busy:  # their newer message isn't read yet: the next run answers both (DEC-072)
            return False
        last = self.store.last_inbound_at(chat)
        wait = self.store.quiet_seconds(chat) or self.s.conversation["quiet_window_seconds"]
        quiet = not last or now - datetime.fromisoformat(last) >= timedelta(seconds=wait)
        if quiet and last and (chat, last) not in _QUIET_OVER:
            waited = (now - datetime.fromisoformat(last)).total_seconds()
            if waited < wait + 600:  # the window just ended (not a chat quiet for days, after a restart)
                _QUIET_OVER.add((chat, last))
                capture.record("quiet_over", ids={"chat_id": chat}, payload={"last_inbound_at": last, "wait_seconds": wait},
                               metrics={"waited_seconds": round(waited, 1)})
        return quiet

    def send(self, row: dict, text: str, now: datetime) -> bool:
        """Through the guardrails, then the channel, under our own message id (the reply id). A refused or
        blocked send keeps holding its offers and is tried again; a send with no answer is left unconfirmed. Not while
        a message of theirs that came in during this run is still unread (DEC-132): the next run reads it first. The
        day's greeting goes just before it, if still due (DEC-067), never ahead of a draft that waits."""
        if self._newer(row["chat_id"]):
            self._count("held: the trader wrote again")
            _hold(row, "the trader wrote again")
            return False
        if self._night(row, now):  # tried again each run: it goes at the night's end, while the 24 hours last
            self._count("held: night (the agent's own message waits for the morning)")
            _hold(row, "night")
            return False
        self._greet(row["chat_id"], row["action"], now)
        offers = [o for o in self.store.offers(row["chat_id"], ACTIVE) if o["state"]["reply_id"] == row["reply_id"]]
        walk: dict[str, float] = {}
        for o in offers:
            if p := self._prices(o):
                name = replies.name(self._worded(o))  # as the counter names it (DEC-240)
                walk[name] = min(p[1], walk.get(name, p[1]))  # two items with one name: the lower walk-away
        context = self._context(row["chat_id"], now)
        context.label_numbers = guardrails.label_numbers([n for o in offers for n in (replies.label(o["record"]),
                                                                                         replies.name(self._worded(o)))]) | set(
            json.loads(row.get("label_numbers") or "[]") if isinstance(row.get("label_numbers"), str) else row.get("label_numbers") or [])
        lot_quote = row["action"] == "lot_quote"
        if lot_quote:  # DEC-116: never above the price a buyer saw in the draft (a replaced draft has none)
            quote = ((self.store.record(row["offer_ids"][0]) or {}).get("lot") or {}).get("quote") if row["offer_ids"] else None
            if quote and quote["reply_id"] == row["reply_id"]:
                walk["lot"] = quote["cap"]
        problems = guardrails.problems(guardrails.Outgoing(row["phone"], text, row["action"], walk,
                                                           lot=lot_quote or any(self._lot(o) for o in offers)), context)
        if problems:
            _hold(row, "blocked by the guardrails")
            self.store.update_outgoing(row["reply_id"], status="blocked", detail=_keep(row, "blocked: " + "; ".join(problems))[:500])
            self._count("blocked by the guardrails")
            return False
        if not self.store.claim(row["reply_id"], UNSENT):
            return False  # another run has it, or it already went
        try:
            provider_id = self.ch.send_text(row["phone"], text, client_id=row["reply_id"], reply_to=row.get("reply_to"))
        except httpx.HTTPStatusError as e:  # WhatsApp answered no: it didn't go
            _hold(row, "refused by WhatsApp")
            self.store.update_outgoing(row["reply_id"], status="failed", detail=f"refused: {e.response.status_code}")
            self._count("send refused")
            return False
        except Exception as e:  # no answer: it may or may not have gone; a person checks before it is resent
            self.store.update_outgoing(row["reply_id"], status="unconfirmed",
                                       detail=f"no answer from the provider ({type(e).__name__}): check before resending")
            self._count("send unconfirmed")
            return False
        self._sent(row, text, provider_id, now)
        return True

    def _night(self, row: dict, now: datetime) -> bool:
        """DEC-178 (17 messages the agent started itself went 21:00-08:00 between 18 and 27 Nov: hand-overs at 02:18,
        04:07, 04:26 and 05:11): in conversation.night_hours (India time), a message waits for the morning unless the
        trader wrote within conversation.night_reply_minutes (they are awake: the agent answers). A buyer's approved
        draft (their decision) and an opt-out's confirmation go whenever."""
        hours = self.s.conversation.get("night_hours")
        if not hours or row.get("mode") == "approve" or row["action"] == "opt_out_confirmation":
            return False
        start, end = (time.fromisoformat(h) for h in hours)
        local = now.astimezone(IST).time()
        if not (local >= start or local < end if start > end else start <= local < end):
            return False
        last = self.store.last_inbound_at(row["chat_id"])
        awake = timedelta(minutes=self.s.conversation.get("night_reply_minutes", 30))
        return not (last and now - datetime.fromisoformat(last) <= awake)

    def _sent(self, row: dict, text: str, provider_id: str, now: datetime) -> None:
        """What a sent message starts: the offers now wait on the trader's answer."""
        self.store.update_outgoing(row["reply_id"], status="sent", provider_message_id=provider_id, sent_at=now.isoformat(),
                                   detail=_keep(row, "") or None, edited_text=text if text != row["text"] else None)
        self._timing(row, now)
        self.store.add_message(Message(message_id=provider_id, source="live", chat_id=row["chat_id"],
                                       chat_name=row["phone"], sender="NJT agent", sender_role="agent",
                                       direction="outbound", sent_at=now, text=text, msg_type="text"))
        if row["action"] == "lot_quote" and (rec := self.store.record(row["offer_ids"][0])):  # DEC-116: on the Lots row
            if (quote := (rec.get("lot") or {}).get("quote")) and quote["reply_id"] == row["reply_id"]:
                self.store.save_records([{**rec, "lot": {**rec["lot"], "quote": {**quote, "sent_at": now.isoformat()}}}])
        for o in self.store.offers(row["chat_id"], ACTIVE):
            if o["state"]["reply_id"] != row["reply_id"]:
                continue
            wait, field, prices = o["state"]["pending"] or (None, None, None)
            keys = [k for k in (field or "").split(",") if k]
            st = {"waiting": wait, "field": field, "since": now.isoformat(), "pending": None,
                  "asked": o["state"]["asked"] + [k for k in keys if k not in o["state"]["asked"]]}
            if wait == "ask" and keys:  # how often each question went, and how many rounds (DEC-078, DEC-084)
                times = dict(o["state"].get("ask_times") or {})
                st["ask_times"] = {**times, **{k: times.get(k, 0) + 1 for k in keys}}
                st["rounds"] = (o["state"].get("rounds") or 0) + (keys != ["which"])
            if wait == "counter":  # the ladder's step, the trader's price it answered, holds in a row (DEC-083, DEC-086)
                before = o["state"]
                step = prices[2] if len(prices) > 2 else None
                held = bool(before["counters"]) and step == (before.get("step") or 0)
                st.update(counters=before["counters"] + 1, last_counter=prices[0], walk_away=prices[1],
                          last_terms=o["record"].get("gst_terms") or "unknown", step=step,
                          their_at_counter=prices[3] if len(prices) > 3 else None,
                          holds=(before.get("holds") or 0) + 1 if held else 0, pushed=False,
                          offered=[*(before.get("offered") or []), prices[0]])
                self._record(o, last_counter_inr=prices[0], offer_status="countered")
            elif wait == "ask":
                self._record(o, offer_status="awaiting_trader")
            self._save(o, **st)
        self._count("sent")

    def drafts(self, rows: list[dict], now: datetime) -> None:
        """Unsent replies, each run: send what a buyer approved in Approve Replies (their edit, if any), retry
        automatic sends, mark a send a crashed run left half-done as unconfirmed, and expire anything still
        unsent when the 24-hour window closes."""
        ticked = {r.get("reply_id"): r for r in rows if guardrails._yes(r.get("approve"))}
        window = timedelta(hours=self.s.conversation["window_hours"])
        for row in self.store.outgoing(UNSENT + STUCK):
            last = self.store.last_inbound_at(row["chat_id"])
            closes = (datetime.fromisoformat(last) if last else datetime.fromisoformat(row["created_at"])) + window
            if now > closes:
                self.store.update_outgoing(row["reply_id"], status="expired", detail="not sent before the 24-hour window closed")
                for o in self._release(row):
                    if o["status"] == OPEN:  # a Winning offer stays Winning without its check
                        self._escalate(o, "needs_human", f"the agent's {plain.action(row['action']).lower()} couldn't "
                                                         "go out within WhatsApp's 24 hours")
            elif row["chat_id"] in self.busy:  # a newer message from the trader is still to be read (DEC-072)
                continue
            elif row["status"] == "sending":  # a run stopped mid-send: don't guess, a person checks
                self.store.update_outgoing(row["reply_id"], status="unconfirmed",
                                           detail="a run stopped while sending: check before resending")
            elif row["mode"] == "auto" and (row["status"] == "blocked" or (row["status"] == "waiting" and self._quiet(row["chat_id"], now))
                                            or (row["status"] == "failed" and row["attempts"] < self.s.conversation["send_retries"])):
                self.send(row, row["text"], now)
            elif row["mode"] == "approve" and row["status"] in ("waiting", "blocked", "failed") and row["reply_id"] in ticked:
                edited = (ticked[row["reply_id"]].get("edited_text") or "").strip()
                self.send(row, edited or row["text"], now)
