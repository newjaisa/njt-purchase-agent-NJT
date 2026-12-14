"""Requirement messages (spec §12; milestone B3; DEC-096).

    uv run python -m purchase_agent.njt.pushes --dry-run              # what would go, and to whom
    uv run python -m purchase_agent.njt.pushes --dry-run --kind new   # the midday message: what's new or urgent
    uv run python -m purchase_agent.njt.pushes --send                 # NJT only

When (DEC-163, 25 Nov; was one a day at 10:00, DEC-148). With pushes.enabled, the timer jobs send each trader the
list at most once in pushes.every_days (3) days, counted from the last list they got (one they asked for too), at
their time: the hour they most often write, once they have written on pushes.their_time_min_days days within
their_time_days, else pushes.default_hour (10:00); never in pushes.quiet_hours (an hour inside goes at its end). One
deal at a time: no list while an offer of theirs still under way (open, Winning awaiting NJT, or with a person) had
a message within pushes.deal_hold_hours (48). After a pause the first round is spread over every_days days (each
trader's day from their number). None on Sundays or Karnataka's bank holidays (DEC-158; njt/holidays.py): those
traders get it the next working day. An hour the agent was off isn't made up: its traders get it the next day.

Relevant only (DEC-163). Each trader gets the item groups ticked for them on the Traders tab (laptop, desktop, mac,
chromebook, aio; none ticked: all), less the requirements memory heard they don't deal in or don't have this week
(its stock facts last 7 days); a line is left out only when what they said covers all of it ("no 7th gen" keeps
"i5 7th/10th"). A trader who has left the business gets none. The command's "new" kind (the retired midday message,
DEC-127) sends only what each trader hasn't had today, High Priority first and marked (Urgent).

What goes. NJT's open requirements (To Purchase, through njt/sources.py; desktop rows only with
demand.desktops_enabled; only pushes.brands when set), one line each ("Dell/HP/Lenovo i5 8th/10th, i7 8th,
Ryzen 5 5000 series 60 pcs"), as many as fit pushes.max_requirements_per_push and summary_max_chars, then
"+N more, reply LIST". In what order (DEC-173, pushes.rotate): P1 rows of To Purchase's Priority Ranking (and High
Priority) first; then the rest by when the trader last saw each line, never seen first, P2 before unranked; so what
one list can't hold comes round in the next. One line with single spaces, as Meta requires of a template variable; never a price.
DEC-142: each requirement on its own numbered line: outside the 24-hour window the template
pushes.list_template_<n> (n the lines shown, its own text holding the numbers and line breaks a variable can't),
inside it the same words as plain text (pushes.free_form_in_window), with no template to pay for.
On the fake (channel.provider: fake), only invented requirements (--demand eval/synthetic/...): Hard rule 5.

To whom. Traders in the Traders tab whose opted_in and agent_enabled are ticked (and pilot, with
pilot_traders_only); while channel.live_sending is false, only allowed_test_recipients; never NJT staff;
never a trader who sent STOP, unless NJT ticks opted_in again with a later opted_in_at. Every push is a
template through the guardrails (kill switch, opt-in), sent under its own id so a retry
can't send it twice, within pushes.daily_cap templates in any 24 hours (follow-ups included). Sending needs
pushes.enabled.

After (the timer jobs, only when the sheet was read). A follow-up template (njt_requirement_followup)
pushes.follow_up_after_hours later, if the trader hasn't written since, only with pushes.max_follow_ups above 0
(0 since DEC-096: the next morning's list is the reminder). A message within the 24-hour window
after a push or its follow-up: the push counts as replied, its offers carry push_id, and the pushed
requirements they fit (by the line sent: rows shift) are recorded first (spec §8). If the push left
requirements out, the full list goes as free text when they ask ("LIST", or a question about what NJT is
buying; DEC-127, pushes.full_list_on_reply). STOP (or a variant in
pushes.stop_words) opts the trader out: no more templates, the Traders tab's opted_in unticked (a row added
if the number isn't there), one confirmation. Free-text replies wait for the quiet window (DEC-018).

Prints counts, masked numbers and the summary (requirements, never prices).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

from purchase_agent.config import Settings
from purchase_agent.core.channel.base import Channel
from purchase_agent.core.message import Message
from purchase_agent.core import capture
from purchase_agent.core.store import Store
from purchase_agent.njt import guardrails, holidays, memory, replies
from purchase_agent.njt.conversation import (ESCALATED, EVERY_SEND, HUMAN, IST, LIST_ASKS, OPEN, WINNING_PENDING,
                                             Conversation)
from purchase_agent.njt.decide import ITEM_GROUPS
from purchase_agent.njt.demand import Demand, Requirement
from purchase_agent.njt.vocabulary import Cpu, clean, model_key

KINDS = ("daily", "new")  # DEC-096: the morning list, and the midday messages with what's new or urgent

BRANDS = {"dell": "Dell", "hp": "HP", "lenovo": "Lenovo", "apple": "Apple", "asus": "Asus", "acer": "Acer"}
LIST_MAX_CHARS = 3500  # a WhatsApp text holds 4096 characters


FREE_TEXT = "plain text"  # DEC-125: a push to a group inside its window, as text, not a template


def _one_line(text: str) -> str:
    """Single spaces, no line breaks or tabs: Meta rejects them in template variables."""
    return " ".join(str(text or "").split())


def _ordinal(n: int) -> str:
    return f"{n}th" if 11 <= n % 100 <= 13 else f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def _cpus(cpus: tuple[Cpu, ...], unmapped: tuple[str, ...]) -> str:
    """i5 8th/10th, i7 8th, Ryzen 5 5000 series: a tier's generations together. A tier wanted with and without
    a generation is shown both ways ("i5, i5 8th"); spellings the mapping doesn't know are shown as written."""
    groups: dict[str, list[str]] = {}
    for c in cpus:
        if c.family == "ryzen":
            name = f"Ryzen {c.tier}" + (" Pro" if c.pro else "")
            groups.setdefault(name, []).append(f"{c.gen}000 series" if c.gen else "")
        elif c.family in ("pentium", "celeron"):
            groups.setdefault(c.family.title(), []).append("")
        else:
            groups.setdefault(c.tier, []).append(_ordinal(c.gen) if c.gen else "")
    parts = []
    for name, gens in groups.items():
        named = "/".join(dict.fromkeys(g for g in gens if g))
        parts += ([name] if "" in gens else []) + ([f"{name} {named}"] if named else [])
    # "Any (Apple MacBook Air)" says nothing the model doesn't (DEC-173): left out
    return ", ".join(parts + [u.lower() for u in unmapped if not clean(u).startswith("any")])


