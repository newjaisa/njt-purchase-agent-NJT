"""Per-trader memory (design 24 Nov 2026): what a trader told us that matters later, each fact dated and tied to the
message it came from. Read before the agent answers (the card); updated after a chat goes quiet (one small AI call,
`extract.read_memory`, whose every proposed change is checked here before it is kept).

- `trader_key`: who a chat's trader is: the number of their own chat; their group (a Trader Groups row naming one
  trader) and a number they gave as theirs too share it.
- `prepare` / `apply_changes`: the writer's input; the checks (the cited message is the trader's and holds the quoted
  words; the kind, subject and value are allowed; no money anywhere); a new value ends the old one; stock and promises
  expire.
- `card`: what the reader and the drafted replies see: the valid facts with their dates, what the records already say
  (the last offer), and what waits on NJT.

The store keeps the facts (`memory_facts`); every change is also a capture record (S3: the permanent record).

To look (read only, safe while the agent runs):

    uv run python -m purchase_agent.njt.memory --show 919800000001 [--history]   # one trader, all of it
    uv run python -m purchase_agent.njt.memory --all [--history]                 # every trader with something kept
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from purchase_agent.core.whatsapp_export import Message
from purchase_agent.njt import guardrails
from purchase_agent.njt.groups import members

IST = timezone(timedelta(hours=5, minutes=30))
SUBJECTS = {"profile": {"language", "city", "prefers_calls", "other_number", "best_time"},
            "terms": {"gst_terms", "grade", "sells_as"}}
VALUES = {("profile", "language"): {"english", "hinglish", "hindi"}, ("profile", "prefers_calls"): {"yes", "no"},
          ("terms", "gst_terms"): {"plus_gst", "plus_gst_9", "plus_gst_18", "incl_gst", "cash"}, ("terms", "grade"): {"grade_a", "as_is"},
          ("terms", "sells_as"): {"single", "lots", "both"}, ("deals", "left_business"): {"yes"}}
KIND_VALUES = {"deals": {"deals_in", "not_in", "only"}, "stock": {"has", "none", "arriving"}, "promise": {""}}
_MONEY = re.compile(r"(₹|\brs\.?\s*\d|\binr\b|\d+(?:\.\d+)?\s*k\b|\b\d{1,3},\d{3}\b|\b\d{5,}\b|\blakh|\blacs?\b)", re.I)
# A promise's words go to the trader in its reminder (Hard rule 3): model numbers only (840g5, t480, i5, 11th, 5420,
# 8/256); never a quantity, a rate or a number written as a word, nothing that reads like NJT committing
PROMISE_WORDS_MAX = 40
_MODEL_TOKEN = re.compile(r"^(?:(?=[a-z0-9-]*[a-z])(?=[a-z0-9-]*\d)[a-z0-9-]+|\d{3,4}|\d{1,2}/\d{3,4})$")
_QUANTITY_OR_RATE = re.compile(r"\d\s*(?:pcs?|pieces?|nos?|units?|qty|sets?|laptops?|%)\b|[@₹]|\bat\s+\d|\brs\b|\brate\s+\d",
                               re.I)
_AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s*\d[\d,]*(?:\.\d+)?(?:\s*/-)?|(?:@|\bat)\s*\d+(?:\.\d+)?\s*k?\b"
                     r"|\b\d+(?:\.\d+)?\s*(?:k|lakhs?|lacs?)\b|\b\d{1,3}(?:,\d{2,3})+\b|\b\d{5,}\b|\b\d+\.\d+\b",
                     re.I)  # in a buyer's note: masked
NAMES = {"gst_terms": "GST terms", "grade": "grade", "sells_as": "sells", "prefers_calls": "prefers calls",
         "other_number": "other number", "best_time": "best time to reach", "left_business": "left the business"}
WORDS = {"plus_gst": "GST bill on top", "plus_gst_9": "GST 9% on top", "plus_gst_18": "GST 18% on top", "incl_gst": "price includes GST", "cash": "cash, no bill",
         "grade_a": "Grade A", "as_is": "As Is", "deals_in": "deals in it", "not_in": "doesn't deal in it",
         "only": "deals only in this", "none": "none now", "has": "has it", "arriving": "coming"}


def trader_key(chat_id: str, group_rows: list[dict] | None = None, store=None) -> str:
    """Who a chat's trader is (see the module's note). A group naming no trader or several keeps a key of its own."""
    key = chat_id
    if chat_id.startswith(guardrails.GROUP):
        gid = chat_id[len(guardrails.GROUP):]
        row = next((r for r in group_rows or [] if str(r.get("group_id") or "").strip() == gid), None)
        numbers = members(row, "trader_numbers") if row else set()
        if len(numbers) != 1:
            return chat_id
        key = next(iter(numbers))
    digits = _digits(key)
    if store is not None and digits:
        owners = [k for k in store.memory_keys_for("profile", "other_number", digits) if k != digits]
        if owners:  # a number the trader gave as theirs too
            return owners[0]
    return digits or chat_id


def from_trader(m: Message) -> bool:
    return (m.direction == "inbound" and m.sender_role in ("trader", "unknown", None)
            and not (m.sender or "").startswith("forwarded_by:"))


def prepare(store, chat_id: str, key: str, now: datetime, cfg: dict) -> tuple[list[Message], str | None]:
    """The chat's messages memory hasn't read (at most memory.max_input_messages), and the writer's input; None
    when none of them is the trader's own text (nothing to read: the run just moves on)."""
    run = store.memory_run(chat_id) or {}
    covered = _dt(run.get("covered_until"))
    recent = store.chat_messages(chat_id, now + timedelta(seconds=1), int(cfg.get("max_input_messages", 40)))
    new = sorted((m for m in recent if covered is None or _aware(m.sent_at) > covered), key=lambda m: _aware(m.sent_at))
    if not any(from_trader(m) and ((m.text or "").strip() or m.attachment_kind) for m in new):
        return new, None
    return new, render_input(new, store.memory_facts(key, now.isoformat()), now, lambda m: describe(store, m))


