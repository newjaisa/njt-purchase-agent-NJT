"""Every outgoing message passes here before it is sent (Hard rules 1 and 3, spec §10). `problems` lists why a
message may not go; it goes only when the list is empty. njt/conversation.py's send() (replies) and
njt/pushes.py's _send() (templates) are the only callers of the channel's send methods, and call them only
after `problems` came back empty.

A message may go only if:
- the kill switch is off on both sides: AGENT_SENDING_ENABLED in .env and the Control tab's sending_enabled;
- the recipient passes (`recipient_problems`): never an NJT staff number; always a trader whose agent_enabled
  is ticked in the Traders tab (and pilot, with pilot_traders_only); and while channel.live_sending is false,
  also one of channel.allowed_test_recipients or .env's ALLOWED_TEST_RECIPIENTS (DEC-131);
- no person is handling the chat (takeover), and free text stays inside the 24-hour window; a template
  (a push or follow-up) goes only to a trader whose opted_in is ticked (Hard rule 1);
- it contains no banned phrase, in any case (no commitment: never "confirmed", "PO", "payment", "dispatch"...);
- any price in it comes from a price template, carries "subject to confirmation", is for a lot only in the lot
  quote a buyer approved (DEC-026, DEC-116), and is at most the walk-away of the item on its line (on a line naming
  several items or none: the lowest walk-away of the message's items; a lot quote: the amount a buyer saw).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from purchase_agent.njt import plain

PRICE_ACTIONS = {"counter_at_target", "winning_reply", "accepted_reply", "lot_quote"}  # the templates that may carry a price (DEC-078: the recap; DEC-116: a lot's)
_SHORTHAND = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(k|lakhs?|lacs?)\b")
_RUPEES = re.compile(r"(?:rs\.?|inr|₹)\s*(\d[\d,]*(?:\.\d+)?)")
_GROUPED = re.compile(r"(?<![\d.])\d{1,3}(?:,\d{2,3})+(?![\d,])")
_BARE = re.compile(r"(?<![\d./])(?<!\d,)(?<!qty )(?<!qty)(?<!qty: )\d{4,}(?![\d]|,\d|/\d|\s*(?:series|pcs?\b|pieces?|nos\b|units?|qty))")  # 17500, 17500/-, 17500/pc; not 16/1000 or 17,500
# trade shorthand without the k (glossary: "17.5" is ₹17,500): a number below 1000 that isn't RAM, storage, a
# quantity, a generation, a screen, hours or a share
_SMALL = re.compile(r"(?<![\w.,/:])(?<!ryzen )(?<!ryzen)(?<!rs )(?<!rs\. )(?<!inr )(?<!₹)(?<!₹ )(\d{1,3}(?:\.\d+)?)(?!\d|[.,]\d|\s*-?\s*(?:k\b|lakh|lac|%|\"|''|inch|in\b|gb|tb|pcs?\b|pieces?|"
                    r"nos\b|units?|qty|gen\b|st\b|nd\b|rd\b|th\b|hours?|hrs?|days?|mins?|minutes?|x\b|/\d|-\d|series|more\b"
                    r"|am\b|pm\b|a\.m|p\.m|baje|:\d|weeks?|months?|years?|yrs?|kms?\b))")  # 26 Nov: "10 am to 7 pm" (FAQ)


WRITTEN_BY_LLM = {"llm_reply"}  # actions whose text the LLM drafts (DEC-046); every other message is a template
LLM_REPLY_MAX_CHARS = 300
# Numbers written as words, English and Hindi ("fifty pieces", "ek lakh"): never in a reply the LLM wrote
_NUMBER_WORDS = re.compile(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|"
                           r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakh|lakhs|lac|crore|dozen|"
                           r"ek|teen|chaar|char|paanch|panch|chhe|chah|saat|aath|nau|das|gyarah|barah|pandrah|bees|pachees|"
                           r"tees|chalees|pachas|pachaas|assi|nabbe|sau|hazaar|hazar|hazzar|karod)\b", re.I)  # not "do" or "saath": English "do", Hindi "with"


@dataclass
class Outgoing:
    phone: str  # E.164
    text: str
    action: str
    walk_aways: dict[str, float] = field(default_factory=dict)  # item label → walk-away per piece, trader's terms
    lot: bool = False  # DEC-026: a lot gets a price only in the lot quote a buyer approved (DEC-116)
    template: bool = False  # a WhatsApp template (outside the 24-hour window)


@dataclass
class Context:
    now: datetime
    kill_env: bool  # AGENT_SENDING_ENABLED
    kill_sheet: bool  # the Control tab's sending_enabled
    live_sending: bool
    allowed: set[str]  # digits of channel.allowed_test_recipients
    staff: set[str]  # digits of channel.njt_staff_numbers
    trader: dict | None  # the Traders tab row for the recipient, if any
    pilot_only: bool
    takeover_until: datetime | None
    last_inbound_at: datetime | None
    window_hours: float
    confirmation: str
    banned: list[str]
    label_numbers: set[str] = field(default_factory=set)  # numbers in the items' names: never prices
    llm_banned: list[str] = field(default_factory=list)  # more words an LLM-written reply may not use (DEC-046)


def _digits(number: str | None) -> str:
    return "".join(c for c in number or "" if c.isdigit())


GROUP = "group:"  # DEC-125: a group's chat id is GROUP + Meta's group id
GROUPS_DM = "groups-dm:"  # DEC-129: a one-to-one chat on the groups number (meta_cloud.GROUPS_DM)


def person_number(value: str | None) -> str:
    """A person's number as WhatsApp gives it: its digits, country code first. A 10-digit Indian mobile written
    without its 91 gets it in front (DEC-252, 14 Dec: 76 Traders rows were written so; the agent knew none of those
    traders, added a second row for each that wrote, and sent their requirement lists to the bare 10 digits)."""
    digits = _digits(value)
    return "91" + digits if len(digits) == 10 and digits[0] in "6789" else digits


def chat_key(chat: str | None) -> str:
    """A recipient as the allowlist, the staff list and the Traders keys know it: a group by its whole id (never the
    digits inside it, which could look like someone's number), a person by their number (person_number)."""
    chat = (chat or "").strip()
    return chat if chat.startswith((GROUP, GROUPS_DM)) else person_number(chat)


def address(chat: str) -> str:
    """Where a chat's messages go: a group as "group:<id>" (the channel writes to it as a group), a person as
    "+<digits>". Never "+group:...", which would read as a number."""
    return chat if chat.startswith((GROUP, GROUPS_DM)) else f"+{chat}"


def _yes(value) -> bool:
    return str(value).strip().upper() in ("TRUE", "YES", "Y", "1")


def label_numbers(labels: list[str]) -> set[str]:
    """The numbers in the items' own names (5490, 840, 15.6, 8, 256): never read as prices."""
    return {n for name in labels for n in re.findall(r"\d+(?:\.\d+)?", name)}


_LIST_NUMBER = re.compile(r"(?m)^[ ]*\d{1,2}[.)](?=[ ]|$)")  # "3. Screen size?": a question's number (DEC-084)


def prices(text: str, numbers: set[str]) -> list[float]:
    """Every amount in the text that reads as a price: 17.5k, 1.2 lakh, Rs 17,500, 17,500, 17500 or 17500/-,
    and the trade shorthand 17.5 or 17 (thousands). Numbers in the items' names, and a list's numbers at the start
    of a line, are not prices."""
    low = _LIST_NUMBER.sub(" ", text.lower())
    found = [float(n) * (1000 if unit == "k" else 100000) for n, unit in _SHORTHAND.findall(low)]
    found += [float(n.replace(",", "")) for n in _RUPEES.findall(low)]
    found += [float(n.replace(",", "")) for n in _GROUPED.findall(low)]
    found += [float(n) for n in _BARE.findall(low) if n not in numbers]
    found += [float(n) * 1000 for n in _SMALL.findall(low) if n not in numbers and float(n) >= 3]
    return found


def _banned(text: str, phrases: list[str]) -> list[str]:
    low = text.lower()
    return [p.strip() for p in phrases if re.search(rf"(?<!\w){re.escape(p.strip().lower())}(?!\w)", low)]


def test_numbers(channel: dict, extra: str | None = None) -> set[str]:
    """DEC-131: who gets messages while channel.live_sending is off: channel.allowed_test_recipients, and extra (.env's
    ALLOWED_TEST_RECIPIENTS, comma-separated), which keeps real numbers out of the repo."""
    return {chat_key(n) for n in [*(channel.get("allowed_test_recipients") or []), *(extra or "").split(",")]
            if chat_key(n)}


def recipient_problems(phone: str, c: Context) -> list[str]:
    """Who may get a message at all: checked before a draft is made, and again before it is sent."""
    out = []
    number = chat_key(phone)
    if re.fullmatch(r"\+?\d+", (phone or "").strip()) and len(_digits(phone)) < 11:  # DEC-252: WhatsApp would read
        out.append("the number has no country code: check it on the Traders tab")  # its first digits as a country's
    if number in c.staff:
        out.append("this is an NJT staff number: the agent never messages staff")
    if not (c.trader and _yes(c.trader.get("agent_enabled"))):
        out.append("the agent isn't switched on for this trader in the Traders tab")
    elif c.pilot_only and not _yes(c.trader.get("pilot")):
        out.append("this trader isn't ticked as a pilot trader in the Traders tab")
    if not c.live_sending and number not in c.allowed:
        out.append("during testing the agent only messages the test numbers")
    return out


def problems(o: Outgoing, c: Context) -> list[str]:
    out = []
    if not o.text.strip():
        out.append("empty message")
    if not (c.kill_env and c.kill_sheet):
        out.append("sending is switched off (the Control tab, or the agent's own setting)")
    out += recipient_problems(o.phone, c)
    if c.takeover_until and c.takeover_until > c.now:
        out.append("a buyer is handling this chat")
    if not o.template and (not c.last_inbound_at or c.now - c.last_inbound_at > timedelta(hours=c.window_hours)):
        out.append("the trader hasn't written in 24 hours, so WhatsApp allows only an approved template")
    if o.template and not (c.trader and _yes(c.trader.get("opted_in"))):
        out.append("this trader hasn't agreed to get our messages (Traders tab)")
    return out + content_problems(o, c)


def content_problems(o: Outgoing, c: Context) -> list[str]:
    """What the words themselves can't say, wherever they go: a commitment, a number in the LLM's own words, a price
    outside a counter or above the walk-away."""
    out = []
    if hits := _banned(o.text, c.banned):
        out.append(f"it reads like NJT committing to something: {', '.join(hits)}")
    if o.action in WRITTEN_BY_LLM:  # DEC-046: no number of any kind in a reply the LLM wrote, nothing like a promise, short
        if any(ch.isdigit() for ch in o.text) or _NUMBER_WORDS.search(o.text):
            out.append("a number in a reply in the agent's own words")
        if hits := _banned(o.text, c.llm_banned):
            out.append(f"sounds like a promise: {', '.join(hits)}")
        if len(o.text) > LLM_REPLY_MAX_CHARS:
            out.append(f"a reply in the agent's own words longer than {LLM_REPLY_MAX_CHARS} characters")
    return out + _price_problems(o, c)


@dataclass
class AlertContext:
    kill_env: bool  # AGENT_SENDING_ENABLED
    kill_sheet: bool  # the Control tab's sending_enabled
    live_sending: bool
    allowed: set[str]  # digits of channel.allowed_test_recipients


def alert_problems(phone: str, recipients: list[str], c: AlertContext) -> list[str]:
    """An alert to the business's own people (DEC-049): only to alerts.recipients, only with the kill switch off, and
    while live sending is off only to allowlisted numbers (Hard rule 1). Counts and a link only: no price check needed."""
    out = []
    number = _digits(phone)
    if not (c.kill_env and c.kill_sheet):
        out.append("sending is switched off (the Control tab, or the agent's own setting)")
    if number not in {_digits(r) for r in recipients}:
        out.append("not on the alert list")
    if not c.live_sending and number not in c.allowed:
        out.append("during testing the agent only messages the test numbers")
    return out


def counter_gates(record: dict, counters_sent: int, trader: dict | None, s) -> list[str]:
    """Why a counter can't go on its own (DEC-046): empty when every gate in autonomy.auto_counter holds, and the
    counter is sent without a buyer's approval (still through problems() above). Any reason: a buyer approves it.
    A flag stops it unless autonomy.auto_counter.allowed_flags names it, so a flag added later stops it too."""
    g = s.autonomy.get("auto_counter") or {}
    if not g.get("enabled"):
        return ["automatic counters are switched off"]
    out = []
    if not s.pricing.rules_confirmed:
        out.append("NJT's pricing rules aren't confirmed yet")
    if record.get("attachment_kind") in ("pdf", "spreadsheet", "photo"):  # a picture's item: a list's row (DEC-121)
        out.append("it's from a stock list, which never gets a price from the agent")
    if _yes((trader or {}).get("lot_seller")):
        out.append("this trader is marked as a lot seller")
    if record.get("llm_confidence") != "high":
        out.append("the agent wasn't fully sure it read the offer right")
    flags = {f.strip() for f in (record.get("flags") or "").split(",") if f.strip()}
    if hits := sorted(flags - set(g.get("allowed_flags") or [])):
        out.append("something about the offer was assumed or unusual: "
                   + plain.flags(", ".join(hits)))
    if (record.get("ratio") or 0) > g.get("max_ratio", 0):
        out.append(f"their price is {record['ratio'] - 1:.0%} above our target")
    value = (record.get("their_price_inr") or 0) * (record.get("qty") or 0)
    if not record.get("qty"):
        out.append("the quantity isn't stated")
    elif value > g.get("max_value_inr", 0):
        out.append(f"the deal is worth ₹{value:,.0f}, more than ₹{g.get('max_value_inr'):,} goes to a buyer")
    if counters_sent + 1 > g.get("max_round", 0):
        out.append(f"it's counter {counters_sent + 1}; only the first {g.get('max_round')} go on their own")
    if (column := g.get("trader_column", "auto_counter")) and not _yes((trader or {}).get(column)):  # DEC-247: null, everyone
        out.append("this trader isn't ticked for automatic counters in the Traders tab")
    return out


def _price_problems(o: Outgoing, c: Context) -> list[str]:
    if not prices(o.text, c.label_numbers):
        return []
    out = []
    if o.lot and o.action != "lot_quote":
        out.append("a price for a lot outside the lot quote a buyer approves")
    if o.action not in PRICE_ACTIONS:
        out.append(f"a price in a message of kind \"{plain.action(o.action).lower()}\": only a counter may carry one")
    if c.confirmation.lower() not in o.text.lower():
        out.append(f"a price without '{c.confirmation}'")
    if not o.walk_aways:
        return out + ["a price with no highest price of ours to check it against"]
    lowest = min(o.walk_aways.values())
    for line in o.text.splitlines():
        named = [w for name, w in o.walk_aways.items() if name.lower() in line.lower()]
        cap = named[0] if len(named) == 1 else lowest  # several items or none on the line: the strictest
        if any(p > cap + 0.5 for p in prices(line, c.label_numbers)):
            out.append("a price above the most we can pay")
            break
    return out