def requirement_line(r: Requirement) -> str:
    brands = "/".join(BRANDS.get(b, b.title()) for b in sorted(r.brands, key=lambda b: list(BRANDS).index(b) if b in BRANDS else 99))
    models = "/".join(m.strip() for m in r.model_text.replace("\n", ",").split(",") if m.strip())
    words = [w for w in ("desktop" if r.device == "desktop" else "", brands, models, _cpus(r.processors, r.unmapped)) if w]
    return _one_line(" ".join(words) + (f" {r.qty:g} pcs" if r.qty else ""))


def summary(lines: list[tuple[str, str]], max_lines: int, max_chars: int) -> tuple[str, list[str], int]:
    """(one-line summary, the requirement ids it names, how many it leaves out). Lines that don't fit are left
    out ("+N more") and later shorter ones still tried; a single line too long on its own is shortened."""
    room = max_chars - len(" | +99 more, reply LIST")
    shown: list[tuple[str, str]] = []
    for req_id, line in lines:
        if len(shown) >= max_lines:
            break
        if not shown and len(line) > room:
            line = line[: room - 1].rstrip() + "…"
        if len(" | ".join(t for _, t in [*shown, (req_id, line)])) <= room:
            shown.append((req_id, line))
    more = len(lines) - len(shown)
    text = " | ".join(t for _, t in shown) + (f" | +{more} more, reply LIST" if more else "")
    return text, [i for i, _ in shown], more


def greeting(now: datetime) -> str:
    """The time of day's greeting for the midday messages (DEC-096): good morning, good afternoon, good evening."""
    return "good morning" if now.hour < 12 else "good afternoon" if now.hour < 16 else "good evening"


def _words(text: str) -> str:
    return " ".join(text.lower().replace(".", " ").replace("!", " ").split())


def _local(text: str) -> datetime:
    t = datetime.fromisoformat(text)
    return (t if t.tzinfo else t.replace(tzinfo=IST)).astimezone(IST)


# --- relevant only (DEC-163): what memory heard a trader doesn't deal in, or doesn't have this week ---------------

UNDER_WAY = (OPEN, WINNING_PENDING, ESCALATED, HUMAN)  # DEC-163: an offer still under way holds the list
GROUP_WORDS = {"laptop": "laptop", "laptops": "laptop", "notebook": "laptop", "notebooks": "laptop",
               "desktop": "desktop", "desktops": "desktop", "mac": "mac", "macs": "mac", "macbook": "mac",
               "macbooks": "mac", "chromebook": "chromebook", "chromebooks": "chromebook", "aio": "aio", "aios": "aio",
               "all in one": "aio", "all-in-one": "aio"}
FILLER = {"gen", "generation", "series", "model", "models", "stock", "ka", "ki", "ke", "wala", "wale", "intel", "core",
          "processor", "processors"}
_INTEL_TIER = re.compile(r"\b(?:core\s*)?i\s?([3579])\b")
_RYZEN_TIER = re.compile(r"\bryzen\s*([3579])\b")
_GENERATION = re.compile(r"\b(\d{1,2})\s*(?:st|nd|rd|th)\b|\b(\d{1,2})\s*gen\b")


def named(subject: str) -> dict | None:
    """What a trader's words name, as memory kept them ("7th gen", "5420", "HP 840 G5", "mac", "dell i5 8th"): an item
    group, brands, a processor (family, tier, generation), a model. None when a word in it isn't understood: such a
    fact never leaves a line out."""
    s, n = f" {clean(subject)} ", {}
    for words, group in sorted(GROUP_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(words)}\b", s):
            n["group"], s = group, re.sub(rf"\b{re.escape(words)}\b", " ", s)
            break
    if brands := frozenset(b for b in BRANDS if re.search(rf"\b{b}\b", s)):
        n["brands"], s = brands, re.sub(r"\b(?:" + "|".join(brands) + r")\b", " ", s)
    if m := _RYZEN_TIER.search(s) or _INTEL_TIER.search(s):
        n.update(family="ryzen" if m.re is _RYZEN_TIER else "intel", tier=m[1] if m.re is _RYZEN_TIER else f"i{m[1]}")
        s = s[:m.start()] + " " + s[m.end():]
    if m := _GENERATION.search(s):
        n["gen"] = int(m[1] or m[2])
        n.setdefault("family", "intel")
        s = s[:m.start()] + " " + s[m.end():]
    rest = [w for w in re.split(r"[\s,&+]+", s) if w and w not in FILLER]
    if any(ch.isdigit() for w in rest for ch in w):
        n["model"] = model_key(" ".join(rest))
    elif rest:
        return None
    return n or None


