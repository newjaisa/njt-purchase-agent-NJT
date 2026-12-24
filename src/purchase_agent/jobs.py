"""Timer jobs for the live path (spec §10, §11; milestones B1, B2): the timer runs this every minute.

    uv run python -m purchase_agent.jobs --once [--no-sheet]

Each run:
1. new webhook events, item by item: keep the messages, download inbound files, run each trader message
   through the same pipeline as exports, and file its offers in their threads (njt/conversation.py); an echo
   hands its chat to the buyer. Each event's records are saved before it counts as done. The slow part, reading
   (the LLM; a list's pages), runs for several new messages at once (extraction.parallel_reads, DEC-059), each
   with only its own chat as context; everything else stays in order, one message at a time;
2. any inbound message still without a record gets one, and failed file downloads are tried again; with
   media.store gdrive, stored files are copied to the media folder and the records link the copies;
3. the sheet's Control tab (kill switch), Traders tab and Approve Replies (approvals) are read; approved drafts
   go out, blocked automatic sends are tried again, and each chat past its quiet window gets its next message;
4. every record and draft not yet in the sheet is written, and the Control row says when this ran and
   whether a new NJT file was refused (DEC-038).

Sheets' read quota (60 a minute for the service account; Google's limits page, 3 Sep 2026): a process that runs
pass after pass (purchase_agent.serve) keeps the spreadsheet open, reads the three tabs buyers fill in one request,
and rewrites the Control and Autonomy rows when they change or every SUMMARY_EVERY seconds (DEC-059).

Coverage (Hard rule 7): a trader message gets at least one record whatever fails, and so does a webhook item
that can't be read (needs_human, Escalations), an unreadable echo included while the echo's format is
unknown (DEC-039). Messages from njt_staff_numbers are offers forwarded from groups, tagged forwarded_by
(spec §11). Without the sheet (--no-sheet), nothing is sent: the Control tab's switch can't be read. In a trader's
group (DEC-125) who is who comes from its Trader Groups row (DEC-130), so a group's messages wait, kept as webhook
events, for a pass that read the sheet.
Prints counts, never message text (Hard rule 5).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from purchase_agent.config import ROOT, Settings, get_secrets, get_settings
from purchase_agent.core import capture, capture_ship, documents, media
from purchase_agent.core.channel import fake_meta
from purchase_agent.core.channel.base import Channel, GroupEvent, Skipped, Status, Unreadable
from purchase_agent.core.channel.meta_cloud import GROUP, MetaCloud, MetaNumbers
from purchase_agent.core.google_files import DriveFolder
from purchase_agent.core.llm import LLM
from purchase_agent.core.message import Message
from purchase_agent.core.sinks import GoogleSheet
from purchase_agent.core.store import Event, Store
from purchase_agent import watchdog
from purchase_agent.njt import erp_pricing, guardrails, holidays, memory, plain, po_tracking, profiles, replies, sources
from purchase_agent.njt.alerts import Alerts
from purchase_agent.njt.excess import Excess
from purchase_agent.njt.conversation import ACTIVE, EVERY_SEND, Conversation
from purchase_agent.njt import groups as trader_groups
from purchase_agent.njt.column_notes import COLUMN_NOTES
from purchase_agent.njt.decide import (AUTONOMY, CONTROL, ESCALATIONS, FAQ_COLUMNS, FAQ_TAB, WINNING, GROUP_UNLISTED, LOTS,
                                       NEEDS_REPLY, NOTES,
                                       PENDING_REPLIES, PUSHES, RENAMED, TABS, TRADER_DROPDOWNS, TRADER_GROUP_TICKS,
                                       TRADER_GROUPS, TRADER_GROUPS_TAB, TRADER_TICKS, TRADERS, channel_of, route)
from purchase_agent.njt.extract import (draft_reply, interpret, pick_faq, read_buyer_note, read_memory, read_note_facts,
                                       read_profile)
from purchase_agent.njt.demand import Demand
from purchase_agent.njt.pricing import PriceTemplate
from purchase_agent.njt.pushes import Pushes
from purchase_agent.pipeline import Pipeline, Record

IST = timezone(timedelta(hours=5, minutes=30))  # config timezone Asia/Kolkata: no daylight saving, no tz database needed
FAKE_IDS = "wamid.fake-"
UNLISTED_ACTION = ("from a group member on neither list of the group's row: add their number to the row "
                   "(trader_numbers or njt_members) and answer them yourself")  # DEC-130
UPLOAD_RETRY_SECONDS = 15 * 60  # DEC-127: a file whose copy to Drive failed is tried again this much later, not every pass
_UPLOAD_FAILED: dict[str, float] = {}  # file → when its copy last failed (monotonic), for the life of the process


def _keys(m: Message) -> set[str]:
    """How a group member can be listed on the Trader Groups row: their number's digits, Meta's business-scoped id."""
    return {k for k in (_digits(m.sender_phone), m.sender_id) if k}


def _upload_due(key: str) -> bool:
    at = _UPLOAD_FAILED.get(key)
    return at is None or time.monotonic() - at >= UPLOAD_RETRY_SECONDS
ASK_STATUS = {"needs_reply": "needs a reply", "buyer_replied": "a buyer replied"}  # the asks the Trader Questions tab shows  # message ids the fake makes up: the only ones the test sheet may hold in fake mode
KIND_BY_TYPE = {"application/pdf": "pdf", "text/csv": "spreadsheet", "application/vnd.ms-excel": "spreadsheet",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "spreadsheet"}
MIME_BY_EXTENSION = {ext: mime for mime, ext in media.EXTENSIONS.items()}
SNIFFED = {"pdf": "pdf", "xlsx": "spreadsheet", "xls": "spreadsheet", "csv": "spreadsheet"}  # a file sent without a usable type


_CHANNELS: dict[tuple, Channel] = {}  # one client per account for the process: its connection is reused (DEC-070)


def channel(s: Settings) -> Channel:
    """Meta's Cloud API (DEC-124, DEC-126): "meta", NJT's number; "fake", the local stand-in
    (core/channel/fake_meta.py) with an invented number and no token, so a test run can't reach NJT's account."""
    c = s.channel
    if c["provider"] not in ("fake", "meta"):
        raise SystemExit(f"channel.provider {c['provider']!r} isn't built (meta, or fake for development)")
    m = c.get("meta") or {}
    if c["provider"] == "fake":
        graph, number, token = c["fake_base_url"], fake_meta.PHONE_NUMBER_ID, "fake"
    else:
        secret = get_secrets().meta_access_token
        if not (secret and m.get("phone_number_id")):
            raise SystemExit("channel.provider is meta but META_ACCESS_TOKEN or channel.meta.phone_number_id isn't set")
        graph, number, token = m["graph_url"], str(m["phone_number_id"]), secret.get_secret_value()
    groups = str((getattr(s, "groups", None) or {}).get("phone_number_id") or "")  # DEC-129: the groups number
    key = (graph, m["api_version"], number, token, groups)
    if key not in _CHANNELS:
        dm = MetaCloud(graph, m["api_version"], number, token, IST)
        _CHANNELS[key] = MetaNumbers(dm, MetaCloud(graph, m["api_version"], groups, token, IST)) if groups else dm
    return _CHANNELS[key]


def _memory_args(background: str | None, standing: dict | None) -> dict:
    """What memory adds to a reading (nothing while it is off: the reader reads as before)."""
    return {**({"background": background} if background is not None else {}),
            **({"standing": standing} if standing else {})}


def _digits(number: str | None) -> str:
    return "".join(c for c in number or "" if c.isdigit())


def _with_flag(flags: str, flag: str) -> str:
    return ", ".join(dict.fromkeys([*filter(None, (f.strip() for f in flags.split(","))), flag]))


def _without_flag(flags: str, flag: str) -> str:
    return ", ".join(f for f in (x.strip() for x in flags.split(",")) if f and f != flag)


def _unreadable(event: Event, index: int) -> Message:
    """A stand-in message for a webhook item the adapter couldn't read, so it still gets a record."""
    return Message(message_id=f"event-{event.id}-{index}", source="live", chat_id="unknown", chat_name="unknown",
                   sender=None, sender_role="unknown", direction="inbound", sent_at=datetime.now(IST),
                   text="", msg_type="other")