def render_input(messages: list[Message], facts: list[dict], now: datetime, describe_message=None) -> str:
    """The writer's input: today, what is known (the trader's facts), their open promises with their dates and the
    reminders sent, and the new messages, each file, photo or offer described as NJT read it."""
    local = now.astimezone(IST)
    known = "\n".join(f"- [{f['kind']}/{f['subject']}] {f['value'] or ''}{', ' + f['scope'] if f['scope'] else ''}"
                      f"{', due ' + f['due_at'][:16] if f['due_at'] else ''} (said {_day(f['said_at'])})"
                      for f in facts if f["origin"] == "trader" and f["kind"] != "promise") or "(nothing yet)"
    promises = "\n".join(f"- [{promise_id(f)}] {f['subject']}: due {_day(f['due_at'], hour=True) if f['due_at'] else 'no time given'}"
                         f" (said {_day(f['said_at'])}; reminders sent: {f.get('reminders') or 0}; "
                         f"postponed: {f.get('postponements') or 0})"
                         for f in facts if f["kind"] == "promise") or "(none)"
    lines = []
    for m in messages:
        who = "TRADER" if from_trader(m) else "NJT"
        text = (m.text or "").strip() or f"({m.attachment_kind or m.msg_type})"
        what = describe_message(m) if describe_message and who == "TRADER" else ""
        lines.append(f"[{m.message_id}] {_aware(m.sent_at).astimezone(IST):%a %d %b %Y %H:%M} {who}: {_flat(text)}"
                     + (f" {what}" if what else ""))
    return (f"TODAY: {local:%a %d %b %Y, %H:%M} (India time)\n\nKNOWN ABOUT THIS TRADER:\n{known}\n\n"
            f"OPEN PROMISES:\n{promises}\n\nNEW MESSAGES (oldest first):\n" + "\n".join(lines))


def promise_id(f: dict) -> str:
    """How the writer names an open promise (OPEN PROMISES), to say what became of it."""
    return f"P-{f['fact_id'][:6]}"


def newest(messages: list[Message]) -> str:
    """The time memory has read up to: the newest of these messages by the moment it was sent."""
    return max(_aware(m.sent_at) for m in messages).isoformat()


def describe(store, m: Message) -> str:
    """What NJT made of a trader's message, for the writer: a file's or photo's kind and what was read off it (a
    stock list's units and models, an offer), or a text offer's items as read. Empty when there is nothing to add."""
    try:
        records = store.records_for(m.message_id)
    except Exception:
        return ""
    items = list(dict.fromkeys(r["item"] for r in records if r.get("item_index") is not None and r.get("item")))
    lot = next((r for r in records if r.get("lot") and not r.get("lot_id")), None)
    if m.attachment_kind:
        if lot:
            units = lot.get("units")
            size = len(units) if isinstance(units, list) else units or lot.get("qty")
            return (f"[{m.attachment_kind}: a stock list" + (f", {size} units" if size else "")
                    + (f": {'; '.join(items[:6])}" if items else "") + "]")
        if items:
            return f"[{m.attachment_kind}: an offer of {'; '.join(items[:4])}]"
        why = next((r.get("reason") for r in records if r.get("reason")), "")
        return f"[{m.attachment_kind}: {_flat(why) or 'not read'}]"
    return f"[read as: {'; '.join(items[:4])}]" if items else ""