def covers(n: dict, r: Requirement) -> bool:
    """Does what a trader named cover all of a requirement? Each part they named must: the item group; the brands
    (all the requirement's among them); the processor (all the requirement's, none unread); the model (its only one)."""
    checks = []
    if "group" in n:
        checks.append(r.group == n["group"])
    if "brands" in n:
        checks.append(bool(r.brands) and r.brands <= n["brands"])
    if "family" in n:
        checks.append(bool(r.processors) and not r.unmapped and all(
            c.family == n["family"] and n.get("tier", c.tier) == c.tier and n.get("gen", c.gen) == c.gen
            for c in r.processors))
    if "model" in n:
        checks.append(bool(r.models) and r.models == {n["model"]})
    return bool(checks) and all(checks)


def left_out(r: Requirement, facts: list[dict]) -> bool:
    """DEC-163: memory heard the trader doesn't deal in it (not_in it; only other brands or groups) or has none of it
    this week (stock none: kept 7 days)."""
    only = [n for f in facts if (f["kind"], f["value"]) == ("deals", "only") and (n := named(f["subject"]))]
    brands = frozenset().union(*(n["brands"] for n in only if "brands" in n))
    groups = {n["group"] for n in only if "group" in n}
    if brands and r.brands and not r.brands & brands or groups and r.group not in groups:
        return True
    return any(covers(n, r) for f in facts if (f["kind"], f["value"]) in {("deals", "not_in"), ("stock", "none")}
               and (n := named(f["subject"])))