class Jobs:
    def __init__(self, s: Settings, store: Store, ch: Channel, pipe: Pipeline | Callable[[], Pipeline],
                 drive: DriveFolder | None = None) -> None:
        self.s, self.store, self.ch, self._pipe = s, store, ch, pipe
        self.drive = drive  # media.store gdrive: stored files are copied to the media folder, and the sheet links those
        self.quotations = quotation_folder(s)  # DEC-091: each lot's quotation copied to NJ Quotations, when set
        self.talk = Conversation(s, store, ch)
        self.talk.drafter = lambda m, context: draft_reply(  # plain questions (DEC-046); with memory on, the card too
            self.pipe.llm, m, context, **({"background": bg} if (bg := self._background(m)) is not None else {}))
        self.talk.interpreter = lambda question, fields, said: interpret(self.pipe.llm, question, fields, said)  # DEC-076
        self.talk.note_reader = lambda text: read_buyer_note(self.pipe.llm, text).parsed  # buyer_has_it unticked (26 Nov)
        self.talk.faq_picker = self._pick_faq  # the FAQ tab (26 Nov): which row answers a question, if any
        self.talk.newer = lambda chat: chat in self._busy(count=False)  # right before each send (DEC-132)
        self.pushes = Pushes(s, store, ch, self.talk)
        self.talk.carry = self._carry  # an answer keeps what its offer already had (DEC-060)
        self.talk.requote = lambda m, lot, rows: self.pipe.requote(m, lot, rows)  # pictures of one list (DEC-225)
        self.talk.assume = self._assume  # details unanswered after the asks, assumed and priced (DEC-117)
        self.alerts = Alerts(s, store, ch)
        self.excess = Excess(s, store, ch, self.talk, lambda: self.pipe.llm, self._excess_records)  # EXI (19 Dec)
        self.now = datetime.now(IST)
        self.window = s.extraction.previous_messages_context
        self.staff = {_digits(n) for n in s.channel.get("njt_staff_numbers") or []}
        self.counts: Counter = Counter()
        self._read: dict[str, list[Record] | Exception] = {}  # this pass's messages read ahead, by message id
        self._approvals: list[dict] | Callable[[], list[dict]] = []  # the sheet's, or a wait for its read (DEC-070)
        self.took: dict[str, float] = {}  # seconds per step of this pass, for the log (DEC-069)

    @property
    def pipe(self) -> Pipeline:
        """Built on first use: loading the pricing sheets is only worth it when there are messages."""
        if not isinstance(self._pipe, Pipeline):
            started = time.monotonic()
            self._pipe = self._pipe()
            self.took["load NJT's files"] = time.monotonic() - started
        return self._pipe

    def run(self, now: datetime | None = None,
            approvals: list[dict] | Callable[[], list[dict]] | None = None) -> list[Record]:
        """One pass. `now` is the clock the conversation uses (the simulator moves it); without it, the clock is read
        again after reading the messages, so a quiet window that ended meanwhile lets the reply go in this pass
        (DEC-068). `approvals` may be a function that waits for the sheet's read: run_once reads the sheet while the
        messages are read, and everything after the reading waits for it (DEC-070)."""
        given, now = now, now or datetime.now(IST)
        self.now = now
        self._approvals = approvals or []
        mark = time.monotonic()
        records = self.process_events(now)
        for m in self.store.uncovered_inbound():  # coverage: a message kept by a run that died half-way
            if self._waits(m):
                continue  # a group's, with its Trader Groups row unread: the next pass that reads it (DEC-130)
            self.counts["recovered without a record"] += 1
            records += self._save(self._inbound(m))
        records += self.retry_media()
        self.took["reading"] = (time.monotonic() - mark - self.took.get("load NJT's files", 0)
                                - self.took.get("waiting for the sheet", 0))
        mark = time.monotonic()
        now = given or datetime.now(IST)
        self.talk.busy = self._busy()
        self.talk.drafts(self._sheet(), now)
        self.talk.buyer_holds(now)  # buyer_has_it ticked or unticked on the Traders tab (26 Nov), before anything goes
        self.talk.step(now)
        if self.talk.sheet_read:  # without the Traders tab and kill switch a follow-up would only be blocked, and used up
            self.pushes.follow_ups(now)
            self.pushes.scheduled(self.pipe.demand, now)  # DEC-163: each trader's list on its day, at their hour
        records += self._save([Record(**r) for r in self.talk.changed.values()])
        self.talk.changed.clear()
        if self.talk.sheet_read and self.talk.sending_enabled:  # memory: a trader's promise fallen due
            self._safely("promise reminders", self.talk.remind_promises, now)
        self._safely("memory", self._memory, now)  # after the replies: memory never holds a reply up
        self._safely("buyer notes", self._note_facts, now)  # DEC-217
        if self.talk.sheet_read:  # after everything this run escalated or drafted (DEC-049)
            self.alerts.tick(now, self.talk.sending_enabled)
        for counts in (self.talk.counts, self.pushes.counts, self.alerts.counts, self.excess.counts):
            self.counts.update(counts)
            counts.clear()
        self.took["replies"] = time.monotonic() - mark
        mark = time.monotonic()  # DEC-127: copies to Drive after the replies, so a slow or failing one never holds a trader up
        records += self.upload_media()
        records += self.upload_quotations()
        self.took["uploads"] = time.monotonic() - mark
        self._safely("erp sync", lambda: self._sync_erp_messages(records))
        return records

    def _sync_erp_messages(self, records: list[Record] | None = None) -> None:
        from purchase_agent.njt import erp_sync
        from purchase_agent.njt.decide import TRADER_GROUPS_TAB

        traders = getattr(self, "_traders", None) or list((getattr(self.talk, "traders", None) or {}).values()) if isinstance(getattr(self.talk, "traders", None), dict) else (getattr(self, "_traders", None) or [])
        trader_groups = list(getattr(self.talk, "group_rows", None) or [])
        sheet = getattr(self, "sheet", None)
        if not trader_groups and sheet and hasattr(sheet, "rows"):
            try:
                trader_groups = sheet.rows(TRADER_GROUPS_TAB) or []
            except Exception:
                trader_groups = []

        reviews: list[dict] = []
        for rec in (records or []):
            d = rec.model_dump() if hasattr(rec, "model_dump") else dict(rec)
            out_val = str(d.get("outcome") or "").lower()
            if out_val in ("needs_human", "escalated"):
                reviews.append({
                    "review_type": "Escalation",
                    "phone_number": str(d.get("trader_phone") or d.get("chat_id") or ""),
                    "reason": str(d.get("reason") or out_val),
                    "summary": str(d.get("item") or d.get("config") or ""),
                    "channel": "WhatsApp",
                })
        if hasattr(self.store, "pending_replies"):
            try:
                for pr in (self.store.pending_replies() or []):
                    reviews.append({
                        "review_type": "Approval",
                        "phone_number": str(pr.get("chat_id") or pr.get("trader_phone") or ""),
                        "reason": str(pr.get("reason") or "Pending reply approval"),
                        "summary": str(pr.get("summary") or ""),
                        "draft_text": str(pr.get("text") or pr.get("draft_text") or ""),
                        "channel": "WhatsApp",
                    })
            except Exception:
                pass

        out = erp_sync.run_shadow_mirror(
            self.s,
            self.store,
            records=records,
            traders=traders,
            trader_groups=trader_groups,
            reviews=reviews or None,
        )
        msgs = out.get("messages") or {}
        if isinstance(msgs, dict) and msgs.get("pushed"):
            self.counts["erp messages synced"] += msgs["pushed"]
        recs = out.get("records") or {}
        if isinstance(recs, dict) and recs.get("synced"):
            self.counts["erp offers mirrored"] += recs["synced"]
        tgs = out.get("trader_groups") or {}
        if isinstance(tgs, dict) and tgs.get("synced"):
            self.counts["erp groups mirrored"] += tgs["synced"]
        revs = out.get("reviews") or {}
        if isinstance(revs, dict) and revs.get("synced"):
            self.counts["erp reviews mirrored"] += revs["synced"]

    def process_events(self, now: datetime) -> list[Record]:
        records: list[Record] = []
        events = list(self.store.pending_events())
        try:
            self._read_ahead(events)
        except Exception as e:  # only a speed-up: the loop reads each message itself
            self._read = {}
            self.counts[f"reading ahead failed: {type(e).__name__}"] += 1
        self._sheet()  # filing and answering use the Traders tab and the kill switch
        for event in events:
            body = None
            try:
                body = json.loads(event.body)
                items = self.ch.parse(event.kind, body)
            except Exception as e:  # not JSON, or an unknown kind: the whole body is one unreadable item
                items = [Unreadable(0, f"{type(e).__name__}: {e}"[:300])]
            if any(isinstance(i, Message) and self._waits(i) for i in items):
                self.counts["group messages waiting for the sheet"] += 1
                continue  # who is who in a group is on its Trader Groups row: kept for a pass that reads it (DEC-130)
            made: list[Record] = []
            for item in items:
                if isinstance(item, Status):
                    self.store.add_status(item.provider_message_id, item.status, item.at, item.error)
                    self.talk.on_status(item.provider_message_id, item.status, item.error, now)
                    self.pushes.on_status(item.provider_message_id, item.status, now)
                    self.counts[f"status {item.status}"] += 1
                elif isinstance(item, GroupEvent):  # DEC-125: kept for the group setup; not a message
                    self.store.add_group_event(item.group_id, item.type, item.details, item.at)
                    self.counts[f"group event {item.type}"] += 1
                elif isinstance(item, Skipped):
                    self.counts[f"skipped: {item.reason}"] += 1
                elif isinstance(item, Unreadable):
                    self.counts["unreadable items"] += 1
                    if event.kind in ("inbound", "echo"):
                        e = ValueError(item.error)
                        made.append(self.pipe.decided(self.pipe._failed(_unreadable(event, item.index), "",
                                                                        f"reading the {event.kind} webhook", e)))
                else:
                    made += self._message(item, now)
            made = self._save(made)  # before the event counts as done: a crash in between repeats the event, no loss
            self.store.event_done(event.id)
            records += made
        return records

    def _read_ahead(self, events: list[Event]) -> None:
        """DEC-059: read this pass's new trader messages several at a time (extraction.parallel_reads). Each is
        read on its own with only its own chat's earlier messages as context, exactly as one by one; the loop in
        process_events then stores, files and answers them in order, one at a time, using what was read here."""
        self._read = {}
        todo: list[tuple[Message, list[Message]]] = []
        for event in events:
            try:
                items = self.ch.parse(event.kind, json.loads(event.body))
            except Exception:  # unreadable: recorded by the loop
                continue
            for m in items:
                if not isinstance(m, Message) or m.direction != "inbound" or self._alert_message(m) or \
                        (m.chat_id or "").startswith(GROUP) or not self._is_known_trader(m):
                    continue  # a group's message is read by the loop; unknown DM numbers go to Chatwoot only
                self.store.add_message(m)  # so each message's context holds the ones before it
                if self.store.has_records(m.message_id):
                    continue
                m, fetched = self._prepare(self.store.get_message(m.message_id) or m)
                if self.excess.claims(m, self.now):
                    continue  # a reply to NJT's excess list: never the purchase reader (njt/excess.py)
                if fetched:  # a file still only at the provider: the loop tries again, then reads it
                    todo.append((m, self._context(m), self._asked(m.chat_id), self._background(m), self._standing(m)))
        if not todo:
            return
        pipe = self.pipe  # built here, once, not in the threads

        def read(m: Message, context: list[Message], asked: str | None, background: str | None,
                 standing: dict | None) -> list[Record] | Exception:
            try:
                with capture.context(chat_id=m.chat_id, message_id=m.message_id):  # in this thread: its AI calls are tied to it
                    return pipe.process(m, context, asked, **_memory_args(background, standing))
            except Exception as e:  # the loop records it, as if read there
                return e

        with ThreadPoolExecutor(max(1, min(self.s.extraction.parallel_reads, len(todo)))) as pool:
            for (m, *_), out in zip(todo, pool.map(lambda t: read(*t), todo)):
                self._read[m.message_id] = out  # one message too: read while the sheet is read (DEC-070)
        if len(todo) > 1:
            self.counts["messages read in parallel"] += len(todo)

    def _memory_cfg(self) -> dict:
        return self.s.memory if isinstance(getattr(self.s, "memory", None), dict) else {}

    def _context(self, m: Message) -> list[Message]:
        """The earlier messages the reader sees: with memory on, the last memory.context_hours (at most context_max,
        at least the last context_min); else the last extraction.previous_messages_context."""
        c = self._memory_cfg()
        if c.get("enabled"):
            return self.store.chat_context(m.chat_id, m.sent_at, float(c.get("context_hours", 48)),
                                           int(c.get("context_max", 50)), int(c.get("context_min", 6)))
        return self.store.chat_messages(m.chat_id, m.sent_at, self.window)

    def _background(self, m: Message) -> str | None:
        """With memory on: the trader's memory card and the chat's open offers, for the reader; None while off (the
        reader then reads exactly as before)."""
        c = self._memory_cfg()
        if not c.get("enabled"):
            return None
        try:
            key = memory.trader_key(m.chat_id, self.talk.group_rows, self.store)
            card = memory.card(self.store, key, m.chat_id, memory._aware(m.sent_at), c)
            offers = memory.open_offers(self.store.offers(m.chat_id, ACTIVE))
        except Exception as e:  # the reader still reads, as before
            self.counts[f"memory card failed: {type(e).__name__}"] += 1
            return None
        return f"TRADER MEMORY:\n{card or '(nothing yet)'}\n\nOPEN OFFERS:\n{offers or '(none)'}"

    def _standing(self, m: Message) -> dict | None:
        """With memory on and memory.standing_terms: the GST terms and grade the trader said for all their stock."""
        c = self._memory_cfg()
        if not (c.get("enabled") and c.get("standing_terms")):
            return None
        try:
            return memory.standing_terms(self.store, memory.trader_key(m.chat_id, self.talk.group_rows, self.store),
                                         memory._aware(m.sent_at)) or None
        except Exception:
            return None

    def _asked(self, chat: str) -> str | None:
        """DEC-076: the question the trader may be answering: the agent's sent message an offer still waits on. With
        none open, our counter, naming the item it is for (DEC-081: a bare "27 with gst" answers it)."""
        offers = self.store.offers(chat, ACTIVE)
        for o in reversed(offers):
            st = o["state"]
            if st.get("waiting") in ("ask", "check") and st.get("reply_id"):
                row = self.store.outgoing_by_id(st["reply_id"])
                if row and row["status"] == "sent":
                    return row["edited_text"] or row["text"]
        countered = [o for o in offers if o["state"].get("waiting") == "counter" and o["state"].get("reply_id")]
        row = self.store.outgoing_by_id(countered[-1]["state"]["reply_id"]) if countered else None
        if not row or row["status"] != "sent":
            return None
        items = "; ".join(dict.fromkeys(replies.label(o["record"]) for o in countered
                                        if o["state"]["reply_id"] == row["reply_id"]))
        return f"{row['edited_text'] or row['text']} (NJT's counter, for: {items})"

    def _busy(self, count: bool = True) -> set[str]:
        """DEC-072: chats with a message that came in during this pass, not read yet: nothing is drafted or sent to
        them until it is (the next pass, a second later, reads it, then answers both). Asked again right before each
        send (DEC-132): a message that came in while the pass was deciding holds what would go."""
        chats = set()
        for event in self.store.pending_events():
            if event.kind not in ("inbound", "echo"):
                continue
            try:
                items = self.ch.parse(event.kind, json.loads(event.body))
            except Exception:  # unreadable: the next pass records it
                continue
            chats |= {m.chat_id for m in items if isinstance(m, Message) and m.chat_id}
        if chats and count:
            self.counts["replies held: a newer message to read first"] += len(chats)
        return chats

    def _sheet(self) -> list[dict]:
        """The sheet's approvals, once its read is done: run_once reads it while the messages are read (DEC-070)."""
        if callable(self._approvals):
            started = time.monotonic()
            self._approvals = self._approvals()
            self.took["waiting for the sheet"] = time.monotonic() - started
        return self._approvals

    def _alert_message(self, m: Message) -> bool:
        """An alert from the second number, or a buyer's reply to one (DEC-049): not a trader's."""
        return self.alerts.sender != _digits(self.s.channel["number"]) and self.alerts.sender in (
            _digits(m.sender_phone), m.chat_id)

    def _group_trader(self, m: Message) -> str:
        """DEC-129: on the sheet a member's offer in a group is the trader's on its Trader Groups row, with the group's
        name. DEC-130: a member on neither list of the row is shown as they are, with the number to add."""
        row = self.talk.traders.get(m.chat_id) or {}
        group = str(row.get("group_name") or "").strip() or m.chat_name
        if self._group_unlisted(m):
            number = f"+{_digits(m.sender_phone)}" if _digits(m.sender_phone) else m.sender_id or "no number shared"
            return f"{m.sender or 'a member'} ({number}, not on the group's row; group: {group})"
        return f"{str(row.get('trader') or '').strip() or m.sender or 'the trader'} (group: {group})"

    def _waits(self, m: Message) -> bool:
        """DEC-130: a group member's message, in a pass that couldn't read the Trader Groups row: it waits."""
        return not self.talk.sheet_read and m.direction == "inbound" and (m.chat_id or "").startswith(GROUP)

    def _group_buyer(self, m: Message) -> bool:
        """DEC-125: a message in a trader's group from one of NJT's people (the group's njt_members, or
        channel.njt_staff_numbers), by number or by Meta's business-scoped id: a buyer's, never the trader's offer."""
        if m.direction != "inbound" or not (m.chat_id or "").startswith(GROUP):
            return False
        return bool(_keys(m) & (self.talk.group_members.get(m.chat_id, set()) | self.staff))

    def _group_unlisted(self, m: Message) -> bool:
        """DEC-130: a message in a trader's group from someone on neither list of its Trader Groups row
        (trader_numbers: the trader's side; njt_members, or channel.njt_staff_numbers: NJT's). The agent can't tell
        whose side they are on, so it never answers them; a row with no trader_numbers lists no trader."""
        if m.direction != "inbound" or not (m.chat_id or "").startswith(GROUP):
            return False
        row = self.talk.traders.get(m.chat_id) or {}
        return not _keys(m) & (trader_groups.members(row, "trader_numbers", "njt_members") | self.staff)

    def _unlisted(self, m: Message, records: list[Record]) -> list[Record]:
        """DEC-130: a group member on neither list: every record kept and flagged, nothing answered. Their offers go to
        a person (Escalations), their questions to Trader Questions; no offer is filed in the group's threads and the
        agent's own messages there carry on. A lot stays on the Lots tab, for a buyer as every lot is."""
        self.counts["group messages from members on neither list"] += 1
        for a in next((r.asks for r in records if r.asks), []):
            self.store.add_ask(m.message_id, m.chat_id, a["kind"], a.get("summary") or "", m.sent_at.isoformat(),
                               status="needs_reply", action=UNLISTED_ACTION)
        out = []
        for r in records:
            update: dict = {"flags": _with_flag(r.flags, GROUP_UNLISTED)}
            if r.item_index is not None and not r.lot_id and not r.lot:
                why = "the agent can't tell whether they are the trader's side or NJT's, so it doesn't answer them"
                update.update(outcome="needs_human", tab=ESCALATIONS, reason=f"{why}; {r.reason}" if r.reason else why)
            out.append(r.model_copy(update=update))
        return out

    def _message(self, m: Message, now: datetime) -> list[Record]:
        if self._group_buyer(m):  # kept as the chat's context, read as a buyer's (conversation._group_buyer)
            m = m.model_copy(update={"direction": "echo", "sender_role": "staff"})
        elif m.direction == "inbound" and (m.chat_id or "").startswith(GROUP):
            m = m.model_copy(update={"sender": self._group_trader(m)})
        new = self.store.add_message(m)
        if self._alert_message(m):
            self.counts["alert messages (not traders)"] += 1
            return []
        if m.direction == "echo":
            if new:
                self.counts["echoes" if m.chat_id else "echoes with no chat"] += 1
                self.talk.on_echo(m, now)
            return []
        if self.store.has_records(m.message_id):
            self.counts["duplicates"] += 1
            return []
        return self._inbound(self.store.get_message(m.message_id) or m)

    def _save(self, records: list[Record]) -> list[Record]:
        if self.drive:
            records = [self._linked(r) for r in records]
        self.store.save_records([r.model_dump() for r in records])
        return records

    def _linked(self, r: Record) -> Record:
        """With the media folder, a record links the file's copy there, never a path on this server."""
        if link := self.store.upload_link(r.message_id):
            return r.model_copy(update={"media_ref": link, "flags": _without_flag(r.flags, "media_upload_pending")})
        if r.media_ref and not r.media_ref.startswith("http"):  # not copied yet: upload_media tries every run
            return r.model_copy(update={"media_ref": None, "flags": _with_flag(r.flags, "media_upload_pending")})
        return r

    def upload_media(self) -> list[Record]:
        """Copy stored files to the media folder (media.store gdrive) and link the copies on their records."""
        if not self.drive:
            return []
        updated = []
        for m in self.store.media_to_upload():
            if self.s.channel["provider"] == "fake" and not m.message_id.startswith(FAKE_IDS):
                continue  # not the fake's: never into the test folder (Hard rule 5)
            if not _upload_due(m.message_id):
                continue
            path = Path(m.media_ref) if Path(m.media_ref).is_absolute() else ROOT / m.media_ref
            try:
                link = self.drive.upload(f"{m.sent_at:%Y-%m-%d} {path.name}", path.read_bytes(),
                                         MIME_BY_EXTENSION.get(path.suffix.lower(), "application/octet-stream"))
            except Exception:  # tried again in UPLOAD_RETRY_SECONDS; the records say media_upload_pending meanwhile
                self.counts["file uploads failed"] += 1
                _UPLOAD_FAILED[m.message_id] = time.monotonic()
                continue
            _UPLOAD_FAILED.pop(m.message_id, None)
            self.store.add_upload(m.message_id, link)
            self.counts["files copied to the media folder"] += 1
            updated += [Record(**r) for r in self.store.records_for(m.message_id)]
        return self._save(updated)

    def upload_quotations(self) -> list[Record]:
        """DEC-091: copy each lot's quotation workbook to NJ Quotations (lots.quotation_folder_id) and put its link on
        the lot's row. A failed copy is tried again next run; the row says the file is on the agent's machine."""
        if not self.quotations:
            return []
        folder = ROOT / ((getattr(self.s, "lots", None) or {}).get("quotation_dir") or "data/out/quotations")
        updated = []
        for r in self.store.quotations_to_upload():
            name = r["lot"]["quotation"]
            path = folder / name
            if not path.exists() or not _upload_due(f"quotation:{name}"):
                continue
            try:
                link = self.quotations.upload(name, path.read_bytes(), MIME_BY_EXTENSION.get(".xlsx",
                                              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
            except Exception:
                self.counts["quotation uploads failed"] += 1
                _UPLOAD_FAILED[f"quotation:{name}"] = time.monotonic()
                continue
            self.counts["quotations copied to NJ Quotations"] += 1
            updated.append(Record(**{**r, "lot": {**r["lot"], "quotation": link, "quotation_file": name}}))
        return self._save(updated)

    def _pick_faq(self, m: Message, asked: str, questions: list[str]) -> int | None:
        """The FAQ row (its position in `questions`) that answers the trader's question, or None (26 Nov)."""
        n = pick_faq(self.pipe.llm, m, self.store.chat_messages(m.chat_id, m.sent_at, self.window), asked, questions).parsed.faq
        return n - 1 if n and 1 <= n <= len(questions) else None

    def _carry(self, m: Message, r: dict, offer: dict) -> dict | None:
        """DEC-060: the conversation linked r, an answer or revision, to this offer: r laid over the offer as it was
        read, priced again, and matched to the push it answers as on arrival. None when r already holds it all."""
        rec = self.pipe.carried(m, r, offer.get("extracted"), offer.get("flags"), self._standing(m))
        if rec is None:
            return None
        out = rec.model_dump()
        push = self.pushes.push_for(m)
        return self.pushes.matched(push, [out], self.pipe.demand)[0] if push else out

    def _assume(self, r: dict, fields: list[str]) -> dict | None:
        """DEC-117: the offer priced on what is assumed for these details (Pipeline.assumed); None when it can't be."""
        m = self.store.get_message(r["message_id"])
        rec = self.pipe.assumed(m, r, fields, self._standing(m)) if m else None
        return rec.model_dump() if rec else None

    def _prepare(self, m: Message) -> tuple[Message, bool]:
        """A trader message ready to read: marked when NJT staff forwarded it from a group (spec §11), its file
        downloaded. (message, False) when the file is still only at the provider."""
        if _digits(m.sender_phone) in self.staff and not (m.sender or "").startswith("forwarded_by:"):
            m = m.model_copy(update={"sender": f"forwarded_by:{m.sender or m.sender_phone}"})
        return self._fetch(m)

    def _inbound(self, m: Message) -> list[Record]:
        """A trader's message, read and answered; logged for the developers with what came of it (DEC-100)."""
        started = time.monotonic()
        with capture.context(chat_id=m.chat_id, message_id=m.message_id):  # what follows is about this message
            records = self._inbound_inner(m)
        capture.record("message_handled", ids={"chat_id": m.chat_id, "message_id": m.message_id},
                       payload={"records": [r.record_id for r in records]},
                       metrics={"seconds": round(time.monotonic() - started, 2)})
        return records

    def _is_known_trader(self, m: Message) -> bool:
        """True if this message belongs to a known trader/supplier (in Sheet or ERP depending on mode), a group, or NJT staff."""
        if (m.chat_id or "").startswith(GROUP):
            return True
        if _digits(m.sender_phone) in self.staff or _digits(m.chat_id) in self.staff:
            return True
        traders = getattr(self.talk, "traders", None)
        if not traders and not getattr(self.talk, "sheet_read", False):
            return True
        phone = _digits(m.chat_id)
        return bool(phone and traders and phone in traders)

    def _inbound_inner(self, m: Message) -> list[Record]:
        if not self._is_known_trader(m):
            self.counts["unknown supplier (manual in Chatwoot)"] += 1
            return []
        self.counts["inbound messages"] += 1
        m, fetched = self._prepare(m)
        if self.excess.on:  # EXI: a reply to NJT's excess spares list goes to ERP, not to the purchase agent
            try:
                handled = self.excess.handle(m, self.now)
            except Exception as e:  # recorded for a person, never dropped
                handled = self._excess_records(m, "needs_human", f"excess list reply failed: {type(e).__name__}: {e}"[:300])
            if handled is not None:
                self._read.pop(m.message_id, None)
                return handled
        read = self._read.pop(m.message_id, None)  # read ahead with others (DEC-059), or read now
        try:
            if isinstance(read, Exception):
                raise read
            records = read if read is not None else self.pipe.process(
                m, self._context(m), self._asked(m.chat_id), **_memory_args(self._background(m), self._standing(m)))
        except Exception as e:  # last-resort guard, as in pipeline.py: the message still gets a record
            records = [self.pipe.decided(self.pipe._failed(m, "", "processing", e))]
        if not fetched:  # never link the provider's copy: it needs the API key, and expires (spec §11)
            records = [r.model_copy(update={"media_ref": None, "flags": _with_flag(r.flags, "media_download_failed")})
                       for r in records]
        if self.s.channel["provider"] == "fake" and not m.message_id.startswith(FAKE_IDS):
            return records  # not the fake's: recorded, but the agent never talks to it (Hard rules 1, 5)
        if self._group_unlisted(m):
            return self._unlisted(m, records)  # recorded, never answered: a person places them (DEC-130)
        records = self._profile(m, records)
        self._unlisted_trader(m, records)
        try:
            dicts = self.pushes.on_message(m, [r.model_dump() for r in records], self.pipe.demand, self.now)
            return [Record(**r) for r in self.talk.take(m, dicts)]
        except Exception as e:  # the conversation layer failed: the records stand, a human looks
            self.counts["conversation failed"] += 1
            return [r.model_copy(update={"flags": _with_flag(r.flags, f"conversation_failed: {type(e).__name__}")})
                    for r in records]

    def _excess_records(self, m: Message, status: str, reason: str) -> list[Record]:
        """EXI: a reply to NJT's excess list still gets its record (coverage): never an offer to the purchase side;
        what came of it in `reason`, flagged excess_quote."""
        from purchase_agent.njt import excess
        r = Record(**self.pipe._base(m, "-exi"), model=self.s.llm.model, prompt_version=excess.PROMPT_VERSION,
                   status=status, reason=reason[:300], flags="excess_quote")
        return [self.pipe.decided(r)]

    def _unlisted_trader(self, m: Message, records: list[Record]) -> None:
        """DEC-222 (25-30 Nov: 26 of 41 offer threads came from 5 numbers on no row of the Traders tab, which the agent
        may never answer; nobody was told): a number not on the tab whose message holds an offer is added to it once,
        agent_enabled unticked, with a dated note, at the next sheet write. A buyer decides; nothing is sent to it
        before. Not a group or NJT's staff, and only once the tab has been read."""
        if not (self.s.conversation.get("add_unlisted_traders") and self.talk.sheet_read and m.direction == "inbound"):
            return
        phone = _digits(m.chat_id)
        if (m.chat_id.startswith(GROUP) or not phone or phone in self.talk.traders or phone in self.staff
                or not any(r.item_index is not None and r.outcome not in ("not_an_offer", None) for r in records)):
            return
        if self.store.has_trader_update(phone, UNLISTED_NOTE):
            return
        day = m.sent_at.astimezone(IST).strftime("%d %b")
        self.store.add_trader_update(m.message_id, phone, m.sent_at.isoformat(), {"agent_enabled": False},
                                     f"{UNLISTED_NOTE} {day}: tick agent_enabled for the agent to answer them", "")
        self.counts["a number not on the Traders tab added"] += 1

    def _profile(self, m: Message, records: list[Record]) -> list[Record]:
        """DEC-098: a trader's text with no offer, saying what they don't, only or also deal in, or that they have
        left the business: the Traders tab is updated (item groups, or agent_enabled off) with a dated note, at the
        next sheet write; this pass already acts on it. A failed read changes nothing."""
        if (not self.s.pushes.get("profile_updates") or m.direction != "inbound" or not (m.text or "").strip()
                or m.sender_role in ("njt", "agent", "system") or (m.sender or "").startswith("forwarded_by:")
                or any(r.item_index is not None for r in records) or not any(r.intent in profiles.INTENTS for r in records)):
            return records
        phone = _digits(m.sender_phone or m.chat_id)
        try:
            push = self.pushes.push_for(m)
            result = read_profile(self.pipe.llm, m, self.store.chat_messages(m.chat_id, m.sent_at, 4),
                                  push["summary"] if push else None)
        except Exception:
            self.counts["trader profile read failed"] += 1
            return records
        trader = self.talk.traders.get(phone)
        fields, note = profiles.changes_for(trader, result.parsed.changes, self.now)
        if not note:
            return records
        self.store.add_trader_update(m.message_id, phone, self.now.isoformat(), fields, note, result.prompt_version)
        if trader is not None:
            trader.update(fields)  # an agent turned off doesn't answer this message either
        self.counts["trader profile updated"] += 1
        return [r.model_copy(update={"flags": _with_flag(r.flags, "trader_profile_updated")}) for r in records]

    def _safely(self, what: str, step: Callable, *args) -> None:
        """A memory step: its error is counted and recorded, and the pass goes on (the replies, the records and the
        sheet never wait on memory)."""
        try:
            step(*args)
        except Exception as e:
            self.counts[f"{what} failed: {type(e).__name__}"] += 1
            capture.record("error", payload={"where": what, "error": f"{type(e).__name__}: {e}"[:300]})

    def _memory(self, now: datetime) -> None:
        """Memory (design 24 Nov 2026): each chat whose trader has been quiet memory.quiet_minutes, with messages
        memory hasn't read, gets one update after this pass's replies (at most memory.per_pass chats; their AI calls in
        parallel, the store only from here). A group waits for the Trader Groups tab (its trader). A failed update is
        tried again 30 minutes later; after 3 failures its messages are left."""
        c = self.s.memory if isinstance(getattr(self.s, "memory", None), dict) else {}
        if not c.get("enabled"):
            return
        g = self.s.guardrails
        c = {**c, "banned": [*(g.get("banned_phrases") or []), *(g.get("llm_reply_banned") or [])]}  # never in a promise's words
        mark, runs, due = time.monotonic(), self.store.memory_runs(), []
        for chat, last in self.store.last_inbound_by_chat().items():
            at = memory._dt(last)
            run = runs.get(chat) or {}
            covered = memory._dt(run.get("covered_until"))
            if (now - at < timedelta(minutes=c.get("quiet_minutes", 10)) or (covered and covered >= at)
                    or (run.get("failures") and now - memory._dt(run["updated_at"]) < timedelta(minutes=30))
                    or (chat.startswith(guardrails.GROUP) and not self.talk.sheet_read)):
                continue
            due.append((at, chat, run))
        work = []
        for at, chat, run in sorted(due, key=lambda d: d[0])[: int(c.get("per_pass", 6))]:
            key = memory.trader_key(chat, self.talk.group_rows, self.store)
            new, text = memory.prepare(self.store, chat, key, now, c)
            if text is None:  # nothing of the trader's to read: moved past
                self.store.set_memory_run(chat, memory.newest(new) if new else at.isoformat(), now.isoformat())
                continue
            work.append((chat, key, run, new, text))
        if not work:
            return
        llm = self._pipe.llm if isinstance(self._pipe, Pipeline) else None  # never NJT's files loaded just for memory
        if llm is None:
            key = get_secrets().openai_api_key
            if not key:
                return
            llm = _llm(self.s, key.get_secret_value())

        def read(item):
            chat, _, _, _, text = item
            try:
                with capture.context(chat_id=chat):  # in this thread: the AI call tied to its chat
                    return read_memory(llm, text, c.get("model"))
            except Exception as e:
                return e

        with ThreadPoolExecutor(max(1, len(work))) as pool:
            results = list(pool.map(read, work))
        for (chat, key, run, new, _), result in zip(work, results):
            if isinstance(result, Exception):
                failures = (run.get("failures") or 0) + 1
                gave_up = failures >= 3
                self.store.set_memory_run(chat, memory.newest(new) if gave_up else run.get("covered_until"),
                                          now.isoformat(), 0 if gave_up else failures)
                self.counts[f"memory update failed: {type(result).__name__}"] += 1
                continue
            self.counts.update(memory.apply_changes(self.store, key, chat, result.parsed.changes, new, now, c))
            self.counts.update(memory.close_by_offers(self.store, key, chat, new, now))  # a backup to the writer
            self.store.set_memory_run(chat, memory.newest(new), now.isoformat())
            self.counts["memory updated"] += 1
        self.took["memory"] = time.monotonic() - mark

    def _note_facts(self, now: datetime) -> None:
        """DEC-217: each buyer's note not read yet (the Traders tab's memory_notes, as last read): one small AI call
        each, at most memory.per_pass in a pass, in parallel; the facts it states checked and kept (njt/memory.py).
        A note that fails is tried again 30 minutes later, three times at most."""
        c = self._memory_cfg()
        if not (c.get("enabled") and c.get("read_notes")):
            return
        runs = self.store.memory_runs()
        notes = memory.notes_to_read(self.store, runs, now)[: int(c.get("per_pass", 6))]
        if not notes:
            return
        llm = self._pipe.llm if isinstance(self._pipe, Pipeline) else None
        if llm is None:
            key = get_secrets().openai_api_key
            if not key:
                return
            llm = _llm(self.s, key.get_secret_value())

        def read(note):
            try:
                return read_note_facts(llm, memory.note_input(note["value"] or ""), c.get("model"))
            except Exception as e:
                return e

        with ThreadPoolExecutor(max(1, len(notes))) as pool:
            results = list(pool.map(read, notes))
        for note, result in zip(notes, results):
            run_key = memory.NOTE_RUN + note["fact_id"]
            if isinstance(result, Exception):
                failures = ((runs.get(run_key) or {}).get("failures") or 0) + 1
                self.store.set_memory_run(run_key, None, now.isoformat(), failures)
                self.counts[f"memory: a buyer's note not read: {type(result).__name__}"] += 1
                continue
            self.counts.update(memory.apply_note_facts(self.store, note, result.parsed.facts, now))
            self.store.set_memory_run(run_key, now.isoformat(), now.isoformat())
            self.counts["memory: a buyer's note read"] += 1

    def _fetch(self, m: Message) -> tuple[Message, bool]:
        """Download and store the message's file. (message, False) when it is still only at the provider."""
        if not (m.media_ref and m.media_ref.startswith("http")):
            return m, True
        try:
            content, content_type = self.ch.fetch_media(m.media_ref)
            path = media.store(ROOT / self.s.media["local_dir"], m.message_id, m.sent_at, content, content_type)
        except Exception:
            self.counts["file downloads failed"] += 1
            return m, False
        kind = KIND_BY_TYPE.get((content_type or "").split(";")[0].strip().lower()) or SNIFFED.get(documents.sniff(path))
        try:
            ref = path.relative_to(ROOT).as_posix()
        except ValueError:  # media.local_dir outside the project
            ref = path.as_posix()
        m = m.model_copy(update={"media_ref": ref, **({"attachment_kind": kind} if kind else {})})
        self.store.update_message(m)
        self.counts["files stored"] += 1
        return m, True

    def retry_media(self) -> list[Record]:
        """Files whose download failed before: fetch them now and link them on the message's records."""
        updated = []
        for m in self.store.media_to_fetch():
            m, fetched = self._fetch(m)
            if not fetched:
                continue
            for r in self.store.records_for(m.message_id):
                flags = ", ".join(f for f in (x.strip() for x in r["flags"].split(",")) if f and f != "media_download_failed")
                updated.append(Record(**{**r, "media_ref": m.media_ref, "flags": flags}))
            with capture.context(chat_id=m.chat_id, message_id=m.message_id):
                updated += self._late_list(m)  # after the relinked records: its file record replaces theirs
        return self._save(updated)

    def _late_list(self, m: Message) -> list[Record]:
        """A stock list whose download failed at first: read now, as on receipt (spec §13). Its caption was read then."""
        try:
            listed = self.pipe.document(m, self.store.chat_messages(m.chat_id, m.sent_at, self.window))
        except Exception:  # the list stays linked for a buyer (Escalations)
            self.counts["late lists not read"] += 1
            return []
        if not listed:
            return []
        self.counts["lists read after a late download"] += 1
        records = [self.pipe.decided(r) for r in listed]
        if self.s.channel["provider"] == "fake" and not m.message_id.startswith(FAKE_IDS):
            return records
        try:
            return [Record(**r) for r in self.talk.take(m, [r.model_dump() for r in records])]
        except Exception as e:
            self.counts["conversation failed"] += 1
            return [r.model_copy(update={"flags": _with_flag(r.flags, f"conversation_failed: {type(e).__name__}")})
                    for r in records]


# --- the sheet -----------------------------------------------------------------------------------------

_SHEETS: dict[tuple[str, str], GoogleSheet] = {}  # kept between runs in one process: its tabs are looked up once
SUMMARY_EVERY = 300  # seconds: the Control and Autonomy rows are rewritten this often, or at once when they change
_SUMMARIES: dict[str, tuple[float, str]] = {}  # tab → (when last written, monotonic; what it held)


def output_sheet(s: Settings) -> GoogleSheet | None:
    out = s.outputs
    if not out.get("google_sheet_id"):
        return None
    if s.channel["provider"] != "fake" and out["google_sheet_id"] != out.get("real_data_sheet_id"):
        raise SystemExit("live messages go only to outputs.real_data_sheet_id, NJT's own sheet (Hard rule 5); "
                         "set it, or run with --no-sheet")
    key = get_secrets().google_sa_json
    if not key:
        raise SystemExit("GOOGLE_SA_JSON isn't set in .env (or run with --no-sheet)")
    path = Path(key) if Path(key).is_absolute() else ROOT / key
    if (out["google_sheet_id"], str(path)) not in _SHEETS:
        _SHEETS[(out["google_sheet_id"], str(path))] = GoogleSheet(out["google_sheet_id"], path, out.get("header_row", 1))
    return _SHEETS[(out["google_sheet_id"], str(path))]


_LOADED: dict[str, tuple[tuple, object]] = {}  # NJT's files as loaded, by kind: (their paths and times, the object)


def _loaded(kind: str, paths: list[Path], load: Callable[[], object]):
    """NJT's pricing sheets or To Purchase, loaded once and kept while the files on disk are the same (DEC-068: the
    pricing sheets took ~4 s on every pass with a message). A new version from Drive has its own path; a file
    rewritten in place has a new modification time: either loads afresh."""
    key = tuple((str(p), p.stat().st_mtime) for p in paths)
    if kind not in _LOADED or _LOADED[kind][0] != key:
        _LOADED[kind] = (key, load())
    return _LOADED[kind][1]


_LLMS: dict[str, LLM] = {}  # one client for the process, by API key: its SDK and connection are reused between passes


def _llm(s: Settings, key: str) -> LLM:
    if key not in _LLMS:
        _LLMS[key] = LLM(s.llm, key)
    return _LLMS[key]


def warm_up(s: Settings) -> str:
    """DEC-069: NJT's pricing sheets and To Purchase loaded and the LLM client made when the agent starts, so the first
    message after a restart is answered as fast as any other (26 Oct: it took 30 s). Returns what it did."""
    started = time.monotonic()
    paths, demand_file = sources.pricing_paths(s), sources.demand_path(s)
    _loaded("pricing", paths, lambda: PriceTemplate.load(s.pricing, *paths))
    if demand_file.exists():
        _loaded("demand", [demand_file], lambda: Demand.load(demand_file, s.demand))
    if key := get_secrets().openai_api_key:
        _llm(s, key.get_secret_value()).connect()
    return f"warmed up in {time.monotonic() - started:.1f} s: pricing sheets, To Purchase, LLM client"


def forget_sheets() -> None:
    """After a failed read or write: the next run opens the spreadsheet afresh (a tab may have been renamed or
    deleted) and rewrites the summary rows."""
    _SHEETS.clear()
    _SUMMARIES.clear()


def _summary_due(tab: str, content) -> bool:
    last = _SUMMARIES.get(tab)
    return not last or last[1] != json.dumps(content, sort_keys=True) or time.monotonic() - last[0] >= SUMMARY_EVERY


def _summary_written(tab: str, content) -> None:
    _SUMMARIES[tab] = (time.monotonic(), json.dumps(content, sort_keys=True))


def media_folder(s: Settings) -> DriveFolder | None:
    """The Google Drive folder for stored files when media.store is gdrive. Live files go only to NJT's own
    folder, media.real_data_folder_id; on the fake, only the fake's invented files are copied (Hard rule 5)."""
    m = s.media
    if m.get("store") != "gdrive":
        return None
    if not m.get("gdrive_folder_id"):
        raise SystemExit("media.store is gdrive but media.gdrive_folder_id isn't set")
    if s.channel["provider"] != "fake" and m["gdrive_folder_id"] != m.get("real_data_folder_id"):
        raise SystemExit("live files go only to media.real_data_folder_id, NJT's own folder (Hard rule 5); "
                         "set it, or use media.store: local")
    key = get_secrets().google_sa_json
    if not key:
        raise SystemExit("media.store is gdrive but GOOGLE_SA_JSON isn't set in .env")
    return DriveFolder(Path(key) if Path(key).is_absolute() else ROOT / key, m["gdrive_folder_id"])


def quotation_folder(s: Settings) -> DriveFolder | None:
    """DEC-091: NJ Quotations on Drive, for each lot's quotation, when lots.quotation_folder_id is set. Never on the
    fake: the simulator's invented lots don't go to NJT's folder. The service account must be able to add files
    there (a member of the shared drive holding it: a service account can't own files in a person's My Drive)."""
    folder = (getattr(s, "lots", None) or {}).get("quotation_folder_id")
    key = get_secrets().google_sa_json
    if not folder or s.channel["provider"] == "fake" or not key:
        return None
    return DriveFolder(Path(key) if Path(key).is_absolute() else ROOT / key, folder)


def read_sheet(sheet: GoogleSheet, talk: Conversation) -> list[dict]:
    """The buyers' side: the kill switch, the Traders tab, the Approve Replies approvals and the Lots tab's offers."""
    talk.sending_enabled = talk.sheet_read = False  # on only once every read below has worked
    return apply_sheet(fetch_sheet(sheet), talk)


def _set_trader(sheet: GoogleSheet, chat: str, values: dict) -> bool:
    """Cells on a chat's row: a Traders row by its number; a group's (DEC-125) on its Trader Groups row, never a new
    Traders row (so True even when the group has no row). False: no Traders row has the number."""
    if chat.startswith(GROUP):
        if _groups_on():
            sheet.set_where(TRADER_GROUPS_TAB, "group_id", lambda v, g=chat[len(GROUP):]: str(v or "").strip() == g, values)
        return True
    return bool(sheet.set_where("Traders", "phone", lambda v: _digits(v) == chat, values))


def _groups_on() -> bool:
    return bool((getattr(get_settings(), "groups", None) or {}).get("enabled"))


def fetch_sheet(sheet: GoogleSheet) -> dict[str, list[dict]]:
    """The tabs a pass needs from the buyers. Nothing else is touched, so run_once reads them while the messages
    are read (DEC-070). The Trader Groups tab only with groups.enabled (DEC-125)."""
    sheet.ensure("Traders", TRADERS)
    sheet.ensure(FAQ_TAB, FAQ_COLUMNS)  # 26 Nov: NJT's own answers
    groups = [TRADER_GROUPS_TAB] if _groups_on() else []
    if groups:
        sheet.ensure(TRADER_GROUPS_TAB, TRADER_GROUPS)
    watched = [ESCALATIONS, WINNING, NEEDS_REPLY.name] if capture.active() else []  # buyers' edits, for the capture
    return sheet.rows_of(["Traders", *groups, CONTROL.name, PENDING_REPLIES.name, LOTS, FAQ_TAB, *watched])  # one read


def _buyers(name: str) -> set[str]:
    """A tab's columns buyers edit (channel is written once by the agent, never edited)."""
    tab = next((t for t in (*TABS, PENDING_REPLIES, CONTROL, NEEDS_REPLY) if t.name == name), None)
    return set(tab.buyer_columns) - {"channel"} if tab else set()


# The data capture: the tabs read each pass; each row's key; the columns buyers edit; whether rows added or removed
# count too (a tab NJT keeps, not one the agent fills)
SHEET_WATCH = {
    "Traders": ("phone", set(TRADERS), True),
    TRADER_GROUPS_TAB: ("group_name", set(TRADER_GROUPS) - {"group_id", "invite_link", "members_joined", "njt_members"},
                        True),
    CONTROL.name: ("control", _buyers(CONTROL.name), False),
    PENDING_REPLIES.name: ("reply_id", _buyers(PENDING_REPLIES.name), False),
    LOTS: ("lot_id", _buyers(LOTS), False),
    ESCALATIONS: ("offer_id", _buyers(ESCALATIONS), False),
    WINNING: ("offer_id", _buyers(WINNING), False),
    NEEDS_REPLY.name: ("ask_id", _buyers(NEEDS_REPLY.name), False),
}


def _capture_sheet_edits(tabs: dict[str, list[dict]]) -> None:
    """Buyers' changes to the tabs read each pass (SHEET_WATCH): each changed cell once, when first seen, and rows added
    to or removed from the tabs NJT keeps. The first read is kept whole, as the baseline. Never raises."""
    base = capture.root()
    if base is None:
        return
    try:
        path = base / "sheet_seen.json"
        seen = None
        if path.exists():
            try:
                seen = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as e:  # a write cut short: this read is the new baseline
                capture.record("error", payload={"where": "sheet memory", "error": f"{type(e).__name__}: {e}"})
        now = {}
        for tab, rows in tabs.items():
            key = SHEET_WATCH.get(tab, ("",))[0]
            now[tab] = {str(r.get(key) or f"row {i}"): {k: str(v) for k, v in r.items()} for i, r in enumerate(rows)}
        if seen is None:
            capture.record("sheet_snapshot", payload={"tabs": now, "baseline": True})
        else:
            for tab, rows in now.items():
                if tab not in seen:  # first read of this tab (the capture just turned on, or a new tab): its baseline
                    capture.record("sheet_snapshot", payload={"tabs": {tab: rows}, "baseline": True})
                    continue
                _, columns, whole = SHEET_WATCH.get(tab, ("", set(), False))
                before = seen[tab]
                for key, row in rows.items():
                    if key not in before:
                        if whole:
                            capture.record("buyer_edit", payload={"tab": tab, "row": key, "added": row})
                        continue
                    for col, value in row.items():
                        if col in columns and before[key].get(col, "") != value:
                            capture.record("buyer_edit", payload={"tab": tab, "row": key, "column": col,
                                                                  "old": before[key].get(col), "new": value})
                            if tab == CONTROL.name and col == "sending_enabled":
                                capture.record("kill_switch", payload={"sending_enabled": value, "was": before[key].get(col)})
                for key in (before.keys() - rows.keys()) if whole else ():
                    capture.record("buyer_edit", payload={"tab": tab, "row": key, "removed": before[key]})
        temp = path.with_name(f"sheet_seen.{os.getpid()}.tmp")  # whole or not at all, whichever process writes
        temp.write_text(json.dumps(now, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    except Exception as e:
        capture.record("error", payload={"where": "buyers' edits", "error": f"{type(e).__name__}: {str(e)[:500]}"})


def _memory_on() -> bool:
    c = getattr(get_settings(), "memory", None)
    return isinstance(c, dict) and bool(c.get("enabled"))


def apply_sheet(tabs: dict[str, list[dict]], talk: Conversation) -> list[dict]:
    """What the buyers' tabs say, given to the conversation: the Traders tab, the kill switch; the approvals returned."""
    _capture_sheet_edits(tabs)
    if _memory_on():  # a buyer's notes on the Traders tab feed memory (a failure never stops this pass's sending)
        try:
            talk.counts.update(memory.sync_buyer_notes(talk.store, tabs.get("Traders") or [], datetime.now(IST)))
        except Exception as e:
            talk.counts[f"memory: buyer notes failed: {type(e).__name__}"] += 1
            capture.record("error", payload={"where": "buyer notes", "error": f"{type(e).__name__}: {e}"[:300]})
    talk.traders = {_digits(r.get("phone")): r for r in tabs["Traders"] if _digits(r.get("phone"))}
    talk.group_rows = tabs.get(TRADER_GROUPS_TAB) or []  # DEC-125
    groups = [r for r in talk.group_rows if str(r.get("group_id") or "").strip()]
    talk.traders.update({f"{GROUP}{str(r['group_id']).strip()}": r for r in groups})
    talk.group_members = {f"{GROUP}{str(r['group_id']).strip()}": trader_groups.members(r, "njt_members") for r in groups}
    talk.faqs = [r for r in tabs.get(FAQ_TAB) or []  # 26 Nov: the rows NJT ticked active, with a question and an answer
                 if guardrails._yes(r.get("active")) and str(r.get("question") or "").strip() and str(r.get("answer") or "").strip()]
    talk.lot_offers = {r["lot_id"]: str(r["our_offer"]) for r in tabs.get(LOTS) or []  # DEC-116
                       if r.get("lot_id") and str(r.get("our_offer") or "").strip()}
    control, approvals = tabs[CONTROL.name], tabs[PENDING_REPLIES.name]
    talk.sending_enabled = bool(control) and str(control[0].get("sending_enabled", "")).upper() == "TRUE"
    talk.sheet_read = True
    return approvals


def setup_sheet(sheet: GoogleSheet) -> list[str]:
    """An output spreadsheet, every tab the agent uses in the order buyers read them (outputs.tabs), before the
    first write: a note on top saying what the tab is for, headers, row keys hidden, checkboxes, and the Control row
    with sending off (a person turns it on). Tabs with an older name are renamed first, their rows kept (26 Oct).
    Run again on a set-up sheet, it changes only what is missing."""
    done = [f"renamed {old} to {new}" for old, new in RENAMED.items() if sheet.rename(old, new)]
    tabs = [*((t.name, (*t.columns, *t.buyer_columns), True, ("resolved",) if t.name == "Escalations" else ())
              for t in TABS),
            (PENDING_REPLIES.name, (*PENDING_REPLIES.columns, *PENDING_REPLIES.buyer_columns), True, ("approve",)),
            (NEEDS_REPLY.name, (*NEEDS_REPLY.columns, *NEEDS_REPLY.buyer_columns), True, ("handled",)),
            ("Traders", TRADERS, False, TRADER_TICKS),
            (FAQ_TAB, FAQ_COLUMNS, False, ("active",)),
            *([(TRADER_GROUPS_TAB, TRADER_GROUPS, False, TRADER_GROUP_TICKS)] if _groups_on() else []),
            (PUSHES.name, PUSHES.columns, True, ()),
            (AUTONOMY.name, AUTONOMY.columns, True, ()),
            (po_tracking.PO_TRACKING.name, po_tracking.PO_TRACKING.columns, True, ()),
            (CONTROL.name, (*CONTROL.columns, *CONTROL.buyer_columns), True, ("sending_enabled",))]
    dropdowns = {"Traders": TRADER_DROPDOWNS, TRADER_GROUPS_TAB: TRADER_DROPDOWNS}
    done += sheet.prepare([(*t, NOTES.get(t[0], ""), dropdowns.get(t[0], {}), COLUMN_NOTES.get(t[0], {})) for t in tabs])
    if not sheet.rows(CONTROL.name):
        sheet.upsert(CONTROL.name, [{"control": "agent", "sending_enabled": False}], CONTROL.columns, CONTROL.buyer_columns)
        done.append("Control row added, sending off")
    return done


PO_WRITTEN = ROOT / "data" / "processed" / "po_tracking_written.json"


def sync_po_tracking(s: Settings, sheet: GoogleSheet) -> None:
    """DEC-028: the PO Tracking tab, written only when a row or a status changed (each write reads the tab first:
    Sheets' read quota). Statuses move with the date, so at most about once a day without a new To Purchase."""
    rows = [t.row() for t in po_tracking.tracked(s)]
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    if PO_WRITTEN.exists() and json.loads(PO_WRITTEN.read_text(encoding="utf-8")).get("sha256") == digest:
        return
    res = sheet.upsert(po_tracking.PO_TRACKING.name, rows, po_tracking.PO_TRACKING.columns)
    print(f"sheet tab {po_tracking.PO_TRACKING.name}: {res.added} added, {res.updated} updated")
    PO_WRITTEN.parent.mkdir(parents=True, exist_ok=True)
    PO_WRITTEN.write_text(json.dumps({"sha256": digest, "at": datetime.now(IST).isoformat(timespec="seconds")}),
                          encoding="utf-8")


ASK_WORDS = {"requirements": "What NJT needs", "quantity_needed": "How many NJT needs", "our_price": "NJT's price",
             "best_price": "NJT's best price", "payment_pickup_po": "Payment, pickup or PO",
             "photos_inspection": "Photos or inspection", "other": "General question",
             "call_request": "Asks for a call", "referral": "Another number to contact",
             "promise_due": "Promised something, no word yet",
             "promise_due_2": "Promised something, reminded once, no word yet",  # DEC-153
             "call_discussed": "Discussed on a call", "already_shared": "Says NJT's team already has the details", "buyer_hold": "Handed back by a buyer: how did it end?"}  # 26 Nov
WAITING_WORDS = {"ask": "waiting for the trader's answer", "check": "waiting for the trader's answer",
                 "counter": "our counter sent, waiting for the trader", "draft": "a draft waiting for a buyer"}
SHOWN_OFFERS = ("open", "winning_pending_confirmation", "escalated", "human_handling")


def _clip(text: str | None, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _offer_line(o: dict) -> str:
    """One of the chat's offers as a buyer reads it: what, how many, at their price, and where it stands."""
    r, st = o["record"], o["state"]
    price = f" at {replies.shorthand(r['their_price_inr'])}{replies.GST_WORDS['en'].get(r.get('gst_terms') or '', '')}" \
        if r.get("their_price_inr") else ""
    qty = f", {r['qty']} pcs" if r.get("qty") else ""
    if o["status"] in ("escalated", "human_handling"):
        where = "with a person" + (f" ({_clip(plain.clean(r.get('reason')), 90)})" if r.get("reason") else "")
    else:
        where = plain.outcome(r.get("outcome")).lower()
        if r.get("outcome") == "incomplete" and r.get("missing"):
            where += f" ({plain.fields(r['missing'])})"
        if st.get("waiting") in WAITING_WORDS:
            where += f"; {WAITING_WORDS[st['waiting']]}"
    return f"{r.get('item') or 'an item'}{qty}{price}: {where}"


def needs_reply_row(store: Store, a: dict) -> dict:
    """A Trader Questions row a buyer can act on (26 Oct): the trader's own words, what kind of question it is, what the
    agent sent and why a person must answer, and where the chat's offers stand when the row was written."""
    m = store.get_message(a["message_id"])
    asked = _clip(m.text, 200) if m and m.text else f"({(m.attachment_kind or m.msg_type) if m else 'message'})"
    did = [f"About the offer they quoted: {_offer_line(o)}." for o in store.offers(a["chat_id"], SHOWN_OFFERS)
           if a.get("about") and o["thread_id"] == a["about"]][-1:]
    for r in store.outgoing(EVERY_SEND, a["chat_id"]):
        if r["reply_id"] != a.get("reply_id") and r.get("reply_to") != a["message_id"]:
            continue
        text = _clip(r["edited_text"] or r["text"], 120)
        at = (r["sent_at"] or r["created_at"])[11:16]
        did.append(f'Sent "{text}" at {at}.' if r["status"] == "sent" else
                   f'Drafted "{text}" at {at}, waiting for a buyer in Approve Replies.' if r["status"] in ("waiting", "suggested")
                   else f'"{text}" not sent ({plain.send_status(r["status"]).lower()}'
                        f'{": " + _clip(plain.clean(r["detail"]), 80) if r["detail"] else ""}).')
    why = plain.clean((a["action"] or "").removeprefix("holding reply sent; "))
    if why:
        did.append(f"Why a person: {why}.")
    since = (datetime.fromisoformat(a["created_at"]) - timedelta(days=1)).isoformat()
    offers = [o for o in store.offers(a["chat_id"], SHOWN_OFFERS) if (o["record"].get("sent_at") or "") >= since][-3:]
    if offers:
        did.append(f"Open offers in this chat (as of {datetime.now(IST):%H:%M}): " + "; ".join(_offer_line(o) for o in offers) + ".")
    return {"ask_id": a["ask_id"], "date": a["created_at"][:16].replace("T", " "),
            "trader": (m.sender or m.chat_name) if m else "", "trader_phone": guardrails.address(a["chat_id"]), "asked": asked,
            "summary": f"{ASK_WORDS.get(a['kind']) or plain.clean(a['kind'])}: {a['summary'] or ''}".rstrip(": "),
            "status": ASK_STATUS.get(a["status"], a["status"]), "agent_did": _clip(" ".join(did), 900),
            "handled": False, "notes": "", "channel": channel_of(a["chat_id"])}


def sync_sheet(s: Settings, store: Store, sheet: GoogleSheet, warning: str) -> None:
    """Write every record and draft not yet in the sheet (a failed write is retried next run), then the
    Control row. In fake mode the test sheet takes only the fake's invented messages (Hard rule 5)."""

    def write(tab: str, rows: list[dict], columns, buyer_columns=()):  # each tab's time in the log (DEC-070)
        started = time.monotonic()
        res = sheet.upsert(tab, rows, columns, buyer_columns)
        print(f"sheet tab {tab}: {res.added} added, {res.updated} updated ({time.monotonic() - started:.1f} s)")
        return res

    pending = store.unsynced_records()
    folded = [r["record_id"] for r in pending if r.get("offer_status") == "superseded"]
    store.mark_synced(folded)  # an older version of an offer: its row now shows the newer one (spec §14)
    latest: dict[str, dict] = {}  # one row per offer: the latest version of each in this write
    for r in pending:
        if r.get("offer_status") != "superseded":
            key = r.get("thread_id") or r["record_id"]
            if key not in latest or datetime.fromisoformat(r["sent_at"]) >= datetime.fromisoformat(latest[key]["sent_at"]):
                latest[key] = r
    store.mark_synced([r["record_id"] for r in pending if r.get("offer_status") != "superseded"
                       and latest[r.get("thread_id") or r["record_id"]] is not r])
    pending = list(latest.values())
    if s.channel["provider"] == "fake":
        held = [r for r in pending if not r["message_id"].startswith(FAKE_IDS)]
        pending = [r for r in pending if r["message_id"].startswith(FAKE_IDS)]
        if held:
            print(f"sheet: {len(held)} records held back: not the fake's messages, so not for the test sheet")
    drafts = store.unsynced_outgoing()
    if drafts:  # first: a draft waiting for a buyer is what holds a trader up (DEC-070)
        rows = [{"reply_id": d["reply_id"], "created": d["created_at"][:16].replace("T", " "), "trader_phone": d["phone"],
                 "action": plain.action(d["action"]), "mode": plain.mode(d["mode"]), "draft_text": d["text"],
                 "status": plain.send_status(d["status"]), "detail": plain.clean(d["detail"]),
                 "offers": ", ".join(d["offer_ids"]), "approve": False,
                 "edited_text": "", "channel": channel_of(d["chat_id"])} for d in drafts]
        res = write(PENDING_REPLIES.name, rows, PENDING_REPLIES.columns, PENDING_REPLIES.buyer_columns)
        if res.added and not res.existing:
            sheet.checkbox(PENDING_REPLIES.name, "approve")
        store.mark_outgoing_synced([d["reply_id"] for d in drafts])
    if pending:
        rows = route(pending)
        for t in TABS:
            if rows[t.name]:  # each write reads the tab first: skip the empty ones (Sheets' read quota)
                write(t.name, rows[t.name], t.columns, t.buyer_columns)
        store.mark_synced([r["record_id"] for r in pending])
    erp = erp_pricing.shared(s)  # DEC-196: one Escalations row per value the ERP lacks, however many offers wait on it
    for r in pending:
        for g in r.get("erp_gaps") or []:
            store.add_gap(g, r.get("thread_id") or r["record_id"], r["sent_at"])
    if erp.on and (open_gaps := [g for g in store.gaps() if not g.get("closed_at")]):
        names = erp.names()
        for g in open_gaps:
            if erp_pricing.holds(names, g):  # NJT added it: the row says so, and the agent prices from the ERP
                store.close_gap(g["key"], datetime.now(IST).isoformat(timespec="seconds"))
    if gaps := store.gaps(unsynced_only=True):
        esc = next(t for t in TABS if t.name == ESCALATIONS)
        write(ESCALATIONS, erp_pricing.gap_rows(gaps), esc.columns, esc.buyer_columns)
        store.mark_gaps_synced([g["key"] for g in gaps])
    if erp.on and erp.unavailable:
        warning = " | ".join(w for w in (warning, f"ERP: {erp.unavailable}; our engine prices meanwhile") if w)
    pushes = store.unsynced_pushes()
    if pushes:
        rows = [{"push_id": p["push_id"], "date": (p["sent_at"] or p["created_at"])[:16].replace("T", " "),
                 "trader": p["trader"], "trader_phone": guardrails.address(p["chat_id"]), "requirements": p["summary"],
                 "template": p["template"], "category": p["category"] or "", "status": plain.send_status(p["status"]),
                 "delivery": p["delivery"] or "", "detail": plain.clean(p["detail"]),
                 "follow_up": plain.send_status(p["follow_up"]) if p["follow_up"] else "",
                 "replied": (p["replied_at"] or "")[:16].replace("T", " "),
                 "cost_inr": sum(c for c in (p["cost_inr"], p["follow_up_cost_inr"]) if c) or "",
                 "channel": channel_of(p["chat_id"])} for p in pushes]
        write(PUSHES.name, rows, PUSHES.columns)
        store.mark_pushes_synced([p["push_id"] for p in pushes])
    for o in store.unsynced_opt_outs():  # STOP: untick opted_in on the trader's row (spec §12); the note is added to
        note = f"sent STOP {o['at'][:10]}"
        if not _set_trader(sheet, o["phone"], {"opted_in": False, "notes": lambda old: f"{old}; {note}" if old else note}):
            sheet.append("Traders", {"phone": f"+{o['phone']}", "opted_in": False, "notes": note})  # so NJT sees it
        print(f"sheet tab Traders: …{o['phone'][-4:]} opted out")
        store.mark_opt_outs_synced([o["phone"]])
    if _memory_on():  # memory: each trader's summary on their row, when it changed: one read and one write of the tab
        stamp = datetime.now(IST)
        changed = {key: text for key in store.memory_trader_keys()
                   if (text := memory.summary(store, key, stamp)) != (store.memory_card_written(key) or "")}
        recheck = MEMORY_COLUMN["checked"] is None or stamp - MEMORY_COLUMN["checked"] >= timedelta(minutes=30)
        if recheck:  # DEC-217: every 30 minutes each cell as the agent holds it, whoever changed it
            changed = {**{key: memory.summary(store, key, stamp) for key in store.memory_trader_keys()}, **changed}
        try:
            if not sheet.lock_column("Traders", "memory", MEMORY_LOCK):  # DEC-217: only the agent writes it
                print("sheet tab Traders: the memory column isn't locked (no column, or no account address)")
        except Exception as e:  # tried again on the next sync
            print(f"sheet tab Traders: the memory column couldn't be locked ({_why(e)})")
        try:
            found = sheet.set_each("Traders", "phone", {k: {"memory": t} for k, t in changed.items() if not k.startswith(GROUP)},
                                   key=memory._phone, changed_only=recheck) if any(not k.startswith(GROUP) for k in changed) else set()
            if recheck:
                MEMORY_COLUMN["checked"] = stamp
            for key, text in changed.items():  # a number with no Traders row: never a new row, and not tried again
                store.set_memory_card(key, text, stamp.isoformat())  # until its summary changes
            if missing := [k for k in changed if not k.startswith(GROUP) and k not in found]:
                print(f"sheet tab Traders: memory for {len(missing)} number(s) with no row")
        except Exception as e:  # the rest of the sheet still syncs
            print(f"sheet tab Traders: memory not written ({_why(e)})")
            capture.record("error", payload={"where": "memory column", "error": _why(e)})
    for u in store.unsynced_trader_updates():  # DEC-098: what traders said about their business, with a dated note
        note = u["note"]
        if not _set_trader(sheet, u["phone"], {**u["fields"], "notes": lambda old, note=note: f"{old}; {note}" if old else note}):
            sheet.append("Traders", {"phone": f"+{u['phone']}", **u["fields"], "notes": note})
        print(f"sheet tab Traders: …{u['phone'][-4:]} updated from their message")
        store.mark_trader_updates_synced([u["message_id"]])
    asks = store.unsynced_asks()  # DEC-046: questions only a person can answer
    shown = [a for a in asks if a["status"] in ASK_STATUS
             and (s.channel["provider"] != "fake" or a["message_id"].startswith(FAKE_IDS))]
    if shown:
        rows = []
        for a in shown:
            rows.append(needs_reply_row(store, a))
        res = write(NEEDS_REPLY.name, rows, NEEDS_REPLY.columns, NEEDS_REPLY.buyer_columns)
        if res.added and not res.existing:
            sheet.checkbox(NEEDS_REPLY.name, "handled")
    store.mark_asks_synced([a["ask_id"] for a in asks])
    now = datetime.now(IST)
    windows = {"today": now.replace(hour=0, minute=0, second=0, microsecond=0), "last 7 days": now - timedelta(days=7)}
    rows = []
    for name, since in windows.items():  # DEC-046's 80/20, each day and over the week
        c = store.autonomy_counts(since.isoformat())
        total = c["agent"] + c["person"]
        rows.append({"window": name, "agent_share": f"{c['agent'] / total:.0%}" if total else "", "by_the_agent": c["agent"],
                     "for_a_person": c["person"], "counters_approved": c["counters_approved"],
                     "counters_approved_unchanged": c["counters_unchanged"], "llm_replies_approved": c["llm_replies_approved"],
                     "llm_replies_approved_unchanged": c["llm_replies_unchanged"], "updated": now.isoformat(timespec="minutes")})
    counts = [{k: v for k, v in r.items() if k != "updated"} for r in rows]
    if any(r["by_the_agent"] or r["for_a_person"] for r in rows) and _summary_due(AUTONOMY.name, counts):
        sheet.upsert(AUTONOMY.name, rows, AUTONOMY.columns)
        _summary_written(AUTONOMY.name, counts)
    out = s.outputs
    if out.get("google_sheet_id") and out["google_sheet_id"] == out.get("real_data_sheet_id"):
        sync_po_tracking(s, sheet)  # NJT's own To Purchase rows: only to NJT's own sheet (Hard rule 5)
    state = {"pipeline_version": s.pipeline_version, "sources_warning": warning}
    if _summary_due(CONTROL.name, state):  # last_job_run: within SUMMARY_EVERY of the last pass
        res = sheet.upsert(CONTROL.name, [{"control": "agent", "last_job_run": datetime.now(IST).isoformat(timespec="seconds"),
                                           **state, "sending_enabled": False}], CONTROL.columns, CONTROL.buyer_columns)
        _summary_written(CONTROL.name, state)
        if res.added and not res.existing:  # a new Control tab: sending starts off, as a checkbox
            sheet.checkbox(CONTROL.name, "sending_enabled")


MEMORY_COLUMN: dict[str, datetime | None] = {"checked": None}  # DEC-217: when the memory column was last checked whole
MEMORY_LOCK = "Written by the purchase agent (memory): write in memory_notes instead"
UNLISTED_NOTE = "sent offers to the purchase number, not on this tab, from"  # DEC-222
WATCH: dict[str, datetime | None] = {"approvals_until": None}  # purchase_agent.serve reads the sheet more often until then


def _timed(f: Callable, *args):
    started = time.monotonic()
    return f(*args), time.monotonic() - started


def _why(e: Exception) -> str:
    """An error's kind for the log, with its HTTP status when it has one (429: Sheets' quota); never its text."""
    status = getattr(getattr(e, "response", None), "status_code", None)
    return f"{type(e).__name__}{f' {status}' if status else ''}"


def run_once(s: Settings, no_sheet: bool = False) -> str:
    """One pass, as `jobs --once`; purchase_agent.serve calls it every minute (DEC-057). Returns the counts line."""
    store, took, mark = Store(ROOT / s.channel["webhook_db"]), {}, time.monotonic()

    def lap(step: str) -> None:  # DEC-068: where a slow pass spent its time, in the log
        nonlocal mark
        took[step], mark = time.monotonic() - mark, time.monotonic()

    sheet = None if no_sheet else output_sheet(s)
    for note in sources.refresh(s):  # NJT's files, at most every sources.check_every_minutes
        print(note)
        capture.record("source_check", payload={"note": note})
    days_off = (s.memory or {}).get("enabled") or (s.pushes or {}).get("enabled")  # what skips Sundays and holidays
    if days_off:  # RBI's bank holidays (reminders, requirement messages), at most every holiday_check.every_days
        holidays.refresh_soon(s, datetime.now(IST))  # in the background: never holds a reply up
    warning = sources.warnings(s)  # kept until a later check finds it fixed (DEC-038)
    if shipping := capture_ship.warning():  # the data capture's backlog or disk, while it is too old or too full
        warning = " | ".join(w for w in (warning, shipping) if w)
    if days_off and (missing := holidays.warning(s, datetime.now(IST))):
        warning = " | ".join(w for w in (warning, missing) if w)
    try:  # DEC-211: the webhooks watched (a quiet day, sends with no status back, the app off the account, account changes)
        watched = watchdog.warnings(s, store, datetime.now(timezone.utc), watchdog.subscribed(s))
    except Exception as e:  # the watch never holds a run up
        watched = [f"the webhook watch failed ({type(e).__name__})"]
    if watched:
        warning = " | ".join(w for w in (warning, *[f"Webhooks: {w}" for w in watched]) if w)
    key = get_secrets().openai_api_key
    if not key and (store.count_pending() or store.uncovered_inbound()):  # processing now would make every offer needs_human
        raise SystemExit("OPENAI_API_KEY isn't set: events left pending")

    def pipeline() -> Pipeline:
        demand_file, paths = sources.demand_path(s), sources.pricing_paths(s)
        demand_obj = (
            erp_sync.fetch_erp_demand(s)
            if use_erp_primary
            else (_loaded("demand", [demand_file], lambda: Demand.load(demand_file, s.demand)) if demand_file.exists() else None)
        )
        return Pipeline(s, _loaded("pricing", paths, lambda: PriceTemplate.load(s.pricing, *paths)),
                        _llm(s, key.get_secret_value()),
                        demand_obj,
                        check_specs=True, erp=erp_pricing.shared(s))

    from purchase_agent.njt import erp_sync
    use_erp_primary = erp_sync.get_bot_data_source(s) == "ERP Primary"
    jobs = Jobs(s, store, channel(s), pipeline, media_folder(s))
    lap("start")
    with ThreadPoolExecutor(1) as pool:  # the sheet is read while the messages are read (DEC-070)
        if use_erp_primary:
            reading = pool.submit(_timed, erp_sync.fetch_erp_tabs, s)
        else:
            reading = pool.submit(_timed, fetch_sheet, sheet) if sheet else None

        def approvals() -> list[dict]:
            if not reading:
                return []
            try:
                tabs, took["sheet read"] = reading.result()
                return apply_sheet(tabs, jobs.talk)
            except Exception as e:  # sending stays off this run (fail safe); the conversation still moves on
                print(f"sheet: couldn't read it ({_why(e)}); nothing is sent this run")
                capture.record("error", payload={"where": "sheet read", "error": _why(e)})
                forget_sheets()
                return []

        records = jobs.run(approvals=approvals)
    lap("_run")
    took.pop("_run")
    took.update(jobs.took)  # loading NJT's files, reading, replies
    summary = f"run: {dict(jobs.counts)}; records: {len(records)} {dict(Counter(r.outcome for r in records))}"
    if sheet and not use_erp_primary and _groups_on() and jobs.talk.sheet_read and hasattr(jobs.ch, "answer_join_requests"):
        try:  # DEC-125: new groups' links, join requests (Meta waits for an answer), members joining
            if done := trader_groups.apply_events(sheet, jobs.ch, store, datetime.now(timezone.utc), jobs.talk.group_rows,
                                                  s.groups.get("approve_listed_joins", True)):
                print(f"groups: {dict(done)}")
        except Exception as e:  # the events stay: the next pass tries again
            print(f"groups: couldn't act on the group events ({_why(e)}); the next run tries again")
    if sheet and not use_erp_primary:
        try:
            sync_sheet(s, store, sheet, warning)
        except Exception as e:  # records and drafts stay unsynced: the next run writes them
            print(f"sheet: couldn't write it ({_why(e)}); the next run tries again")
            capture.record("error", payload={"where": "sheet write", "error": _why(e)})
            forget_sheets()
    lap("sheet write")
    watch = timedelta(minutes=s.serve.get("approval_watch_minutes", 0))
    made = [datetime.fromisoformat(at) for at in store.approval_drafts()]
    WATCH["approvals_until"] = max(made) + watch if made and watch else None
    store.close()
    if jobs.counts or sum(took.values()) >= 3:  # a pass that did something, or a slow one
        summary += "; took " + ", ".join(f"{step} {seconds:.1f} s" for step, seconds in took.items())
    if jobs.counts or records:  # the data capture: every pass that did something, with where its time went
        capture.record("pass", payload={"counts": dict(jobs.counts), "records": len(records),
                                        "outcomes": dict(Counter(r.outcome for r in records))},
                       metrics={"took": {step: round(t, 3) for step, t in took.items()}})
    return summary


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Process the webhook events the endpoint kept; talk to traders.")
    ap.add_argument("--once", action="store_true", help="one pass (a timer or purchase_agent.serve repeats it)")
    ap.add_argument("--no-sheet", action="store_true", help="records to the store only; nothing is sent")
    ap.add_argument("--setup-sheet", metavar="SHEET_ID", help="set up every tab of a new output spreadsheet, then stop")
    args = ap.parse_args()
    if args.setup_sheet:  # the outputs.google_sheet_id setting is left to the agent's owner
        key = get_secrets().google_sa_json
        if not key:
            raise SystemExit("GOOGLE_SA_JSON isn't set in .env")
        sheet = GoogleSheet(args.setup_sheet, Path(key) if Path(key).is_absolute() else ROOT / key,
                            get_settings().outputs.get("header_row", 1))
        print("\n".join(setup_sheet(sheet)) or "every tab was already there")
        return
    if not args.once:
        raise SystemExit("run with --once; purchase_agent.serve runs it every minute (DEC-057), or a timer repeats it")
    capture.start(get_settings())  # the data capture (capture.enabled)
    line = run_once(get_settings(), args.no_sheet)
    print(line)


if __name__ == "__main__":
    main()