def check(change, by_id: dict[str, Message], cfg: dict | None = None) -> str | None:
    """Why a proposed change can't be kept; None when it can. cfg's banned: phrases a promise's words never hold."""
    m = by_id.get(change.source_message_id)
    if m is None:
        return "cites a message it wasn't given"
    if not from_trader(m):
        return "not the trader's own message"
    quote = _norm(change.quote)
    bare_file = bool(m.attachment_kind) and not (m.text or "").strip()
    if bare_file and change.action == "done":
        pass  # a file or photo with no words, cited as the delivery of a promise
    elif len(quote) < 2 or quote not in _norm(_flat(m.text or "")):
        return "quote not in the message"
    subject, value = _norm(change.subject), _norm(change.value or "")
    if not subject:
        return "no subject"
    if change.kind in SUBJECTS and subject not in SUBJECTS[change.kind]:
        return "subject not allowed"
    if change.action in ("add", "replace"):
        allowed = VALUES.get((change.kind, subject)) or KIND_VALUES.get(change.kind)
        if allowed is not None and value not in allowed:
            return "value not allowed"
        if (change.kind, subject) == ("profile", "other_number") and not 10 <= len(_digits(value)) <= 12:
            return "not a phone number"
    if (change.kind, subject) != ("profile", "other_number") and (_MONEY.search(change.value or "")
                                                                  or _MONEY.search(change.subject or "")):
        return "money in a fact"
    if change.kind == "promise" and change.action in ("add", "replace") and (why := promise_words(change.subject, cfg)):
        return why
    if change.due and _due(change.due) is None:
        return "due time unreadable"
    if change.due and _due(change.due).astimezone(IST).date() < _aware(m.sent_at).astimezone(IST).date():
        return "due before it was said"  # a day before the message: misread ("tonight" said late is kept, from then)
    return None


def promise_words(subject: str, cfg: dict | None = None) -> str | None:
    """Why a promise's words can't go to the trader in a reminder; None when they can."""
    words = _norm(subject)
    if len(words) > PROMISE_WORDS_MAX:
        return "a promise's words too long"
    if _QUANTITY_OR_RATE.search(words) or guardrails._NUMBER_WORDS.search(words):
        return "a quantity or rate in a promise"
    if any(not _MODEL_TOKEN.match(t.strip(".,;:()")) for t in re.findall(r"\S*\d\S*", words)):
        return "a number in a promise that isn't a model's"
    if guardrails._banned(words, list((cfg or {}).get("banned") or [])):
        return "words the agent never sends, in a promise"
    return None


def apply_changes(store, key: str, chat_id: str, changes, messages: list[Message], now: datetime, cfg: dict) -> Counter:
    """Keep the changes that pass `check`. A new value for a kind and subject ends the one before; expire and done
    end it. What was dropped, and why, is counted."""
    by_id = {m.message_id: m for m in messages}
    counts: Counter = Counter()
    now_iso = now.isoformat()
    for c in changes:
        reason = check(c, by_id, cfg)
        if reason:
            counts[f"memory change dropped: {reason}"] += 1
            continue
        m = by_id[c.source_message_id]
        subject = _norm(c.subject)
        value = _phone(c.value) if (c.kind, subject) == ("profile", "other_number") else (_norm(c.value or "") or None)
        scope = c.scope if c.kind == "terms" else None
        said = _aware(m.sent_at)
        due = max(_due(c.due), said) if c.due else None  # a time earlier that day ("aaj raat", said late): from then
        facts = store.memory_facts(key, now_iso)
        if c.kind == "promise" and (c.action != "add" or c.promise):  # what became of an open promise: named by its id
            named = [f for f in facts if f["kind"] == "promise" and c.promise and promise_id(f) == c.promise.strip()]
            if not named:
                counts["memory change dropped: names no open promise"] += 1
                continue
            current = named
        else:
            current = [f for f in facts if f["kind"] == c.kind and _norm(f["subject"]) == subject]
        if c.action == "add" and any((f["value"] or None) == value and f["scope"] == scope
                                     and (c.kind != "promise" or f["due_at"] == _iso(due)) for f in current):
            counts["memory: already known"] += 1
            continue
        carried = {}
        if c.kind == "promise" and c.action in ("add", "replace") and current:  # a new time: postponed
            old = max(current, key=lambda f: _dt(f["said_at"]))
            postponed = (old.get("postponements") or 0) + 1
            if postponed > int(cfg.get("postponements_max", 2)):  # 24 Nov: twice at most, then dropped
                for f in current:
                    store.end_memory_fact(f["fact_id"], now_iso, f"dropped, postponed {postponed} times:{m.message_id}",
                                          chat_id)
                counts["memory: promise dropped, postponed too often"] += 1
                continue
            carried = {"reminders": old.get("reminders") or 0, "postponements": postponed,
                       "reminded_at": old.get("reminded_at")}
        for f in current:  # replace, expire, done; and an add with a new value replaces the old
            store.end_memory_fact(f["fact_id"], now_iso, f"{c.action}:{m.message_id}", chat_id)
            counts["memory: ended"] += 1
        if c.action in ("add", "replace"):
            store.add_memory_fact({
                "fact_id": hashlib.sha1(f"{key}|{c.kind}|{subject}|{value}|{m.message_id}".encode()).hexdigest()[:20],
                "trader_key": key, "kind": c.kind, "subject": subject, "value": value, "scope": scope,
                "said_at": said.isoformat(), "source_message_id": m.message_id, "quote": c.quote[:200], "origin": "trader",
                "due_at": due.isoformat() if due else None, "expires_at": _expires(c.kind, said, due, cfg),
                "created_at": now_iso, **carried}, chat_id)
            counts["memory: added"] += 1
    return counts