class Pushes:
    def __init__(self, s: Settings, store: Store, channel: Channel, talk: Conversation) -> None:
        self.s, self.store, self.ch, self.talk = s, store, channel, talk
        self.p = s.pushes
        self.counts: dict[str, int] = {}

    def _count(self, what: str) -> None:
        self.counts[what] = self.counts.get(what, 0) + 1

    # --- what and to whom ---------------------------------------------------------------------------------

    def lines(self, demand: Demand) -> list[tuple[str, str]]:
        brands = {b.lower() for b in self.p.get("brands") or []}
        return [(r.req_id, requirement_line(r)) for r in demand.active if not brands or r.brands & brands]

    def _wanted(self, demand: Demand) -> list[Requirement]:
        brands = {b.lower() for b in self.p.get("brands") or []}
        return [r for r in demand.active if not brands or r.brands & brands]

    def groups(self, trader: dict) -> set[str]:
        """DEC-096: the item groups a trader deals in (the Traders tab's ticks); none ticked: every group, so nobody
        is left out while NJT fills them in (pushes.untagged_get_all)."""
        ticked = {g for g in ITEM_GROUPS if guardrails._yes(trader.get(g))}
        return ticked or (set(ITEM_GROUPS) if self.p.get("untagged_get_all", True) else set())

    @staticmethod
    def _chat(trader: dict) -> str:
        """DEC-125: the chat a row's messages go to: a Trader Groups row's group, a Traders row's number."""
        group = str(trader.get("group_id") or "").strip()
        return f"{guardrails.GROUP}{group}" if group else guardrails.person_number(trader.get("phone"))  # DEC-252

    @staticmethod
    def _to(chat: str) -> str:
        return guardrails.address(chat)

    def _template(self, kind: str, chat: str) -> str:
        """The template for a message kind; a group's from groups.templates when set there (DEC-125: the groups
        number's own templates), else the same name."""
        own = (self.s.groups or {}).get("templates") or {} if chat.startswith(guardrails.GROUP) else {}
        return own.get(kind) or self.p["templates"][kind]

    def _list_prefix(self, chat: str) -> str | None:
        """The numbered list's templates for this chat: a group's text-only ones (groups.list_template, DEC-146), a
        trader's (pushes.list_template, DEC-142); None: the one-line templates."""
        return ((self.s.groups or {}).get("list_template") if chat.startswith(guardrails.GROUP)
                else self.p.get("list_template"))

    def _free_text(self, chat: str, now: datetime) -> bool:
        """A chat whose 24-hour window is open gets the message as plain text, with no template to pay for: a group
        (DEC-125, groups.push_free_form_in_window), a trader who wrote (DEC-142, pushes.free_form_in_window)."""
        group = chat.startswith(guardrails.GROUP)
        if not ((self.s.groups or {}).get("push_free_form_in_window", True) if group else self.p.get("free_form_in_window")):
            return False
        last = self.store.last_window_at(chat)  # any member's message, a buyer's too (DEC-129)
        return bool(last) and now - datetime.fromisoformat(last) < timedelta(hours=self.s.conversation["window_hours"])

    def _sent_today(self, phone: str, now: datetime) -> set[str]:
        """The requirement lines this trader got today (India time)."""
        start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        rows = self.store.pushes("chat_id = ? AND created_at >= ? AND status IN ('sent', 'sending', 'unconfirmed')",
                                 (phone, start))
        return {line for row in rows for line in row["lines"]}

    def _last_shown(self, phone: str) -> dict[str, str]:
        """Each requirement line this trader was shown, with when it last went (lines, not row ids: rows shift)."""
        rows = self.store.pushes("chat_id = ? AND status IN ('sent', 'sending', 'unconfirmed')", (phone,))
        return {line: row["created_at"] for row in rows for line in row["lines"]}  # oldest first: the latest wins

    def _order(self, mine: list[Requirement], phone: str) -> list[Requirement]:
        """DEC-173 (27 Nov; NJT's feedback: a MacBook Air requirement never reached anyone, as every list carried the
        same first 7 rows): High Priority and P1 rows first, in the tab's order; then the rest by when this trader
        last saw each (never first, then longest ago), P2 before P3 before unranked, then the tab's order. So the
        lines a list can't hold come round in the next lists."""
        shown = self._last_shown(phone)
        first = [r for r in mine if r.priority or r.rank == 1]
        rest = sorted((r for r in mine if r not in first),
                      key=lambda r: (shown.get(requirement_line(r), ""), r.rank or 99))
        return first + rest

    def _facts(self, chat: str, now: datetime) -> list[dict]:
        """What memory holds about the chat's trader (nothing while memory is off)."""
        return self.store.memory_facts(memory.trader_key(chat, self.talk.group_rows, self.store), now.isoformat())

    def for_trader(self, wanted: list[Requirement], trader: dict, kind: str, now: datetime) -> list[tuple[str, str]]:
        """DEC-096: (requirement id, line) for one trader: the requirements of the groups they deal in, High Priority
        first and marked (Urgent); for the midday messages ("new"), only those not sent to them today, or only the urgent
        ones with pushes.new_only_priority. DEC-163: less what memory heard they don't deal in or don't have this
        week; none to a trader who has left the business."""
        facts = self._facts(self._chat(trader), now)
        if any((f["kind"], f["subject"]) == ("deals", "left_business") for f in facts):
            self._count("no list: the trader has left the business (memory)")
            return []
        groups = self.groups(trader)
        mine = [r for r in wanted if r.group in groups]
        kept = [r for r in mine if not left_out(r, facts)]
        if len(kept) < len(mine):
            self._count("requirement lines left out: not dealt in, or none this week (memory)")
        mine = self._order(kept, self._chat(trader)) if self.p.get("rotate", True) else sorted(kept, key=lambda r: not r.priority)
        if kind == "new":
            seen = self._sent_today(self._chat(trader), now)
            mine = [r for r in mine if requirement_line(r) not in seen]
            if self.p.get("new_only_priority"):
                mine = [r for r in mine if r.priority]
        return [(r.req_id, ("(Urgent) " if r.priority else "") + requirement_line(r)) for r in mine]

    def scheduled(self, demand: Demand | None, now: datetime) -> None:
        """DEC-163: each trader's list on its day and at their hour (the module's note). Runs once an hour, at the
        hour's first pass; an hour the agent was off isn't made up (its traders are still due the next day)."""
        every = int(self.p.get("every_days") or 0)
        if not self.p.get("enabled") or not every or demand is None:
            return
        local = now.astimezone(IST)
        if self._send_hour(local.hour) != local.hour:  # quiet hours: no trader's hour
            return
        if not self.store.claim_push_run(f"lists {local:%Y-%m-%d %H}:00", now.isoformat()):
            return
        if off := holidays.off_day(self.s, local.date()):  # DEC-158: traders don't answer then
            if local.hour == int(self.p.get("default_hour", 10)):
                self._count(f"requirement messages: none today ({off}, DEC-158)")
            return
        today, last = local.date(), self._last_lists()
        start, hours = self._round_start(today, last, every), self._their_hours(local)
        due = {}
        for key, trader in self.talk.traders.items():
            chat = self._chat(trader)
            if self._send_hour(hours.get(chat)) != local.hour or not self._due(chat, today, last, start, every):
                continue
            if (until := self.store.takeover_until(chat)) and datetime.fromisoformat(until) > now:
                self._count("requirement message held: a buyer has this chat")  # buyer_has_it, or a buyer's reply
                continue
            if self._in_deal(chat, now):  # one deal at a time
                self._count("requirement message held: an offer under way (DEC-163)")
                continue
            due[key] = trader
        if due and (traders := self.recipients(now, due)):
            made = self.push(demand, now, dry_run=False, traders=traders)
            self._count(f"requirement messages at {local:%H}:00: {len(made)}")

    def _send_hour(self, hour: int | None) -> int:
        """A trader's hour (pushes.default_hour until theirs is known), moved out of pushes.quiet_hours to their end."""
        hour = int(self.p.get("default_hour", 10)) if hour is None else hour
        quiet = self.p.get("quiet_hours")
        if quiet and memory._in_quiet(datetime.combine(date.today(), time(hour)), quiet):
            end = time.fromisoformat(quiet[1])
            return end.hour + (1 if end.minute else 0)
        return hour

    def _their_hours(self, local: datetime) -> dict[str, int]:
        """DEC-163, at their time: each chat's hour (India time) the trader wrote in on the most days, once they have
        written on pushes.their_time_min_days days within their_time_days (a tie: the earlier hour)."""
        since = local - timedelta(days=int(self.p.get("their_time_days", 30)))
        seen: dict[str, dict[int, set[date]]] = {}
        for chat, at in self.store.inbound_times(since.isoformat()):
            t = _local(at)
            seen.setdefault(chat, {}).setdefault(t.hour, set()).add(t.date())
        least = int(self.p.get("their_time_min_days", 3))
        return {chat: min(hours, key=lambda h: (-len(hours[h]), h)) for chat, hours in seen.items()
                if len(set().union(*hours.values())) >= least}

    def _last_lists(self) -> dict[str, date]:
        """The day (India time) each chat last got the requirement list: a requirement message, or the list asked for."""
        sent = [(p["chat_id"], p["sent_at"] or p["created_at"])
                for p in self.store.pushes("status IN ('sent', 'sending', 'unconfirmed')")]
        sent += [(r["chat_id"], r.get("sent_at") or r["created_at"])
                 for r in self.store.outgoing(("sent", "sending", "unconfirmed")) if r["action"] == "requirement_list"]
        out: dict[str, date] = {}
        for chat, at in sent:
            day = _local(at).date()
            out[chat] = max(out.get(chat, day), day)
        return out

    def _round_start(self, today: date, last: dict[str, date], every: int) -> date:
        """The day the current round began. After a pause (no list to anyone for more than every_days days, the last
        round over), today: the first lists spread over every_days days instead of all going at once."""
        begun = self.store.push_run("lists round")
        begun = date.fromisoformat(begun[:10]) if begun else None
        newest = max(last.values(), default=None)
        if begun is None or ((newest is None or (today - newest).days > every) and (today - begun).days >= every):
            self.store.set_push_run("lists round", today.isoformat())
            return today
        return begun

    @staticmethod
    def _due(chat: str, today: date, last: dict[str, date], start: date, every: int) -> bool:
        """every_days since the chat's last list, and its day in the round come (from its number: spread evenly)."""
        phase = int(hashlib.sha1(chat.encode()).hexdigest(), 16) % every
        got = last.get(chat)
        return today >= start + timedelta(days=phase) and (got is None or (today - got).days >= every)

    def _in_deal(self, chat: str, now: datetime) -> bool:
        """DEC-163, one deal at a time: an offer of theirs still under way (open, Winning awaiting NJT, or with a
        person) with a message about it, theirs, ours or a buyer's, within pushes.deal_hold_hours."""
        offers = self.store.offers(chat, UNDER_WAY)
        if not offers:
            return False
        since = now - timedelta(hours=float(self.p.get("deal_hold_hours", 48)))
        times = [t for o in offers for t in (o["record"].get("sent_at"), o["state"].get("since")) if t]
        times += [m.sent_at.isoformat() for m in self.store.chat_messages(chat, now, 30) if m.direction == "echo"]
        return any(_local(t) >= since for t in times)

    def _opted_out(self, phone: str, trader: dict) -> bool:
        """Sent STOP, and NJT hasn't ticked opted_in again since (with a later opted_in_at)."""
        at = self.store.opted_out().get(phone)
        return bool(at) and not (guardrails._yes(trader.get("opted_in")) and (trader.get("opted_in_at") or "") > at[:10])

    def recipients(self, now: datetime, among: dict[str, dict] | None = None) -> list[dict]:
        """Traders (all, or `among`) who may get a template now; why the others can't is counted."""
        out = []
        stopped = {u["phone"] for u in self.store.unsynced_trader_updates()  # DEC-155: unticked, not on the tab yet
                   if u["fields"].get("opted_in") is False}
        for phone, trader in (self.talk.traders if among is None else among).items():
            problems = guardrails.recipient_problems(self._to(phone), self.talk._context(phone, now))
            if self._opted_out(phone, trader) or phone in stopped or not guardrails._yes(trader.get("opted_in")):
                problems.append("not opted in")
            if problems:
                self._count(f"not pushed: {problems[0]}")
            else:
                out.append(trader)
        return out

    def reached(self, now: datetime) -> set[str]:
        """The traders sent a template in the last 24 hours."""
        return set(self.store.template_recipients_since((now - timedelta(hours=24)).isoformat()))

    def room(self, now: datetime) -> int:
        """How many more different traders may get a template now (pushes.daily_cap): Meta's messaging limit counts
        different people in a rolling 24 hours, so another message to a trader reached already uses none (DEC-101)."""
        return max(0, self.p["daily_cap"] - len(self.reached(now)))

    # --- sending ----------------------------------------------------------------------------------------

    def push(self, demand: Demand, now: datetime, dry_run: bool, kind: str = "daily",
             traders: list[dict] | None = None) -> list[dict]:
        """One requirement message per recipient (every one, or `traders`, the ones due: DEC-163) (DEC-096): "daily",
        the list; "new", what they haven't had today or what is urgent; each with only the item groups they deal in.
        Sent (unless dry_run), and returned with its status; a trader with nothing to get gets nothing."""
        if not dry_run and not self.p.get("enabled"):
            raise SystemExit("pushes.enabled is false: nothing is sent")
        wanted = self._wanted(demand)
        if not wanted:
            self._count("no open requirements")
            return []
        reached, made = self.reached(now), []
        room = max(0, self.p["daily_cap"] - len(reached))
        last = self.store.template_recipients_since()
        # when there is room, traders never reached come first, then the longest ago (DEC-101). With more traders
        # than the cap and messages every day, the same traders stay in the rolling 24 hours: the cap must be set
        # above the trader count (NJT's Meta tier), not used to share messages out
        for trader in sorted(self.recipients(now) if traders is None else traders, key=lambda t: last.get(self._chat(t), "")):
            phone = self._chat(trader)
            if phone not in reached and room < 1:
                self._count("left for later: daily cap")
                continue
            lines = self.for_trader(wanted, trader, kind, now)
            if not lines:
                self._count(f"{kind}: nothing for this trader")
                continue
            text, ids, more = summary(lines, self.p["max_requirements_per_push"], self.p["summary_max_chars"])
            use = FREE_TEXT if self._free_text(phone, now) else self._template(kind, phone)
            if use != FREE_TEXT and (prefix := self._list_prefix(phone)):
                ids = ids[: int(self.p.get("list_template_lines") or 7)]  # a template per length: at most its longest
                use = f"{prefix}_{len(ids)}"  # DEC-142, DEC-146: one numbered line each
                more = len(lines) - len(ids)
            shown = [line for req_id, line in lines if req_id in ids]  # as sent: (Urgent) marked
            plain_lines = {r.req_id: requirement_line(r) for r in wanted}
            models = [r.model_text for r in wanted if r.req_id in ids]
            category = (self.p.get("categories") or {}).get(use)
            row = {"push_id": f"push-{phone}-{now:%Y%m%d%H%M%S}", "chat_id": phone,
                   "trader": _one_line(trader.get("name") or trader.get("trader") or trader.get("group_name")),
                   "req_ids": ids, "lines": [plain_lines[i] for i in ids], "summary": text, "more": more, "template": use,
                   "shown": shown,
                   "category": category, "cost_inr": (self.p.get("rates_inr") or {}).get(category),
                   "kind": kind,
                   "greeting": greeting(now), "label_numbers": sorted(guardrails.label_numbers(models)),
                   "status": "dry_run", "created_at": now.isoformat()}
            if not dry_run:
                self.store.add_push({**row, "status": "waiting"})
                self._send(row, "status", ("waiting",), use, now)
                row["status"] = self.store.pushes("push_id = ?", (row["push_id"],))[0]["status"]
            if phone not in reached and use != FREE_TEXT:  # plain text in the window isn't a template: no room used
                room -= 1
                reached.add(phone)
            made.append(row)
        return made

    def _send(self, row: dict, column: str, from_states: tuple, template: str, now: datetime) -> bool:
        """A template through the guardrails, under its own id (the push id, "-f" for the follow-up); to a group in its
        window (template FREE_TEXT), the same words as plain text."""
        name = self.p.get("greet_as") or row["trader"] or "there"  # "Sir" for everyone: saved names carry notes
        follow = column != "status"
        new = row.get("kind") == "new" or row.get("template") == self.p["templates"].get("new")
        plain = template == FREE_TEXT
        hello = row.get("greeting") or greeting(datetime.fromisoformat(row["created_at"]))
        prefix = self._list_prefix(row["chat_id"])
        numbered = not follow and (plain or bool(prefix) and template.startswith(f"{prefix}_"))  # DEC-142
        shown = row.get("shown") or row["summary"].split(" | +")[0].split(" | ")
        group = row["chat_id"].startswith(guardrails.GROUP)  # a group's own wording (DEC-146)
        preview = (replies.list_push(name, hello, shown, group) if numbered else
                   (replies.FOLLOW_UP_PREVIEW if follow else replies.NEW_PREVIEW if new else replies.PUSH_PREVIEW).format(
                       name=name, summary=row["summary"], greeting=hello))
        context = self.talk._context(row["chat_id"], now)
        context.label_numbers = set(row.get("label_numbers") or [])
        action = "requirement_follow_up" if follow else "requirement_push"
        problems = guardrails.problems(guardrails.Outgoing(self._to(row["chat_id"]), preview, action, template=not plain),
                                       context)
        if problems:
            self.store.update_push(row["push_id"], **{column: "blocked", "detail": "; ".join(problems)[:500]})
            self._count(f"{action} blocked")
            return False
        if not self.store.claim_push(row["push_id"], column, from_states):
            return False
        try:
            placeholders = ([name, hello, *shown] if numbered else
                            [name, hello, row["summary"]] if new and not follow else [name, row["summary"]])
            client_id = row["push_id"] + ("-f" if follow else "")
            provider_id = (self.ch.send_text(self._to(row["chat_id"]), preview, client_id=client_id) if plain else
                           self.ch.send_template(self._to(row["chat_id"]), template, self.p["language"], placeholders,
                                                 client_id=client_id))
        except Exception as e:
            unknown = not hasattr(e, "response")  # no answer: it may have gone; a delivery report may settle it
            self.store.update_push(row["push_id"], **{column: "unconfirmed" if unknown else "failed",
                                                      "detail": f"{type(e).__name__}: {e}"[:300]})
            self._count(f"{action} {'unconfirmed' if unknown else 'failed'}")
            return False
        self._sent(row, column, provider_id, preview, now)
        return True

    def _sent(self, row: dict, column: str, provider_id: str, preview: str, now: datetime) -> None:
        follow = column != "status"
        fields = {column: "sent", ("follow_up_at" if follow else "sent_at"): now.isoformat(), "detail": None}
        if follow:
            category = (self.p.get("categories") or {}).get(self.p["templates"]["requirement_follow_up"])
            fields.update(follow_up_category=category, follow_up_cost_inr=(self.p.get("rates_inr") or {}).get(category))
        else:
            fields["provider_message_id"] = provider_id
        self.store.update_push(row["push_id"], **fields)
        self.store.add_message(Message(message_id=provider_id, source="live", chat_id=row["chat_id"], chat_name=guardrails.address(row["chat_id"]),
                                       sender="NJT agent", sender_role="agent", direction="outbound", sent_at=now,
                                       text=preview, msg_type="text"))
        self._count(f"{'requirement_follow_up' if follow else 'requirement_push'} sent")

    def follow_ups(self, now: datetime) -> None:
        """One follow-up per push, pushes.follow_up_after_hours later, if the trader hasn't written since. The
        job calls this only after reading the sheet, so a missing kill switch or Traders tab never uses one up."""
        if not self.p.get("enabled") or self.p.get("max_follow_ups", 1) < 1:
            return
        for row in self.store.pushes("status = 'sending' OR follow_up = 'sending'"):  # a run stopped mid-send
            column = "status" if row["status"] == "sending" else "follow_up"
            self.store.update_push(row["push_id"], **{column: "unconfirmed", "detail": "a run stopped while sending"})
        due = (now - timedelta(hours=self.p["follow_up_after_hours"])).isoformat()
        for row in self.store.pushes("status = 'sent' AND follow_up IS NULL AND replied_at IS NULL AND sent_at <= ?", (due,)):
            last = self.store.last_inbound_at(row["chat_id"])
            if last and last > row["sent_at"]:
                continue  # they wrote since: no follow-up
            trader = self.talk.traders.get(row["chat_id"]) or {}
            if self._opted_out(row["chat_id"], trader):
                continue
            if row["chat_id"] not in self.reached(now) and self.room(now) < 1:
                self._count("follow-ups left for later: daily cap")
                return
            self._send(row, "follow_up", (None,), self._template("requirement_follow_up", row["chat_id"]), now)

    def on_status(self, message_id: str, status: str, now: datetime) -> None:
        """A delivery report on a push or follow-up (by WhatsApp's id or our own client id)."""
        for row in self.store.pushes("provider_message_id = ? OR push_id = ? OR push_id || '-f' = ?",
                                     (message_id, message_id, message_id)):
            follow = message_id.endswith("-f")
            column = "follow_up" if follow else "status"
            if row[column] == "unconfirmed" and status in ("pending", "delivered", "seen"):
                self._sent(row, column, message_id, "(template, confirmed by a delivery report)", now)
            if not follow:
                undelivered = status in ("undeliverable", "rejected", "expired")
                rank = {"delivered": 1, "seen": 2}
                if undelivered or rank.get(status, 0) > rank.get(row["delivery"] or "", 0):
                    self.store.update_push(row["push_id"], delivery="undelivered" if undelivered else status)

    # --- replies ------------------------------------------------------------------------------------------

    def on_message(self, m: Message, records: list[dict], demand: Demand | None, now: datetime) -> list[dict]:
        """A trader's message: STOP, LIST, or a reply to a push. Returns the records, matched to the push."""
        words = _words(m.text)
        summaries = [a.get("summary") or "" for r in records for a in r.get("asks") or [] if a.get("kind") == "other"]
        if (words in {_words(w) for w in self.p["stop_words"]} or replies.OPT_OUT_ASKED.search(m.text or "")  # DEC-150
                or any(replies.OPT_OUT_SUMMARY.search(x) for x in summaries)):  # DEC-179: the reading's own words too
            self._stop(m, now)  # the confirmation only: not read as a question too, nor greeted (DEC-136)
            return [{**r, "asks": []} if r.get("asks") else r for r in records]
        push = self.push_for(m)
        listed = words in {_words(w) for w in self.p.get("list_words") or []}  # "LIST": always
        in_words = any(a.get("kind") in LIST_ASKS for r in records for a in r.get("asks") or [])  # "koi requirement?" (DEC-046)
        asked = demand is not None and (listed or in_words and not self._list_sent_lately(m.chat_id, now))
        if not push:
            if asked:
                self._full_list(m.chat_id, demand, now)
            return records
        if push["status"] == "unconfirmed":  # a reply: it went
            self.store.update_push(push["push_id"], status="sent", sent_at=push["sent_at"] or push["created_at"])
        first = not push["replied_at"]
        if first:
            self.store.update_push(push["push_id"], replied_at=m.sent_at.isoformat())
            self._count("push replies")
        auto = bool(self.p.get("full_list_on_reply")) and first and push["more"]  # DEC-127: off, the list waits to be asked
        if demand and (asked or auto) and not push["list_sent_at"] or asked:
            if self._full_list(m.chat_id, demand, now):
                self.store.update_push(push["push_id"], list_sent_at=now.isoformat())
        return self.matched(push, records, demand)

    def push_for(self, m: Message) -> dict | None:
        """The push this message answers: the chat's latest, sent before it, within the window after it (or its
        follow-up). Reads only."""
        window = timedelta(hours=self.s.conversation["window_hours"])
        return next((p for p in reversed(self.store.pushes("chat_id = ? AND status IN ('sent', 'unconfirmed')", (m.chat_id,)))
                     if (p["sent_at"] or p["created_at"]) <= m.sent_at.isoformat()
                     and m.sent_at - datetime.fromisoformat(max(p["sent_at"] or p["created_at"], p["follow_up_at"] or "")) <= window),
                    None)

    def matched(self, push: dict, records: list[dict], demand: Demand | None) -> list[dict]:
        """The records' offer items marked with the push, and matched to the pushed requirements first. Reads only."""
        rows = {r.req_id: requirement_line(r) for r in demand.active} if demand else {}
        out = []
        for r in records:
            if r.get("item_index") is None:
                out.append(r)
                continue
            r = {**r, "push_id": push["push_id"]}
            # the rows it fits whose line was in the push (row numbers shift when NJT edits the tab; the line doesn't)
            hits = [i for i in (r.get("requirement_ids") or "").split(", ") if i and rows.get(i) in push["lines"]]
            if hits:
                r.update(requirement_ref=demand.ref(hits), requirements=demand.describe(hits), requirement_ids=", ".join(hits),
                         flags=", ".join(filter(None, [r.get("flags"), "matched_pushed_requirement"])))
                # DEC-192 (24 Nov: a trader priced our list line by line and was asked "Laptop or desktop? Which brand?"):
                # what our own line says of the item, for what the trader left out (the conversation lays it over)
                reqs = [q for q in demand.active if q.req_id in hits]
                devices = {q.device for q in reqs if q.device}
                brands = {b for q in reqs for b in q.brands if b not in ("any", "")}
                hint = {**({"device_type": next(iter(devices))} if len(devices) == 1 else {}),
                        **({"brand": next(iter(brands)).title()} if len(brands) == 1 else {})}
                if hint:
                    r["from_requirement"] = hint
            out.append(r)
        return out

    def _list_sent_lately(self, chat: str, now: datetime) -> bool:
        """The full list went to this chat within pushes.list_resend_hours: a question in words doesn't resend it."""
        since = (now - timedelta(hours=self.p.get("list_resend_hours", 24))).isoformat()
        return any(r["action"] == "requirement_list" and r["created_at"] >= since and r["status"] not in ("cancelled", "expired")
                   for r in self.store.outgoing(EVERY_SEND, chat))

    def _full_list(self, chat: str, demand: Demand, now: datetime) -> bool:
        lines, total, lang = [], 0, self.talk.lang(chat, now)  # in the trader's language (DEC-056)
        for _, line in self.lines(demand):
            if total + len(line) > LIST_MAX_CHARS:
                lines.append(f"{'aur' if lang == 'hi' else 'and'} {len(self.lines(demand)) - len(lines)} more")
                break
            lines.append(line)
            total += len(line) + 3
        return bool(lines) and self.talk._out(chat, [], "requirement_list", None, replies.requirement_list(lines, lang), now,
                                              label_models=[r.model_text for r in demand.active], defer=True)

    def _stop(self, m: Message, now: datetime) -> None:
        new = self.store.add_opt_out(m.chat_id, now.isoformat())
        trader = self.talk.traders.get(m.chat_id)
        if trader:
            trader["opted_in"] = "FALSE"  # this run, before the Traders tab is updated
        if new:  # one confirmation, not one per STOP (spec §12)
            self._count("opted out")
            self.talk._out(m.chat_id, [], "opt_out_confirmation", None, replies.OPT_OUT[self.talk.lang(m.chat_id, now)], now,
                           defer=True, reply_to=m.message_id)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    from purchase_agent.config import ROOT, get_secrets, get_settings
    from purchase_agent.jobs import IST, channel, output_sheet, read_sheet, sync_sheet
    from purchase_agent.njt import sources

    ap = argparse.ArgumentParser(description="Push NJT's open requirements to opted-in traders (spec §12).")
    how = ap.add_mutually_exclusive_group(required=True)
    how.add_argument("--dry-run", action="store_true", help="print what would go, to whom; send nothing")
    how.add_argument("--send", action="store_true", help="send (needs pushes.enabled; NJT only)")
    ap.add_argument("--kind", choices=KINDS, default="daily", help="daily: the morning list; new: what's new or urgent today")
    ap.add_argument("--demand", type=Path, help="requirements from this file instead of NJT's live To Purchase (testing)")
    args = ap.parse_args()
    s = get_settings()
    capture.start(s)  # what this command does goes into the data capture too (capture.enabled)
    synthetic = ROOT / "eval" / "synthetic"
    if s.channel["provider"] == "fake" and not (args.demand and synthetic in args.demand.resolve().parents):
        raise SystemExit("on the fake, push invented requirements only: --demand eval/synthetic/to_purchase.csv (Hard rule 5)")
    if args.send and not s.pushes.get("enabled"):
        raise SystemExit("pushes.enabled is false: nothing is sent")
    store = Store(ROOT / s.channel["webhook_db"])
    talk = Conversation(s, store, channel(s))
    sheet = output_sheet(s)
    if not sheet:
        raise SystemExit("the Traders tab is needed: set outputs.google_sheet_id")
    read_sheet(sheet, talk)
    for note in sources.refresh(s):
        print(note)
    demand = Demand.load(args.demand or sources.demand_path(s), s.demand)
    pushes = Pushes(s, store, talk.ch, talk)
    now = datetime.now(IST)
    text, ids, more = summary(pushes.lines(demand), s.pushes["max_requirements_per_push"], s.pushes["summary_max_chars"])
    print(f"summary ({len(ids)} requirements shown, {more} left out; no prices):\n  {text or '(no open requirements)'}")
    on = get_secrets().agent_sending_enabled and talk.sending_enabled
    print(f"kill switch: sending {'on' if on else 'OFF'}; new traders who may still get a template (24 h): {pushes.room(now)}")
    rows = pushes.push(demand, now, dry_run=args.dry_run, kind=args.kind)
    sent = [r for r in rows if r["status"] == "sent"]
    print(f"Traders tab: {len(talk.traders)} traders; " + (f"would go to {len(rows)}" if args.dry_run else f"sent to {len(sent)} of {len(rows)}"))
    for i, row in enumerate(rows, start=1):
        print(f"  trader {i} (…{row['chat_id'][-4:]}): {row['template']} {'' if args.dry_run else row['status']} | {row['summary']}")
    for why, n in pushes.counts.items():
        print(f"  {why}: {n}")
    if not args.dry_run:
        sync_sheet(s, store, sheet, sources.warnings(s))


if __name__ == "__main__":
    main()