def card(store, key: str, chat_id: str, now: datetime, cfg: dict) -> str:
    """The trader's memory as the reader sees it: valid facts newest first, each with its date; the last offer;
    what waits on NJT. At most memory.card_max_chars."""
    lines = [f"- {_fact_line(f, masked=True)}" for f in sorted(store.memory_facts(key, now.isoformat()),
                                                               key=lambda f: _dt(f["said_at"]), reverse=True)]
    last, recent = store.offer_activity(chat_id, (now - timedelta(days=30)).isoformat())
    if last:
        lines.append(f"- Last offer: {_day(last)}; offers in the last 30 days: {recent}")
    for a in store.waiting_on_us(chat_id):
        lines.append(f"- Waiting on NJT since {_day(a['created_at'])}: {_flat(a.get('summary') or a['kind'])}")
    text, limit = "", int(cfg.get("card_max_chars", 1600))
    for line in lines:
        if len(text) + len(line) + 1 > limit:
            break
        text += line + "\n"
    return text.rstrip()


def standing_terms(store, key: str, now: datetime) -> dict:
    """The trader's terms said for all their stock (GST terms, grade): {"gst_terms": ..., "grade": ...}; "from_note":
    those a buyer's note gave (DEC-217: said back "as discussed")."""
    facts = [f for f in store.memory_facts(key, now.isoformat())
             if f["kind"] == "terms" and f["scope"] == "all_stock" and f["subject"] in ("gst_terms", "grade") and f["value"]]
    out: dict = {f["subject"]: f["value"] for f in facts}
    if noted := sorted({f["subject"] for f in facts if f["origin"] == NOTE_ORIGIN}):
        out["from_note"] = noted
    return out


# --- a buyer's note read into facts (DEC-217) -------------------------------------------------------------------
NOTE_ORIGIN = "buyer_note"  # the facts a buyer's note gave (and the note itself, kind buyer_note)
NOTE_RUN = "note:"  # memory_runs' key for a note read: "note:" + the note's fact id
NOTE_SUBJECTS = {"profile": {"language", "city", "prefers_calls", "best_time"}, "terms": {"gst_terms", "grade", "sells_as"}}


def notes_to_read(store, runs: dict[str, dict], now: datetime, retry_minutes: int = 30) -> list[dict]:
    """Buyers' notes not read yet (each note as written, not the trader's own words), oldest first; one that failed
    is tried again after retry_minutes, three times at most."""
    out = []
    for note in store.memory_facts_of_kind("buyer_note"):
        run = runs.get(NOTE_RUN + note["fact_id"]) or {}
        if run.get("covered_until") or (run.get("failures") or 0) >= 3:
            continue
        if run.get("failures") and now - _dt(run["updated_at"]) < timedelta(minutes=retry_minutes):
            continue
        out.append(note)
    return out


def note_input(note: str) -> str:
    """What the note reader sees: the note, its amounts hidden."""
    return "BUYER'S NOTE:\n" + _AMOUNT.sub("[amount]", note)


def check_note_fact(f, note: str) -> str | None:
    """Why a fact read from a note can't be kept; None when it can: memory's own kinds and values, the note's own
    words, no money; never another number, a promise or stock."""
    quote, subject, value = _norm(f.quote), _norm(f.subject), _norm(f.value)
    if len(quote) < 2 or quote not in _norm(_AMOUNT.sub("[amount]", note)):
        return "quote not in the note"
    if not subject:
        return "no subject"
    if f.kind in NOTE_SUBJECTS and subject not in NOTE_SUBJECTS[f.kind]:
        return "subject not allowed"
    allowed = VALUES.get((f.kind, subject)) or KIND_VALUES.get(f.kind)
    if allowed is not None and value not in allowed:
        return "value not allowed"
    if _MONEY.search(f.value or "") or _MONEY.search(f.subject or "") or "[amount]" in value:
        return "money in a fact"
    return None


def apply_note_facts(store, note: dict, facts, now: datetime) -> Counter:
    """DEC-217: the facts a buyer's note states, each checked: a new value ends the one before it, whoever said it (the
    note wins over what the chats gave before it; the trader's own later word ends it again, as memory does). A fact
    the note doesn't restate stays: a cleared or shorter note never ends one (29 Nov)."""
    counts: Counter = Counter()
    key, now_iso = note["trader_key"], now.isoformat()
    for f in facts:
        if reason := check_note_fact(f, note["value"] or ""):
            counts[f"memory: note fact dropped: {reason}"] += 1
            continue
        subject, value = _norm(f.subject), _norm(f.value)
        scope = (f.scope or "all_stock") if f.kind == "terms" else None
        current = [x for x in store.memory_facts(key, now_iso) if x["kind"] == f.kind and _norm(x["subject"]) == subject]
        if any((x["value"] or None) == value and x["scope"] == scope for x in current):
            counts["memory: note fact already known"] += 1
            continue
        for x in current:
            store.end_memory_fact(x["fact_id"], now_iso, f"replace:note:{note['fact_id']}")
            counts["memory: ended"] += 1
        store.add_memory_fact({
            "fact_id": hashlib.sha1(f"{key}|{f.kind}|{subject}|{value}|note:{note['fact_id']}".encode()).hexdigest()[:20],
            "trader_key": key, "kind": f.kind, "subject": subject, "value": value, "scope": scope,
            "said_at": note["said_at"], "source_message_id": f"note:{note['fact_id']}", "quote": f.quote[:200],
            "origin": NOTE_ORIGIN, "due_at": None, "expires_at": None, "created_at": now_iso})
        counts["memory: note fact added"] += 1
    return counts


def reminders_due(store, now: datetime, window_hours: float, quiet_hours: list[str] | None,
                  cfg: dict | None = None, holidays=None) -> list[dict]:
    """The promises whose next reminder has come (24 Nov): the first memory.reminder_after_days after the
    promised time (or after it was said, when it had none), the next as long after, at most memory.reminders_max;
    as long after the last, the promise expires (dropped). Each: {fact, chat_id, inside, number} (inside: the
    trader's 24 hours are open, so plain text can go; late: more than memory.reminder_late_days past its time, so
    skipped rather than sent stale). The next reminder never comes sooner than memory.reminder_after_days after the
    last one went. Nothing in quiet hours (India time), on a Sunday or on a holiday (config holidays)."""
    cfg = cfg or {}
    local = now.astimezone(IST)
    if local.weekday() == 6 or _in_quiet(local, quiet_hours) or local.date().isoformat() in (holidays or {}):
        return []
    late_after = timedelta(days=float(cfg.get("reminder_late_days", 3)))
    gap, most = _reminder_gap(cfg), int(cfg.get("reminders_max", 2))
    hold = timedelta(hours=float(cfg.get("reminder_hold_hours", 3)))
    out = []
    for f in store.open_promises(now.isoformat()):
        done = f.get("reminders") or 0
        # the first 2 days after its time; each next 2 days after the last went (after a postponement: its new time)
        next_at = max(_promise_base(f) + gap, (_dt(f.get("reminded_at")) or _promise_base(f)) + gap)
        if done >= most or now < next_at:
            continue
        m = store.get_message(f["source_message_id"]) if f["source_message_id"] else None
        if m is None:
            continue
        last = _dt(store.last_inbound_at(m.chat_id))
        covered = _dt((store.memory_run(m.chat_id) or {}).get("covered_until"))
        if last and (covered is None or covered < last):
            continue  # memory hasn't read all their messages: one of them may be the delivery
        if last and now - last < hold:
            continue  # they are writing now: not in the middle of a conversation
        if store.waiting_on_us(m.chat_id):
            continue  # NJT owes them an answer first
        inside = bool(last) and now - last < timedelta(hours=window_hours)
        out.append({"fact": f, "chat_id": m.chat_id, "inside": inside, "number": done + 1,
                    "late": now - next_at > late_after})
    return out


def reminder_batches(due: list[dict]) -> list[dict]:
    """A chat's promises due together: one message names them all. {chat_id, inside, facts, number}."""
    batches: dict[str, dict] = {}
    for d in due:
        b = batches.setdefault(d["chat_id"], {"chat_id": d["chat_id"], "inside": d["inside"], "facts": [], "number": 0})
        b["facts"].append(d["fact"])
        b["number"] = max(b["number"], d["number"])
    return list(batches.values())


def close_by_offers(store, key: str, chat_id: str, messages: list[Message], now: datetime) -> Counter:
    """A narrow backup to the writer: an offer from the trader, after the promise, naming the exact model a promise
    (or a stock "arriving") named, closes it ("5420 offer" and an offer of a Dell 5420)."""
    counts: Counter = Counter()
    now_iso = now.isoformat()
    waiting = [f for f in store.memory_facts(key, now_iso)
               if f["kind"] == "promise" or (f["kind"] == "stock" and f["value"] == "arriving")]
    for m in messages:
        if not waiting or not from_trader(m):
            continue
        offered = " ".join(r.get("item") or "" for r in store.records_for(m.message_id) if r.get("item_index") is not None)
        words = set(re.findall(r"[a-z0-9]+", offered.lower()))
        for f in list(waiting):
            models = {w for w in re.findall(r"[a-z0-9]+", f["subject"].lower()) if len(w) >= 3 and any(ch.isdigit() for ch in w)}
            if models and models <= words and _aware(m.sent_at) > _dt(f["said_at"]):
                store.end_memory_fact(f["fact_id"], now_iso, f"done:offer:{m.message_id}", chat_id)
                waiting.remove(f)
                counts["memory: promise closed by an offer of its model"] += 1
    return counts


def expiry_after_reminder(f: dict, at: datetime, cfg: dict) -> str:
    """A promise reminded now is kept until as long after its last reminder (24 Nov: two, then dropped), so a
    reminder held by a Sunday or a holiday never runs it out early."""
    left = max(0, int(cfg.get("reminders_max", 2)) - (f.get("reminders") or 0) - 1)
    keep = at + _reminder_gap(cfg) * (left + 1)
    old = _dt(f.get("expires_at"))
    return max(keep, old).isoformat() if old else keep.isoformat()


def _reminder_gap(cfg: dict) -> timedelta:
    return timedelta(days=float(cfg.get("reminder_after_days", 2)))


def _promise_base(f: dict) -> datetime:
    """When a promise's reminders count from: its time, or when it was said."""
    return _dt(f.get("due_at")) or _dt(f["said_at"])


def _in_quiet(local: datetime, quiet_hours: list[str] | None) -> bool:
    if not quiet_hours or len(quiet_hours) != 2:
        return False
    start, end = (time.fromisoformat(t) for t in quiet_hours)
    now = local.time()
    return now >= start or now < end if start > end else start <= now < end


def summary(store, key: str, now: datetime, limit: int = 500) -> str:
    """The Traders tab's memory cell: what the trader told us that still holds, newest first, one line each (buyers'
    own notes are in their column)."""
    text = ""
    for f in sorted(store.memory_facts(key, now.isoformat()), key=lambda f: _dt(f["said_at"]), reverse=True):
        if f["kind"] == "buyer_note":
            continue
        line = _fact_line(f)
        if len(text) + len(line) + 1 > limit:
            break
        text += line + "\n"
    return text.rstrip()


def sync_buyer_notes(store, rows: list[dict], now: datetime) -> Counter:
    """The Traders tab's memory_notes column: a buyer's note is the trader's buyer_note fact; a changed cell replaces
    it, an emptied one ends it. No AI."""
    counts: Counter = Counter()
    now_iso = now.isoformat()
    for row in rows:
        key = _phone(row.get("phone"))
        if not key:
            continue
        note = " ".join(str(row.get("memory_notes") or "").split())[:1000]
        if note.upper() in ("TRUE", "FALSE"):  # a checkbox's value (the tab's checkboxes reached the column): no note
            note = ""
        current =[f for f in store.memory_facts(key, now_iso) if f["kind"] == "buyer_note"]
        if [f["value"] for f in current] == ([note] if note else []):
            continue
        for f in current:
            store.end_memory_fact(f["fact_id"], now_iso, "buyer")
            counts["memory: buyer note ended"] += 1
        if note:
            store.add_memory_fact({"fact_id": hashlib.sha1(f"{key}|buyer_note|{note}|{now_iso}".encode()).hexdigest()[:20],
                                   "trader_key": key, "kind": "buyer_note", "subject": "note", "value": note, "scope": None,
                                   "said_at": now_iso, "source_message_id": None, "quote": None, "origin": "buyer_note",
                                   "due_at": None, "expires_at": None, "created_at": now_iso})
            counts["memory: buyer note"] += 1
    return counts


def open_offers(offers: list[dict]) -> str:
    """The chat's open offers as the reader sees them: the item as recorded, where it stands, what is still asked."""
    lines = []
    for o in offers:
        r, st = o.get("record") or {}, o.get("state") or {}
        asked = ", ".join(k for k in st.get("asked") or [] if k)
        lines.append(f"- {_flat(r.get('item') or 'an item')} ({o.get('status')}"
                     + (f", waiting on the trader's answer: {asked}" if asked and st.get("waiting") == "ask" else "")
                     + (", NJT's counter sent" if st.get("counters") else "") + ")")
    return "\n".join(lines)


def _fact_line(f: dict, masked: bool = False) -> str:
    """One fact in words. masked (the reader's card): amounts in a buyer's note hidden, so none can fill an offer."""
    when = (f"said {_day(f['said_at'])}" if f["origin"] == "trader" else f"noted {_day(f['said_at'])}"
            if f["kind"] == "buyer_note" or f["origin"] != NOTE_ORIGIN else f"from a buyer's note, {_day(f['said_at'])}")
    subject, value = f["subject"], f["value"] or ""
    if f["kind"] == "buyer_note":
        return f"Buyer's note: {_AMOUNT.sub('[amount]', value) if masked else value} ({when})"
    if f["kind"] == "promise":
        return f"They said they'd send or do: {subject}" + (f", by {_day(f['due_at'], hour=True)}" if f["due_at"] else "") \
            + f" ({when})"
    if f["kind"] == "stock":
        return f"Stock, {subject}: {WORDS.get(value, value)}" + (f" (expected {_day(f['due_at'])})" if f["due_at"] else "") \
            + f" ({when})"
    scope = {"all_stock": " on all their stock", "some": " on some stock"}.get(f["scope"] or "", "")
    if f["kind"] == "deals" and subject != "left_business":
        return f"Deals, {subject}: {WORDS.get(value, value)} ({when})"
    name = NAMES.get(subject, subject)
    return f"{name[:1].upper()}{name[1:]}: {WORDS.get(value, value) or 'yes'}{scope} ({when})"


def _expires(kind: str, said: datetime, due: datetime | None, cfg: dict) -> str | None:
    if kind == "stock":
        return (max(said, due or said) + timedelta(days=int(cfg.get("stock_days", 7)))).isoformat()
    if kind == "promise":  # its reminders, then as long again: dropped (24 Nov)
        return ((due or said) + _reminder_gap(cfg) * (int(cfg.get("reminders_max", 2)) + 1)).isoformat()
    return None


def _due(text: str | None) -> datetime | None:
    """A date (the end of that working day, 18:00 India time) or a date and time, India time."""
    if not text:
        return None
    try:
        t = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    if len(text.strip()) <= 10:
        t = datetime.combine(t.date(), time(18, 0))
    return t if t.tzinfo else t.replace(tzinfo=IST)


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def _dt(text: str | None) -> datetime | None:
    return _aware(datetime.fromisoformat(text)) if text else None


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=IST)


def _day(text: str | None, hour: bool = False) -> str:
    if not text:
        return "?"
    t = _aware(datetime.fromisoformat(text)).astimezone(IST)
    return f"{t:%d %b %H:%M}" if hour and (t.hour, t.minute) != (18, 0) else f"{t:%d %b}"


def _flat(text: str) -> str:
    return " / ".join(part.strip() for part in str(text).splitlines() if part.strip())


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _digits(text: str | None) -> str:
    return "".join(ch for ch in str(text or "") if ch.isdigit())


def _phone(text: str | None) -> str:
    digits = _digits(text)
    return "91" + digits if len(digits) == 10 else digits


# --- looking at it: the command line ------------------------------------------------------------------------------

def _current(f: dict, now: datetime) -> bool:
    return not f["ended_at"] and not (f["expires_at"] and _dt(f["expires_at"]) <= now)


def _who(store, key: str) -> str:
    name = None if key.startswith(guardrails.GROUP) else store.chat_name(key)
    return (f"+{key}" if key.isdigit() else key) + (f" ({name})" if name and _digits(name) != key else "")


def _how_ended(f: dict, now: datetime) -> str:
    if f["ended_at"]:
        why = {"replace": "replaced", "expire": "no longer true", "done": "kept", "buyer": "the buyer's note changed"}
        return f"ended {_day(f['ended_at'])}: {why.get(f['ended_by'].split(':')[0], f['ended_by'])}"
    return f"expired {_day(f['expires_at'])}"


def show(store, key: str, now: datetime, cfg: dict, history: bool = False) -> str:
    """One trader's memory, all of it: what the agent uses now, each fact with the words it rests on; the promises
    and their reminders; with history, what ended and why; what the reader sees; the Traders tab's summary."""
    facts = store.memory_history(key)
    if not facts:
        return f"{_who(store, key)}: nothing remembered"
    now_facts = sorted((f for f in facts if _current(f, now)), key=lambda f: _dt(f["said_at"]), reverse=True)
    run = store.memory_run(key) or {}
    lines = [_who(store, key),
             f"  chat read up to {_day(run.get('covered_until'), hour=True)} (updated {_day(run.get('updated_at'), hour=True)})"
             + (f", {run['failures']} failed tries" if run.get("failures") else "") if run else "  chat not read yet",
             "", "  Now (what the agent uses), newest first:"]
    for f in now_facts:
        lines.append(f"    - {_fact_line(f)}" + (f'   "{_flat(f["quote"])}"' if f["quote"] else ""))
        if f["kind"] == "promise":
            lines.append(f"        reminders {f['reminders']} of {cfg.get('reminders_max', 2)}"
                         + (f", last {_day(f['reminded_at'], hour=True)}" if f["reminded_at"] else "")
                         + (f"; new time given {f['postponements']}x" if f["postponements"] else "")
                         + (f"; dropped after {_day(f['expires_at'])}" if f["expires_at"] else ""))
    if not now_facts:
        lines.append("    (nothing now)")
    if history:
        past = [f for f in facts if not _current(f, now)]
        lines += ["", "  History (oldest first):"] + [f"    - {_fact_line(f)}; {_how_ended(f, now)}" for f in past] \
            + (["    (none)"] if not past else [])
    lines += ["", "  What the reader sees with each message:"]
    lines += [f"    {line}" for line in (card(store, key, key, now, cfg) or "(nothing)").splitlines()]
    lines += ["", "  On the Traders tab (memory column):"]
    lines += [f"    {line}" for line in (summary(store, key, now) or "(nothing)").splitlines()]
    return "\n".join(lines)


def everyone(store, now: datetime, history: bool = False) -> str:
    """Every trader with something remembered, the most recently told first: their facts now, one line each (with
    history, the ended ones too); then the totals."""
    blocks, counts = [], Counter()
    for key in store.memory_trader_keys():
        facts = store.memory_history(key)
        live = [f for f in facts if _current(f, now)]
        counts["traders"] += 1
        counts["facts now"] += len(live)
        counts["open promises"] += sum(f["kind"] == "promise" for f in live)
        counts["ended or expired"] += len(facts) - len(live)
        shown = sorted(live if not history else facts, key=lambda f: _dt(f["said_at"]), reverse=True)
        if not shown:
            continue
        newest = max(_dt(f["said_at"]) for f in shown)
        rows = [f"    - {_fact_line(f)}" + ("" if _current(f, now) else f"; {_how_ended(f, now)}") for f in shown]
        blocks.append((newest, "\n".join([f"{_who(store, key)}: {len(live)} now", *rows])))
    blocks.sort(key=lambda b: b[0], reverse=True)
    totals = ", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing remembered yet"
    return "\n\n".join([b for _, b in blocks] + [f"Total: {totals}"])


def main() -> None:
    import argparse
    import sys
    from pathlib import Path

    from purchase_agent.config import ROOT, get_settings
    from purchase_agent.core.store import Store

    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="What the agent remembers about traders. Read only: safe while it runs.")
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("--show", metavar="NUMBER", help="one trader, all of it (their number, country code first)")
    which.add_argument("--all", action="store_true", help="every trader with something remembered")
    ap.add_argument("--history", action="store_true", help="also what ended (replaced, no longer true, kept) and why")
    ap.add_argument("--db", type=Path, help="another database file (default: the live one, channel.webhook_db)")
    args = ap.parse_args()
    s = get_settings()
    path = args.db or ROOT / s.channel["webhook_db"]
    if not path.exists():
        raise SystemExit(f"no database at {path}")
    store, now = Store(path, read_only=True), datetime.now(IST)
    cfg = s.memory if isinstance(getattr(s, "memory", None), dict) else {}
    if args.show:
        key = args.show if args.show.startswith(guardrails.GROUP) else trader_key(_phone(args.show), None, store)
        print(show(store, key, now, cfg, args.history))
    else:
        print(everyone(store, now, args.history))
    store.close()


if __name__ == "__main__":
    main()
