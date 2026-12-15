"""SQLite for the live path (spec §6): webhook events as received, the messages parsed from them, and the
records made from those messages.

The webhook only appends events; the jobs process them. Webhooks can arrive more than once, so an event is
kept once per (kind, body) and a message once per message_id. A message counts as handled only once it has
records, and a record counts as in the sheet only once it was written there, so a job that dies half-way
loses nothing: the next run finds what's missing. One file in WAL mode, so the webhook can write while a job
reads.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from purchase_agent.core import capture
from purchase_agent.core.message import Message

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE NOT NULL,          -- sha256 of provider, kind and body: a redelivery is the same event
    provider TEXT NOT NULL,
    kind TEXT NOT NULL,                -- inbound / echo / delivery / seen
    received_at TEXT NOT NULL,
    body TEXT NOT NULL,
    processed_at TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    direction TEXT,
    body TEXT NOT NULL                 -- the Message as JSON
);
CREATE INDEX IF NOT EXISTS messages_by_chat ON messages (chat_id, sent_at);
CREATE TABLE IF NOT EXISTS statuses (
    provider_message_id TEXT NOT NULL,
    status TEXT NOT NULL,
    at TEXT,
    error TEXT,
    PRIMARY KEY (provider_message_id, status)
);
CREATE TABLE IF NOT EXISTS records (
    record_id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL,
    body TEXT NOT NULL,                -- the Record as JSON
    updated_at TEXT NOT NULL,
    synced_at TEXT                     -- when last written to the output sheet; NULL: (re)write it
);
CREATE INDEX IF NOT EXISTS records_by_message ON records (message_id);
CREATE TABLE IF NOT EXISTS chats (
    chat_id TEXT PRIMARY KEY,          -- "*" holds a pause on every chat
    takeover_until TEXT,               -- a person is handling the chat until then: the agent stays out
    updated_at TEXT,
    quiet_seconds INTEGER              -- how long the trader must be quiet before the agent answers, from their newest message
);
CREATE TABLE IF NOT EXISTS holds (
    chat_id TEXT NOT NULL,
    kind TEXT NOT NULL,                -- what the holding reply acknowledges (the caller names the kinds)
    message_id TEXT NOT NULL,          -- the trader message it quotes: the latest of its kind
    PRIMARY KEY (chat_id, kind)
);
CREATE TABLE IF NOT EXISTS offers (
    offer_id TEXT PRIMARY KEY,         -- the record id of the offer's latest version
    chat_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,           -- the first version's id: an answer or revision continues a thread
    status TEXT NOT NULL,              -- open / winning_pending_confirmation / lost / escalated / human_handling / superseded / closed
    body TEXT NOT NULL,                -- the version's record, JSON
    state TEXT NOT NULL,               -- the thread's conversation state, JSON (what it waits on, asked fields, counters)
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS offers_by_chat ON offers (chat_id, status);
CREATE TABLE IF NOT EXISTS outbox (
    reply_id TEXT PRIMARY KEY,         -- written before any send: a retry never sends twice
    chat_id TEXT NOT NULL,
    phone TEXT,
    offer_ids TEXT NOT NULL,           -- JSON list
    action TEXT NOT NULL,              -- ask_missing / counter_at_target / grade_a_check ...
    mode TEXT NOT NULL,                -- auto / approve / suggest
    text TEXT NOT NULL,
    edited_text TEXT,
    status TEXT NOT NULL,              -- waiting / sending / sent / failed / blocked / cancelled / suggested
    detail TEXT,                       -- why blocked or failed
    attempts INTEGER NOT NULL DEFAULT 0,
    provider_message_id TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    synced_at TEXT,                    -- when last written to the Approve Replies tab
    archived_at TEXT,                  -- when its row moved to the tab of finished replies (Past Replies)
    label_numbers TEXT,                -- JSON: numbers in the names the text uses (models), never prices
    reply_to TEXT                      -- the trader's message it quotes, as a person replies on WhatsApp
);
CREATE TABLE IF NOT EXISTS pushes (
    push_id TEXT PRIMARY KEY,          -- also the template message's own id: a retry never sends twice
    chat_id TEXT NOT NULL,
    trader TEXT,
    req_ids TEXT NOT NULL,             -- JSON list: the requirements the push named
    summary TEXT NOT NULL,             -- the one-line summary sent
    more INTEGER NOT NULL DEFAULT 0,   -- requirements left out ("+N more, reply LIST")
    template TEXT NOT NULL,
    category TEXT,                     -- utility / marketing, as Meta assigned (for cost)
    status TEXT NOT NULL,              -- dry_run / sending / sent / blocked / failed / unconfirmed
    detail TEXT,
    provider_message_id TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    follow_up TEXT,                    -- sent / blocked / failed / unconfirmed, once
    follow_up_at TEXT,
    replied_at TEXT,                   -- the trader's first message after the push
    list_sent_at TEXT,                 -- when the full requirement list went
    synced_at TEXT,
    lines TEXT,                        -- JSON: the requirement lines named, as sent (rows shift; the text doesn't)
    label_numbers TEXT,                -- JSON: numbers in the models named: never prices
    follow_up_category TEXT,
    cost_inr REAL,                     -- pushes.rates_inr for the template's category, when set
    follow_up_cost_inr REAL,
    delivery TEXT                      -- the push's latest report: delivered / seen / undelivered
);
CREATE TABLE IF NOT EXISTS push_runs (
    slot TEXT PRIMARY KEY,             -- DEC-096: a scheduled requirement message's day and time, "2026-11-07 10:00"
    ran_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trader_updates (
    message_id TEXT PRIMARY KEY,       -- the message that said it
    phone TEXT NOT NULL,               -- digits
    at TEXT NOT NULL,
    fields TEXT NOT NULL,              -- JSON: the trader-list cells to set
    note TEXT NOT NULL,                -- the dated note added to the row
    prompt_version TEXT,
    synced_at TEXT                     -- when the trader list was updated
);
CREATE TABLE IF NOT EXISTS opt_outs (
    phone TEXT PRIMARY KEY,            -- digits
    at TEXT NOT NULL,
    synced_at TEXT                     -- when the Traders tab was updated
);
CREATE TABLE IF NOT EXISTS asks (
    ask_id TEXT PRIMARY KEY,           -- message id + ":" + kind: one message can ask several things
    message_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    kind TEXT NOT NULL,                -- the kind of question
    summary TEXT,
    created_at TEXT NOT NULL,          -- when the message was sent
    status TEXT NOT NULL,              -- open / replying (its answer not yet delivered) / answered / needs_reply / buyer_replied
    action TEXT,                       -- what the agent did about it
    reply_id TEXT,                     -- the outbox row meant to answer it, while replying
    synced_at TEXT,
    about TEXT                         -- the offer (thread id) the message quotes, when it quotes one
);
CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,         -- written before the send: a retry never sends twice
    kind TEXT NOT NULL,                -- digest / summary
    recipient TEXT NOT NULL,           -- digits
    template TEXT NOT NULL,
    text TEXT NOT NULL,                -- the template's variables, as sent
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,              -- sending / sent / blocked / failed / unconfirmed
    provider_message_id TEXT,
    detail TEXT,
    category TEXT,
    cost_inr REAL
);
CREATE TABLE IF NOT EXISTS alerted (
    what TEXT NOT NULL,                -- escalations / questions / drafts / winning
    key TEXT NOT NULL,                 -- the record, question or draft an alert has already named
    PRIMARY KEY (what, key)
);
CREATE TABLE IF NOT EXISTS gaps (
    key TEXT PRIMARY KEY,              -- one value a price source lacks (attribute | name | column): one sheet row for it
    body TEXT NOT NULL,                -- what it is, when first and last seen, the offers that waited on it (JSON)
    synced_at TEXT                     -- NULL until its sheet row shows the latest body
);
CREATE TABLE IF NOT EXISTS uploads (
    message_id TEXT PRIMARY KEY,       -- an inbound message whose stored file was copied to the media folder
    link TEXT NOT NULL,                -- the copy's link: what the sheet shows
    uploaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS group_events (
    id INTEGER PRIMARY KEY,
    group_id TEXT NOT NULL,            -- DEC-125: Meta's group id
    type TEXT NOT NULL,                -- group_create, group_join_request_created, group_participants_add...
    at TEXT,
    details TEXT NOT NULL,             -- the event as Meta sent it (JSON)
    handled_at TEXT                    -- set once the group setup has acted on it
);
CREATE TABLE IF NOT EXISTS memory_facts (
    fact_id TEXT PRIMARY KEY,          -- memory (design 24 Nov 2026): one fact a trader told us
    trader_key TEXT NOT NULL,          -- who: the trader's number (their group and other numbers share it)
    kind TEXT NOT NULL,                -- profile / terms / deals / stock / promise / buyer_note
    subject TEXT NOT NULL,
    value TEXT,
    scope TEXT,                        -- all_stock / some
    said_at TEXT NOT NULL,             -- when the message it rests on was sent
    source_message_id TEXT,
    quote TEXT,                        -- the words it rests on
    origin TEXT NOT NULL,              -- trader / buyer_note
    due_at TEXT,                       -- a promise's time, an arrival's date
    expires_at TEXT,                   -- stock and promises go stale
    ended_at TEXT,
    ended_by TEXT,                     -- what ended it (replace:<message>, expire:<message>, done:<message>, buyer)
    created_at TEXT NOT NULL,
    reminded_at TEXT,                  -- a promise's last reminder (or its Trader Questions row), when it went
    reminders INTEGER NOT NULL DEFAULT 0,  -- how many reminders a promise has had (carried when it is postponed)
    postponements INTEGER NOT NULL DEFAULT 0  -- how many times a promise was given a new time
);
CREATE INDEX IF NOT EXISTS memory_by_trader ON memory_facts (trader_key, ended_at);
CREATE TABLE IF NOT EXISTS memory_cards (
    trader_key TEXT PRIMARY KEY,       -- the summary last written to the trader's row on the Traders tab
    text TEXT NOT NULL,
    written_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_runs (
    chat_id TEXT PRIMARY KEY,          -- how far memory has read each chat
    covered_until TEXT,                -- the newest message read
    updated_at TEXT NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS buyer_holds (
    chat_id TEXT PRIMARY KEY,          -- a person has this chat's trader (26 Nov: the Traders tab's buyer_has_it)
    state TEXT NOT NULL,               -- held (ticked) / asked (unticked, the buyer's note not clear yet) / released
    since TEXT NOT NULL,               -- when it was ticked
    note TEXT,                         -- the buyer's note last read for the release, and what it said
    verdict TEXT,
    updated_at TEXT NOT NULL
);
"""
MEMORY_COLUMNS = ("fact_id", "trader_key", "kind", "subject", "value", "scope", "said_at", "source_message_id", "quote",
                  "origin", "due_at", "expires_at", "ended_at", "ended_by", "created_at", "reminders", "postponements",
                  "reminded_at")
MEMORY_COUNTERS = ("reminders", "postponements")


@dataclass
class Event:
    id: int
    provider: str
    kind: str
    body: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


MESSAGE_TYPES = {"inbound": "message_in", "outbound": "message_out", "echo": "echo"}  # the capture's names


def _parsed(body: str):
    """A webhook body as data when it is JSON, else as received."""
    try:
        return json.loads(body)
    except (TypeError, ValueError):
        return body


def _event_filter(kinds: tuple[str, ...] | None, mentions: tuple[str, ...]) -> tuple[str, list]:
    """The WHERE of an events query: of these kinds; with mentions, only bodies naming one of them or no account (11 Dec:
    another number on a shared WhatsApp account kept sending events while the purchase number's had stopped)."""
    parts, args = [], []
    if kinds:
        parts.append(f"kind IN ({','.join('?' * len(kinds))})")
        args += list(kinds)
    if mentions:
        parts.append("(body NOT LIKE '%\"entry\"%'" + " OR body LIKE ?" * len(mentions) + ")")
        args += [f"%{m}%" for m in mentions]
    return (" WHERE " + " AND ".join(parts) if parts else ""), args


def _moment(text: str):
    """A stored time as a moment: Meta's are UTC, the agent's India time; one without an offset is UTC."""
    from datetime import datetime, timezone
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


class Store:
    def __init__(self, path: Path, read_only: bool = False) -> None:
        if read_only:  # a look from outside while the agent runs: no write, no schema change (WAL: never in its way)
            self.db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # autocommit, each write stands alone; the webhook's async handlers share one connection on one thread
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        if "synced_at" not in {r["name"] for r in self.db.execute("PRAGMA table_info(records)")}:
            self.db.execute("ALTER TABLE records ADD COLUMN synced_at TEXT")  # a store from before 18 Oct
        outbox = {r["name"] for r in self.db.execute("PRAGMA table_info(outbox)")}
        if "label_numbers" not in outbox:
            self.db.execute("ALTER TABLE outbox ADD COLUMN label_numbers TEXT")  # a store from before B3
        if "reply_to" not in outbox:
            self.db.execute("ALTER TABLE outbox ADD COLUMN reply_to TEXT")  # a store from before 23 Oct
        if "archived_at" not in outbox:
            self.db.execute("ALTER TABLE outbox ADD COLUMN archived_at TEXT")  # a store from before 9 Dec
        if "quiet_seconds" not in {r["name"] for r in self.db.execute("PRAGMA table_info(chats)")}:
            self.db.execute("ALTER TABLE chats ADD COLUMN quiet_seconds INTEGER")  # a store from before 26 Oct
        if "about" not in {r["name"] for r in self.db.execute("PRAGMA table_info(asks)")}:
            self.db.execute("ALTER TABLE asks ADD COLUMN about TEXT")  # a store from before 26 Oct
        if "reminded_at" not in {r["name"] for r in self.db.execute("PRAGMA table_info(memory_facts)")}:
            self.db.execute("ALTER TABLE memory_facts ADD COLUMN reminded_at TEXT")  # a store from memory's first phase
        if "reminders" not in {r["name"] for r in self.db.execute("PRAGMA table_info(memory_facts)")}:
            self.db.execute("ALTER TABLE memory_facts ADD COLUMN reminders INTEGER NOT NULL DEFAULT 0")
        if "postponements" not in {r["name"] for r in self.db.execute("PRAGMA table_info(memory_facts)")}:
            self.db.execute("ALTER TABLE memory_facts ADD COLUMN postponements INTEGER NOT NULL DEFAULT 0")
        have = {r["name"] for r in self.db.execute("PRAGMA table_info(pushes)")}
        for column in ("lines", "label_numbers", "follow_up_category", "cost_inr REAL", "follow_up_cost_inr REAL", "delivery"):
            if column.split()[0] not in have:
                self.db.execute(f"ALTER TABLE pushes ADD COLUMN {column}")  # a store from B3's first day

    def close(self) -> None:
        self.db.close()

    # --- events -----------------------------------------------------------------------------------

    def add_event(self, provider: str, kind: str, body: str) -> bool:
        """Keep a webhook body as received. False if it was kept before (a redelivery)."""
        key = hashlib.sha256(f"{provider}\n{kind}\n{body}".encode()).hexdigest()
        cur = self.db.execute("INSERT OR IGNORE INTO events (key, provider, kind, received_at, body) "
                              "VALUES (?, ?, ?, ?, ?)", (key, provider, kind, _now(), body))
        new = cur.rowcount == 1
        capture.record("webhook_received", payload={"provider": provider, "kind": kind, "body": _parsed(body), "new": new})
        return new

    def pending_events(self, limit: int = 200) -> list[Event]:
        rows = self.db.execute("SELECT id, provider, kind, body FROM events WHERE processed_at IS NULL "
                               "ORDER BY id LIMIT ?", (limit,))
        return [Event(**dict(r)) for r in rows]

    def count_pending(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM events WHERE processed_at IS NULL").fetchone()[0]

    def event_done(self, event_id: int, error: str | None = None) -> None:
        self.db.execute("UPDATE events SET processed_at = ?, error = ? WHERE id = ?", (_now(), error, event_id))
        capture.record("webhook_processed", ids={"webhook_event_id": event_id}, payload={"error": error})

    # --- messages ---------------------------------------------------------------------------------

    def add_message(self, m: Message) -> bool:
        """False if the message was kept before: a provider can send the same message twice."""
        cur = self.db.execute("INSERT OR IGNORE INTO messages (message_id, chat_id, sent_at, direction, body) "
                              "VALUES (?, ?, ?, ?, ?)", (m.message_id, m.chat_id, m.sent_at.isoformat(),
                                                         m.direction, m.model_dump_json()))
        new = cur.rowcount == 1
        capture.record(MESSAGE_TYPES.get(m.direction, f"message_{m.direction}"),
                       ids={"message_id": m.message_id, "chat_id": m.chat_id}, payload={**m.model_dump(mode="json"), "new": new})
        return new

    def get_message(self, message_id: str) -> Message | None:
        row = self.db.execute("SELECT body FROM messages WHERE message_id = ?", (message_id,)).fetchone()
        return Message.model_validate_json(row["body"]) if row else None

    def update_message(self, m: Message) -> None:
        self.db.execute("UPDATE messages SET body = ? WHERE message_id = ?", (m.model_dump_json(), m.message_id))
        capture.record("message_updated", ids={"message_id": m.message_id, "chat_id": m.chat_id}, payload=m.model_dump(mode="json"))

    def chat_messages(self, chat_id: str, before: datetime, limit: int, upto: str | None = None) -> list[Message]:
        """The chat's last messages before a time, oldest first: the context the LLM sees. Ordered and cut by the
        moment each was sent, whatever offset its time was stored with (a provider's may be UTC, ours local time),
        never by the stored text: every time comparison on messages here is so. Messages sent in the same second
        keep the order they came in. upto: a message's id, its context: the messages sent in its second that came in
        before it count as earlier too (DEC-253: WhatsApp times a message to the second, and three texts a trader sent
        at once were each read without the other two)."""
        rows = self.db.execute(
            "SELECT body FROM messages WHERE chat_id = ? AND (julianday(sent_at) < julianday(?) OR (julianday(sent_at) = "
            "julianday(?) AND rowid < (SELECT rowid FROM messages WHERE message_id = ?))) "
            "ORDER BY julianday(sent_at) DESC, rowid DESC LIMIT ?",
            (chat_id, before.isoformat(), before.isoformat(), upto, limit)).fetchall()
        return [Message.model_validate_json(r["body"]) for r in reversed(rows)]

    def chat_context(self, chat_id: str, before: datetime, hours: float, most: int, least: int,
                     upto: str | None = None) -> list[Message]:
        """The chat's messages of the last `hours` before a time (at most `most`; at least the last `least`, however
        old), oldest first: the reader's context with memory on. upto: as chat_messages."""
        recent = self.chat_messages(chat_id, before, most, upto)
        cut = before - timedelta(hours=hours)
        within = [m for m in recent if (m.sent_at if m.sent_at.tzinfo or not cut.tzinfo
                                        else m.sent_at.replace(tzinfo=cut.tzinfo)) >= cut]
        return within if len(within) >= least else recent[-least:]

    def uncovered_inbound(self) -> list[Message]:
        """Inbound messages kept but without a record yet (coverage, Hard rule 7)."""
        rows = self.db.execute("SELECT body FROM messages m WHERE direction = 'inbound' AND NOT EXISTS "
                               "(SELECT 1 FROM records r WHERE r.message_id = m.message_id) ORDER BY julianday(sent_at)")
        return [Message.model_validate_json(r["body"]) for r in rows]

    def media_to_fetch(self) -> list[Message]:
        """Inbound messages whose file is still only at the provider (an earlier download failed)."""
        rows = self.db.execute("SELECT body FROM messages WHERE direction = 'inbound' AND "
                               "json_extract(body, '$.media_ref') LIKE 'http%'")
        return [Message.model_validate_json(r["body"]) for r in rows]

    # --- asks: questions from the other side -------------------------------------------------------------

    def add_ask(self, message_id: str, chat_id: str, kind: str, summary: str, created_at: str, status: str = "open",
                action: str | None = None, about: str | None = None, ask_id: str | None = None) -> None:
        """A Trader Questions row; one per message and kind unless ask_id names it (a promise's reminder: its own)."""
        ask_id = ask_id or f"{message_id}:{kind}"
        self.db.execute("INSERT OR IGNORE INTO asks (ask_id, message_id, chat_id, kind, summary, created_at, status, action, "
                        "about) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (ask_id, message_id, chat_id, kind, summary, created_at, status, action, about))
        capture.record("question_created", ids={"ask_id": ask_id, "message_id": message_id, "chat_id": chat_id},
                       payload={"kind": kind, "summary": summary, "created_at": created_at, "status": status,
                                "action": action, "about": about})

    def asks(self, chat_id: str | None, statuses: tuple[str, ...]) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        sql = f"SELECT * FROM asks WHERE status IN ({marks})" + (" AND chat_id = ?" if chat_id else "")
        return [dict(r) for r in self.db.execute(sql + " ORDER BY created_at", (*statuses, *([chat_id] if chat_id else [])))]

    def update_ask(self, ask_id: str, **fields) -> None:
        """Change an ask; it is written to the Trader Questions tab again."""
        sets = ", ".join(f"{k} = :{k}" for k in fields)
        self.db.execute(f"UPDATE asks SET {sets}, synced_at = NULL WHERE ask_id = :id", {**fields, "id": ask_id})
        capture.record("question_updated", ids={"ask_id": ask_id}, payload=fields)

    def unsynced_asks(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM asks WHERE synced_at IS NULL")]

    def mark_asks_synced(self, ask_ids: list[str]) -> None:
        self.db.executemany("UPDATE asks SET synced_at = ? WHERE ask_id = ?", [(_now(), i) for i in ask_ids])

    def autonomy_counts(self, since: str, until: str = "9999") -> dict:
        """DEC-046's 80/20 since then. agent: messages the agent sent on its own (a holding reply isn't one: it only
        tells the trader a person will answer). person: drafts a buyer had to approve or send; questions left for a
        person; records escalated. And the approved drafts a buyer left unchanged, which is how the gates widen."""
        q = lambda sql: self.db.execute(sql, (since, until)).fetchone()  # noqa: E731
        agent = q("SELECT COUNT(*) FROM outbox WHERE created_at >= ? AND created_at < ? AND mode = 'auto' "
                  "AND status = 'sent' AND action NOT IN ('escalation_hold', 'offer_hold', 'list_hold', 'acknowledge', "
                  "'greeting')")[0]
        drafts = q("SELECT COUNT(*) FROM outbox WHERE created_at >= ? AND created_at < ? AND mode != 'auto' "
                   "AND status != 'cancelled'")[0]
        asks = q("SELECT COUNT(*) FROM asks WHERE created_at >= ? AND created_at < ? "
                 "AND status IN ('needs_reply', 'buyer_replied')")[0]
        escalated = q("SELECT COUNT(*) FROM records WHERE json_extract(body, '$.sent_at') >= ? "
                      "AND json_extract(body, '$.sent_at') < ? AND json_extract(body, '$.tab') = 'Escalations'")[0]
        out = {"agent": agent, "person": drafts + asks + escalated}
        for action, key in (("counter_at_target", "counters"), ("llm_reply", "llm_replies")):
            n, same = self.db.execute(
                "SELECT COUNT(*), SUM(edited_text IS NULL OR edited_text = '') FROM outbox WHERE created_at >= ? "
                "AND created_at < ? AND action = ? AND mode = 'approve' AND status = 'sent'", (since, until, action)).fetchone()
            out[f"{key}_approved"], out[f"{key}_unchanged"] = n or 0, same or 0
        return out

    # --- alerts to the business's own people ------------------------------------------------------------

    def add_alert(self, row: dict) -> bool:
        """False if this alert was made before (a run that stopped half-way): it isn't sent again."""
        cur = self.db.execute("INSERT OR IGNORE INTO alerts (alert_id, kind, recipient, template, text, created_at, status, "
                              "category, cost_inr) VALUES (:alert_id, :kind, :recipient, :template, :text, :created_at, "
                              ":status, :category, :cost_inr)", row)
        capture.record("alert_planned", ids={"alert_id": row.get("alert_id")}, payload={**row, "new": cur.rowcount == 1})
        return cur.rowcount == 1

    def update_alert(self, alert_id: str, **fields) -> None:
        sets = ", ".join(f"{k} = :{k}" for k in fields)
        self.db.execute(f"UPDATE alerts SET {sets} WHERE alert_id = :id", {**fields, "id": alert_id})
        capture.record("alert_updated", ids={"alert_id": alert_id}, payload=fields)

    def last_alert(self, kind: str) -> str | None:
        row = self.db.execute("SELECT MAX(created_at) FROM alerts WHERE kind = ?", (kind,)).fetchone()
        return row[0]

    def new_work(self) -> dict[str, list[str]]:
        """What needs a person and no alert has named yet: escalated records, questions in Trader Questions, drafts waiting
        for a buyer, Winning offers to confirm (a record superseded by a newer version isn't counted)."""
        def fresh(what: str, sql: str) -> list[str]:
            return [r[0] for r in self.db.execute(sql) if not self.db.execute(
                "SELECT 1 FROM alerted WHERE what = ? AND key = ?", (what, r[0])).fetchone()]
        tab = ("SELECT record_id FROM records WHERE json_extract(body, '$.tab') = '{}' "
               "AND COALESCE(json_extract(body, '$.offer_status'), '') != 'superseded'")
        return {"escalations": fresh("escalations", tab.format("Escalations")),
                "questions": fresh("questions", "SELECT ask_id FROM asks WHERE status = 'needs_reply'"),
                "drafts": fresh("drafts", "SELECT reply_id FROM outbox WHERE mode IN ('approve', 'suggest') "
                                          "AND status IN ('waiting', 'suggested', 'blocked')"),
                "winning": fresh("winning", tab.format("Winning")),
                "lots": fresh("lots", tab.format("Lots")),  # DEC-091: a new lot to quote
                "lot_notes": fresh("lot_notes", "SELECT record_id FROM records "
                                                "WHERE json_extract(body, '$.outcome') = 'lot_note'")}

    def approvals_waiting(self) -> list[str]:
        """Drafts waiting for a buyer's approval that no alert has named yet (DEC-068)."""
        return [r[0] for r in self.db.execute(
            "SELECT reply_id FROM outbox WHERE mode = 'approve' AND status IN ('waiting', 'blocked') "
            "AND reply_id NOT IN (SELECT key FROM alerted WHERE what = 'drafts')")]

    def approval_drafts(self) -> list[str]:
        """When each draft still waiting for a buyer's tick in Approve Replies was made."""
        return [r[0] for r in self.db.execute(
            "SELECT created_at FROM outbox WHERE mode = 'approve' AND status IN ('waiting', 'blocked', 'failed')")]

    def mark_alerted(self, keys: list[tuple[str, str]]) -> None:
        self.db.executemany("INSERT OR IGNORE INTO alerted (what, key) VALUES (?, ?)", keys)

    def day_numbers(self, start: str, end: str) -> dict[str, int]:
        """A day's records by what became of them (current versions only)."""
        rows = [json.loads(r[0]) for r in self.db.execute(
            "SELECT body FROM records WHERE json_extract(body, '$.sent_at') >= ? AND json_extract(body, '$.sent_at') < ?",
            (start, end))]
        rows = [r for r in rows if r.get("offer_status") != "superseded"]
        return {"offers": sum(r.get("item_index") is not None for r in rows),
                "winning": sum(r.get("tab") == "Winning" for r in rows), "lost": sum(r.get("tab") == "Lost" for r in rows),
                "escalated": sum(r.get("tab") == "Escalations" for r in rows)}

    def media_to_upload(self) -> list[Message]:
        """Inbound messages with a stored file not yet in the media folder (or whose upload failed)."""
        rows = self.db.execute("SELECT body FROM messages m WHERE direction = 'inbound' AND "
                               "json_extract(body, '$.media_ref') IS NOT NULL AND "
                               "json_extract(body, '$.media_ref') NOT LIKE 'http%' AND "
                               "NOT EXISTS (SELECT 1 FROM uploads u WHERE u.message_id = m.message_id)")
        return [Message.model_validate_json(r["body"]) for r in rows]

    def add_upload(self, message_id: str, link: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO uploads VALUES (?, ?, ?)", (message_id, link, _now()))
        capture.record("media_stored", ids={"message_id": message_id}, payload={"link": link})

    def quotations_to_upload(self) -> list[dict]:
        """Records of lots whose quotation file is on this machine only, not yet copied to Drive (DEC-091)."""
        return [json.loads(r["body"]) for r in self.db.execute(
            "SELECT body FROM records WHERE COALESCE(json_extract(body, '$.lot.quotation'), '') != '' "
            "AND json_extract(body, '$.lot.quotation') NOT LIKE 'http%'")]

    def upload_link(self, message_id: str) -> str | None:
        row = self.db.execute("SELECT link FROM uploads WHERE message_id = ?", (message_id,)).fetchone()
        return row["link"] if row else None

    # --- statuses and records ------------------------------------------------------------------------

    def add_group_event(self, group_id: str, type_: str, details: dict, at: str | None = None) -> None:
        """DEC-125: something that happened to a group, kept for the group setup."""
        self.db.execute("INSERT INTO group_events (group_id, type, at, details) VALUES (?, ?, ?, ?)",
                        (group_id, type_, at or _now(), json.dumps(details)))
        capture.record("group_event", ids={"group_id": group_id}, payload={"type": type_, "at": at, "details": details})

    def group_events(self, unhandled: bool = False) -> list[dict]:
        sql = "SELECT id, group_id, type, at, details, handled_at FROM group_events"
        rows = self.db.execute(sql + (" WHERE handled_at IS NULL" if unhandled else "") + " ORDER BY id")
        return [{**dict(r), "details": json.loads(r["details"])} for r in rows]

    def update_group_event(self, event_id: int, details: dict) -> None:
        self.db.execute("UPDATE group_events SET details = ? WHERE id = ?", (json.dumps(details), event_id))
        capture.record("group_event", ids={"group_event_id": event_id}, payload={"details": details, "updated": True})

    def group_event_done(self, event_id: int) -> None:
        self.db.execute("UPDATE group_events SET handled_at = ? WHERE id = ?", (_now(), event_id))

    def add_status(self, provider_message_id: str, status: str, at: str | None, error: str | None) -> None:
        self.db.execute("INSERT OR REPLACE INTO statuses VALUES (?, ?, ?, ?)", (provider_message_id, status, at, error))
        capture.record("status", ids={"provider_message_id": provider_message_id},
                       payload={"status": status, "at": at, "error": error})

    def has_records(self, message_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM records WHERE message_id = ? LIMIT 1", (message_id,)).fetchone() is not None

    def latest_lot(self, chat_id: str, at: datetime, not_message: str) -> dict | None:
        """DEC-225: the chat's latest lot (a record holding `lot`) from a message sent at or before `at`, not that
        message: by the moment each was sent, then the order they were kept (pictures sent in the same second)."""
        row = self.db.execute(
            "SELECT r.body FROM records r JOIN messages m ON m.message_id = r.message_id WHERE m.chat_id = ? "
            "AND m.message_id != ? AND julianday(m.sent_at) <= julianday(?) AND json_extract(r.body, '$.lot') IS NOT NULL "
            "ORDER BY julianday(m.sent_at) DESC, m.rowid DESC LIMIT 1", (chat_id, not_message, at.isoformat())).fetchone()
        return json.loads(row["body"]) if row else None

    def lot_rows(self, lot_id: str) -> list[dict]:
        """A lot's rows: the item records tied to it (DEC-091), in the order they were kept."""
        return [json.loads(r["body"]) for r in self.db.execute(
            "SELECT body FROM records WHERE json_extract(body, '$.lot_id') = ? AND "
            "json_extract(body, '$.item_index') IS NOT NULL ORDER BY rowid", (lot_id,))]

    def chat_messages_between(self, chat_id: str, start: datetime, end: datetime) -> list[Message]:
        """The chat's messages sent from `start` to `end`, both included, oldest first (DEC-225)."""
        rows = self.db.execute("SELECT body FROM messages WHERE chat_id = ? AND julianday(sent_at) >= julianday(?) "
                               "AND julianday(sent_at) <= julianday(?) ORDER BY julianday(sent_at), rowid",
                               (chat_id, start.isoformat(), end.isoformat())).fetchall()
        return [Message.model_validate_json(r["body"]) for r in rows]

    def records_for(self, message_id: str) -> list[dict]:
        return [json.loads(r["body"]) for r in
                self.db.execute("SELECT body FROM records WHERE message_id = ?", (message_id,))]

    def record(self, record_id: str) -> dict | None:
        row = self.db.execute("SELECT body FROM records WHERE record_id = ?", (record_id,)).fetchone()
        return json.loads(row["body"]) if row else None

    def records_with(self, field: str) -> list[tuple[str, dict]]:
        """(chat, record) for every record whose `field` is set, with its message's chat."""
        rows = self.db.execute("SELECT m.chat_id, r.body FROM records r JOIN messages m ON m.message_id = r.message_id "
                               "WHERE json_extract(r.body, ?) IS NOT NULL", (f"$.{field}",))
        return [(row["chat_id"], json.loads(row["body"])) for row in rows]

    def save_records(self, records: list[dict]) -> None:
        """Insert or replace; a changed record is written to the sheet again."""
        now = _now()
        self.db.executemany(
            "INSERT INTO records (record_id, message_id, body, updated_at, synced_at) VALUES (?, ?, ?, ?, NULL) "
            "ON CONFLICT (record_id) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at, "
            "synced_at = NULL",
            [(r["record_id"], r["message_id"], json.dumps(r, ensure_ascii=False, default=str), now)
             for r in records])
        for r in records:  # every version of every record, never overwritten in the capture
            capture.record("record_version", ids={"record_id": r["record_id"], "message_id": r["message_id"]}, payload=r)

    def unsynced_records(self) -> list[dict]:
        return [json.loads(r["body"]) for r in
                self.db.execute("SELECT body FROM records WHERE synced_at IS NULL ORDER BY updated_at")]

    def mark_synced(self, record_ids: list[str]) -> None:
        now = _now()
        self.db.executemany("UPDATE records SET synced_at = ? WHERE record_id = ?", [(now, i) for i in record_ids])

    # --- the webhook watchdog's reads (purchase_agent/watchdog.py) --------------------------------------------------

    def last_event_at(self, kinds: tuple[str, ...] | None = None, mentions: tuple[str, ...] = ()):
        """When the latest webhook event arrived (of these kinds), as a moment; None when there is none. mentions: only
        events whose body names one of these (a number's or an account's id), or names no account at all."""
        where, args = _event_filter(kinds, mentions)
        rows = [_moment(r[0]) for r in self.db.execute(f"SELECT received_at FROM events{where} ORDER BY id DESC LIMIT 50",
                                                       args)]
        return max(rows) if rows else None

    def sent_since(self, since) -> list:
        """The moments messages went (sent), since then."""
        rows = self.db.execute("SELECT sent_at FROM outbox WHERE status = 'sent' AND sent_at IS NOT NULL "
                               "ORDER BY rowid DESC LIMIT 300")
        return [t for t in (_moment(r[0]) for r in rows) if t >= since]

    def account_events(self, since, mentions: tuple[str, ...] = ()) -> list[tuple]:
        """(moment, name) of Meta's account events (account_update) since then; mentions as in last_event_at."""
        from purchase_agent.watchdog import account_event_names
        out = []
        where, args = _event_filter(None, mentions)
        for r in self.db.execute(f"SELECT received_at, body FROM events{where}{' AND' if where else ' WHERE'} "
                                 "body LIKE '%account_update%' ORDER BY id DESC LIMIT 50", args):
            at = _moment(r[0])
            if at >= since:
                out += [(at, name) for name in account_event_names(r[1])]
        return out

    # --- gaps: values a price source lacks, one row each however many offers wait on it --------------------------

    def add_gap(self, gap: dict, offer: str, at: str) -> None:
        """Count an offer against a gap (gap: key and what it is); the gap's row is written again."""
        row = self.db.execute("SELECT body FROM gaps WHERE key = ?", (gap["key"],)).fetchone()
        body = json.loads(row["body"]) if row else {**gap, "first_seen": at, "offers": []}
        if offer not in body["offers"]:
            body["offers"].append(offer)
        body["last_seen"] = max(body.get("last_seen") or at, at)
        body.pop("closed_at", None)  # seen again: open again
        self.db.execute("INSERT INTO gaps (key, body, synced_at) VALUES (?, ?, NULL) "
                        "ON CONFLICT(key) DO UPDATE SET body = excluded.body, synced_at = NULL",
                        (gap["key"], json.dumps(body)))

    def gaps(self, unsynced_only: bool = False) -> list[dict]:
        q = "SELECT body FROM gaps" + (" WHERE synced_at IS NULL" if unsynced_only else "") + " ORDER BY key"
        return [json.loads(r["body"]) for r in self.db.execute(q)]

    def close_gap(self, key: str, at: str) -> None:
        """The source holds the value now: its row says so, written once more."""
        row = self.db.execute("SELECT body FROM gaps WHERE key = ?", (key,)).fetchone()
        if row and not json.loads(row["body"]).get("closed_at"):
            body = {**json.loads(row["body"]), "closed_at": at}
            self.db.execute("UPDATE gaps SET body = ?, synced_at = NULL WHERE key = ?", (json.dumps(body), key))

    def mark_gaps_synced(self, keys: list[str]) -> None:
        now = _now()
        self.db.executemany("UPDATE gaps SET synced_at = ? WHERE key = ?", [(now, k) for k in keys])

    # --- conversation state (B2) ----------------------------------------------------------------------

    def takeover_until(self, chat_id: str) -> str | None:
        """The later of the chat's own pause and a pause on every chat."""
        rows = self.db.execute("SELECT takeover_until FROM chats WHERE chat_id IN (?, '*')", (chat_id,)).fetchall()
        return max((r[0] for r in rows if r[0]), default=None)

    def set_takeover(self, chat_id: str, until: str) -> None:
        self.db.execute("INSERT INTO chats (chat_id, takeover_until, updated_at) VALUES (?, ?, ?) ON CONFLICT "
                        "(chat_id) DO UPDATE SET takeover_until = excluded.takeover_until, updated_at = excluded.updated_at",
                        (chat_id, until, _now()))
        capture.record("takeover", ids={"chat_id": chat_id}, payload={"until": until})

    def buyer_holds(self) -> dict[str, dict]:
        """Every chat a person has had (buyer_has_it), by chat: its state, since, the note last read and its verdict."""
        return {r["chat_id"]: dict(r) for r in self.db.execute("SELECT * FROM buyer_holds")}

    def set_buyer_hold(self, chat_id: str, state: str, since: str, at: str, note: str | None = None,
                       verdict: str | None = None) -> None:
        self.db.execute("INSERT INTO buyer_holds (chat_id, state, since, note, verdict, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT (chat_id) DO UPDATE SET state = excluded.state, since = excluded.since, "
                        "note = excluded.note, verdict = excluded.verdict, updated_at = excluded.updated_at",
                        (chat_id, state, since, note, verdict, at))
        capture.record("buyer_hold", ids={"chat_id": chat_id}, payload={"state": state, "since": since, "verdict": verdict})

    def set_quiet(self, chat_id: str, seconds: int) -> None:
        """How long the trader must be quiet before the agent answers this chat, decided from their newest message."""
        self.db.execute("INSERT INTO chats (chat_id, quiet_seconds, updated_at) VALUES (?, ?, ?) ON CONFLICT (chat_id) "
                        "DO UPDATE SET quiet_seconds = excluded.quiet_seconds, updated_at = excluded.updated_at",
                        (chat_id, seconds, _now()))
        capture.record("quiet_wait", ids={"chat_id": chat_id}, metrics={"seconds": seconds})

    def quiet_seconds(self, chat_id: str) -> int | None:
        row = self.db.execute("SELECT quiet_seconds FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return row[0] if row else None

    def set_hold(self, chat_id: str, kind: str, message_id: str) -> None:
        """A holding reply of this kind is due, quoting this message (a later one of the same kind replaces it)."""
        self.db.execute("INSERT INTO holds (chat_id, kind, message_id) VALUES (?, ?, ?) ON CONFLICT (chat_id, kind) "
                        "DO UPDATE SET message_id = excluded.message_id", (chat_id, kind, message_id))
        capture.record("hold", ids={"chat_id": chat_id, "message_id": message_id}, payload={"kind": kind})

    def clear_holds(self, chat_id: str | None) -> None:
        """No holding reply due in this chat any more (None: in any chat)."""
        if chat_id is None:
            self.db.execute("DELETE FROM holds")
        else:
            self.db.execute("DELETE FROM holds WHERE chat_id = ?", (chat_id,))

    def holds_due(self) -> dict[str, dict[str, str]]:
        """Chat → kind → the trader message its holding reply quotes, in the order the messages came."""
        out: dict[str, dict[str, str]] = {}
        for r in self.db.execute("SELECT h.chat_id, h.kind, h.message_id FROM holds h LEFT JOIN messages m "
                                 "ON m.message_id = h.message_id ORDER BY julianday(m.sent_at)"):
            out.setdefault(r[0], {})[r[1]] = r[2]
        return out

    def last_window_at(self, chat_id: str) -> str | None:
        """When the chat's 24-hour window last opened: its latest inbound message; in a group (DEC-129), any member's,
        an NJT buyer's (kept as an echo) too."""
        if not chat_id.startswith("group:"):
            return self.last_inbound_at(chat_id)
        row = self.db.execute("SELECT sent_at FROM messages WHERE chat_id = ? AND direction IN ('inbound', 'echo') "
                              "ORDER BY julianday(sent_at) DESC LIMIT 1", (chat_id,)).fetchone()
        return row[0] if row else None

    def last_inbound_at(self, chat_id: str) -> str | None:
        """The chat's newest inbound message time, as stored: the newest by the moment it was sent."""
        row = self.db.execute("SELECT sent_at FROM messages WHERE chat_id = ? AND direction = 'inbound' "
                              "ORDER BY julianday(sent_at) DESC LIMIT 1", (chat_id,)).fetchone()
        return row[0] if row else None

    def last_inbound_before(self, chat_id: str, at: datetime) -> str | None:
        """The chat's newest inbound message time at or before a moment, as stored (DEC-222: what a reply answers)."""
        row = self.db.execute("SELECT sent_at FROM messages WHERE chat_id = ? AND direction = 'inbound' "
                              "AND julianday(sent_at) <= julianday(?) ORDER BY julianday(sent_at) DESC LIMIT 1",
                              (chat_id, at.isoformat())).fetchone()
        return row[0] if row else None

    def inbound_since(self, chat_id: str, since: str) -> list[Message]:
        """The chat's inbound messages sent after `since` (ISO), oldest first, by the moment each was sent: a trader's
        answer kept in UTC comes after our question kept in local time."""
        rows = self.db.execute("SELECT body FROM messages WHERE chat_id = ? AND direction = 'inbound' AND "
                               "julianday(sent_at) > julianday(?) ORDER BY julianday(sent_at)", (chat_id, since))
        return [Message.model_validate_json(r["body"]) for r in rows]

    def save_offer(self, offer_id: str, chat_id: str, thread_id: str, status: str, record: dict, state: dict) -> None:
        now = _now()
        self.db.execute(
            "INSERT INTO offers (offer_id, chat_id, thread_id, status, body, state, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (offer_id) DO UPDATE SET status = excluded.status, "
            "body = excluded.body, state = excluded.state, updated_at = excluded.updated_at",
            (offer_id, chat_id, thread_id, status, json.dumps(record, ensure_ascii=False, default=str),
             json.dumps(state), now, now))
        capture.record("offer_version", ids={"offer_id": offer_id, "chat_id": chat_id, "thread_id": thread_id},
                       payload={"status": status, "record": record, "state": state})

    def offers(self, chat_id: str | None = None, statuses: tuple[str, ...] = ("open",)) -> list[dict]:
        """Offers as {offer_id, chat_id, thread_id, status, record, state}, oldest first."""
        marks = ",".join("?" * len(statuses))
        sql = f"SELECT * FROM offers WHERE status IN ({marks})" + (" AND chat_id = ?" if chat_id else "")
        rows = self.db.execute(sql + " ORDER BY created_at, offer_id", (*statuses, *([chat_id] if chat_id else [])))
        return [{"offer_id": r["offer_id"], "chat_id": r["chat_id"], "thread_id": r["thread_id"], "status": r["status"],
                 "record": json.loads(r["body"]), "state": json.loads(r["state"])} for r in rows]

    def chats_with_offers(self, statuses: tuple[str, ...]) -> list[str]:
        marks = ",".join("?" * len(statuses))
        return [r[0] for r in self.db.execute(f"SELECT DISTINCT chat_id FROM offers WHERE status IN ({marks})", statuses)]

    def add_outgoing(self, row: dict) -> None:
        self.db.execute("INSERT OR IGNORE INTO outbox (reply_id, chat_id, phone, offer_ids, action, mode, text, status, "
                        "detail, created_at, label_numbers, reply_to) VALUES (:reply_id, :chat_id, :phone, :offer_ids, :action, "
                        ":mode, :text, :status, :detail, :created_at, :label_numbers, :reply_to)",
                        {**row, "offer_ids": json.dumps(row["offer_ids"]), "label_numbers": json.dumps(row.get("label_numbers") or []),
                         "reply_to": row.get("reply_to")})
        capture.record("reply_drafted", ids={"reply_id": row["reply_id"], "chat_id": row["chat_id"]}, payload=row)

    def outgoing(self, statuses: tuple[str, ...], chat_id: str | None = None) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        sql = f"SELECT * FROM outbox WHERE status IN ({marks})" + (" AND chat_id = ?" if chat_id else "")
        rows = self.db.execute(sql + " ORDER BY created_at", (*statuses, *([chat_id] if chat_id else [])))
        return [{**dict(r), "offer_ids": json.loads(r["offer_ids"])} for r in rows]

    def update_outgoing(self, reply_id: str, **fields) -> None:
        """Change a reply's fields; it is written to the Approve Replies tab again."""
        sets = ", ".join(f"{k} = :{k}" for k in fields)
        self.db.execute(f"UPDATE outbox SET {sets}, synced_at = NULL WHERE reply_id = :reply_id",
                        {**fields, "reply_id": reply_id})
        capture.record("reply_updated", ids={"reply_id": reply_id}, payload=fields)

    def claim(self, reply_id: str, statuses: tuple[str, ...]) -> bool:
        """Mark a reply as being sent, only if it is still in one of these states: one run sends it, once."""
        marks = ",".join("?" * len(statuses))
        cur = self.db.execute(f"UPDATE outbox SET status = 'sending', attempts = attempts + 1, synced_at = NULL "
                              f"WHERE reply_id = ? AND status IN ({marks})", (reply_id, *statuses))
        if cur.rowcount == 1:
            capture.record("reply_updated", ids={"reply_id": reply_id}, payload={"status": "sending"})
        return cur.rowcount == 1

    def outgoing_by_id(self, message_id: str) -> dict | None:
        """The reply a provider message id (or our own client id) belongs to."""
        row = self.db.execute("SELECT * FROM outbox WHERE provider_message_id = ? OR reply_id = ?",
                              (message_id, message_id)).fetchone()
        return {**dict(row), "offer_ids": json.loads(row["offer_ids"])} if row else None

    def unsynced_outgoing(self) -> list[dict]:
        return [{**dict(r), "offer_ids": json.loads(r["offer_ids"])} for r in
                self.db.execute("SELECT * FROM outbox WHERE synced_at IS NULL AND mode != 'auto' ORDER BY created_at")]

    def outgoing_to_archive(self, before: datetime, statuses: tuple[str, ...]) -> list[str]:
        """Drafts on the sheet that are done (statuses), made before `before`, whose row hasn't moved yet."""
        marks = ",".join("?" * len(statuses))
        return [r[0] for r in self.db.execute(
            f"SELECT reply_id FROM outbox WHERE mode != 'auto' AND archived_at IS NULL AND synced_at IS NOT NULL "
            f"AND status IN ({marks}) AND julianday(created_at) < julianday(?) ORDER BY created_at",
            (*statuses, before.isoformat()))]

    def archive_outgoing(self, reply_ids: list[str]) -> None:
        now = _now()
        self.db.executemany("UPDATE outbox SET archived_at = ? WHERE reply_id = ?", [(now, i) for i in reply_ids])

    def mark_outgoing_synced(self, reply_ids: list[str]) -> None:
        now = _now()
        self.db.executemany("UPDATE outbox SET synced_at = ? WHERE reply_id = ?", [(now, i) for i in reply_ids])

    # --- pushes (B3) ------------------------------------------------------------------------------------

    def add_push(self, row: dict) -> None:
        self.db.execute("INSERT INTO pushes (push_id, chat_id, trader, req_ids, summary, more, template, category, "
                        "status, created_at, lines, label_numbers, cost_inr) VALUES (:push_id, :chat_id, :trader, :req_ids, "
                        ":summary, :more, :template, :category, :status, :created_at, :lines, :label_numbers, :cost_inr)",
                        {**row, "req_ids": json.dumps(row["req_ids"]), "lines": json.dumps(row.get("lines") or []),
                         "label_numbers": json.dumps(row.get("label_numbers") or []), "cost_inr": row.get("cost_inr")})
        capture.record("push_planned", ids={"push_id": row["push_id"], "chat_id": row["chat_id"]}, payload=row)

    def update_push(self, push_id: str, **fields) -> None:
        sets = ", ".join(f"{k} = :{k}" for k in fields)
        self.db.execute(f"UPDATE pushes SET {sets}, synced_at = NULL WHERE push_id = :push_id", {**fields, "push_id": push_id})
        capture.record("push_updated", ids={"push_id": push_id}, payload=fields)

    def claim_push(self, push_id: str, column: str, statuses: tuple[str | None, ...]) -> bool:
        """Mark a push (status) or its follow-up (follow_up) as being sent, only from these states."""
        known = [s for s in statuses if s is not None]
        cond = " OR ".join([f"{column} IN ({','.join('?' * len(known))})"] * bool(known) + [f"{column} IS NULL"] * (None in statuses))
        cur = self.db.execute(f"UPDATE pushes SET {column} = 'sending', synced_at = NULL WHERE push_id = ? AND ({cond})",
                              (push_id, *known))
        if cur.rowcount == 1:
            capture.record("push_updated", ids={"push_id": push_id}, payload={column: "sending"})
        return cur.rowcount == 1

    def claim_push_run(self, slot: str, at: str) -> bool:
        """DEC-096: a scheduled run, once: False when it has already been run (or another process took it)."""
        return self.db.execute("INSERT OR IGNORE INTO push_runs (slot, ran_at) VALUES (?, ?)", (slot, at)).rowcount == 1

    def push_run(self, slot: str) -> str | None:
        row = self.db.execute("SELECT ran_at FROM push_runs WHERE slot = ?", (slot,)).fetchone()
        return row["ran_at"] if row else None

    def set_push_run(self, slot: str, at: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO push_runs (slot, ran_at) VALUES (?, ?)", (slot, at))

    def inbound_times(self, since: str) -> list[tuple[str, str]]:
        """(chat, time) of every inbound message sent after `since` (ISO), by the moment each was sent."""
        rows = self.db.execute("SELECT chat_id, sent_at FROM messages WHERE direction = 'inbound' AND "
                               "julianday(sent_at) > julianday(?)", (since,)).fetchall()
        return [(r["chat_id"], r["sent_at"]) for r in rows]

    def pushes(self, where: str = "1", args: tuple = ()) -> list[dict]:
        rows = self.db.execute(f"SELECT * FROM pushes WHERE {where} ORDER BY created_at", args)
        return [{**dict(r), "req_ids": json.loads(r["req_ids"]), "lines": json.loads(r["lines"] or "[]"),
                 "label_numbers": json.loads(r["label_numbers"] or "[]")} for r in rows]

    def template_recipients_since(self, since: str = "") -> dict[str, str]:
        """The chats sent a template (a push or its follow-up, sent or maybe sent) since a time, each with its latest
        send: Meta's messaging limit counts different people in a rolling 24 hours (DEC-101)."""
        rows = self.db.execute(
            "SELECT chat_id, MAX(t) FROM (SELECT chat_id, COALESCE(sent_at, created_at) AS t FROM pushes "
            "WHERE status IN ('sent', 'unconfirmed') UNION ALL SELECT chat_id, follow_up_at FROM pushes "
            "WHERE follow_up IN ('sent', 'unconfirmed')) WHERE t >= ? GROUP BY chat_id", (since,)).fetchall()
        return {r[0]: r[1] for r in rows}

    def unsynced_pushes(self) -> list[dict]:
        return self.pushes("synced_at IS NULL AND status != 'dry_run'")

    def mark_pushes_synced(self, push_ids: list[str]) -> None:
        now = _now()
        self.db.executemany("UPDATE pushes SET synced_at = ? WHERE push_id = ?", [(now, i) for i in push_ids])

    def add_opt_out(self, phone: str, at: str) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO opt_outs (phone, at) VALUES (?, ?)", (phone, at))
        capture.record("opt_out", ids={"chat_id": phone}, payload={"at": at, "new": cur.rowcount == 1})
        return cur.rowcount == 1

    def opted_out(self) -> dict[str, str]:
        """Who sent STOP, and when."""
        return {r[0]: r[1] for r in self.db.execute("SELECT phone, at FROM opt_outs")}

    # --- memory (design 24 Nov 2026) -----------------------------------------------------------------------------

    def memory_facts(self, trader_key: str, now: str) -> list[dict]:
        """The trader's facts still valid at `now` (ISO): not ended, not expired; oldest first."""
        rows = self.db.execute("SELECT * FROM memory_facts WHERE trader_key = ? AND ended_at IS NULL "
                               "ORDER BY julianday(said_at)", (trader_key,)).fetchall()
        when = datetime.fromisoformat(now)
        return [dict(r) for r in rows if not r["expires_at"] or datetime.fromisoformat(r["expires_at"]) > when]

    def memory_history(self, trader_key: str) -> list[dict]:
        """Every fact ever kept for the trader, ended and expired ones too, oldest first."""
        return [dict(r) for r in self.db.execute("SELECT * FROM memory_facts WHERE trader_key = ? ORDER BY julianday(said_at)",
                                                 (trader_key,))]

    def chat_name(self, chat_id: str) -> str | None:
        """The name the chat's latest inbound message came with (the sender's own name on WhatsApp)."""
        row = self.db.execute("SELECT json_extract(body, '$.chat_name') FROM messages WHERE chat_id = ? AND "
                              "direction = 'inbound' ORDER BY julianday(sent_at) DESC LIMIT 1", (chat_id,)).fetchone()
        return row[0] if row else None

    def memory_keys_for(self, kind: str, subject: str, value: str) -> list[str]:
        """The traders holding a fact (which trader gave this number as theirs too)."""
        rows = self.db.execute("SELECT DISTINCT trader_key FROM memory_facts WHERE kind = ? AND subject = ? AND value = ? "
                               "AND ended_at IS NULL ORDER BY trader_key", (kind, subject, value)).fetchall()
        return [r["trader_key"] for r in rows]

    def add_memory_fact(self, row: dict, chat_id: str | None = None) -> None:
        self.db.execute(f"INSERT OR IGNORE INTO memory_facts ({', '.join(MEMORY_COLUMNS)}) "
                        f"VALUES ({', '.join(':' + c for c in MEMORY_COLUMNS)})",
                        {c: row.get(c) or (0 if c in MEMORY_COUNTERS else None) for c in MEMORY_COLUMNS})
        capture.record("memory_changed", ids={"chat_id": chat_id, "message_id": row.get("source_message_id")},
                       payload={"change": "add", **{c: row.get(c) for c in MEMORY_COLUMNS}})

    def end_memory_fact(self, fact_id: str, at: str, by: str, chat_id: str | None = None) -> None:
        self.db.execute("UPDATE memory_facts SET ended_at = ?, ended_by = ? WHERE fact_id = ? AND ended_at IS NULL",
                        (at, by, fact_id))
        capture.record("memory_changed", ids={"chat_id": chat_id}, payload={"change": "end", "fact_id": fact_id,
                                                                            "at": at, "by": by})

    def memory_facts_of_kind(self, kind: str) -> list[dict]:
        """Every trader's facts of one kind not ended, oldest first."""
        return [dict(r) for r in self.db.execute("SELECT * FROM memory_facts WHERE kind = ? AND ended_at IS NULL "
                                                 "ORDER BY julianday(said_at)", (kind,))]

    def open_promises(self, now: str) -> list[dict]:
        """Every trader's promises still open (not ended, not expired), oldest first."""
        when = datetime.fromisoformat(now)
        rows = self.db.execute("SELECT * FROM memory_facts WHERE kind = 'promise' AND ended_at IS NULL "
                               "ORDER BY julianday(said_at)").fetchall()
        return [dict(r) for r in rows if not r["expires_at"] or datetime.fromisoformat(r["expires_at"]) > when]

    def mark_reminded(self, fact_id: str, at: str, how: str, count: bool = True, expires_at: str | None = None) -> None:
        """A promise's reminder used: counted once (before anything goes), its promise kept until expires_at (after
        its last reminder). count False: only the outcome, recorded."""
        if count:
            self.db.execute("UPDATE memory_facts SET reminded_at = ?, reminders = reminders + 1, "
                            "expires_at = COALESCE(?, expires_at) WHERE fact_id = ?", (at, expires_at, fact_id))
        capture.record("memory_changed", ids={"fact_id": fact_id},
                       payload={"change": "reminded" if count else "reminder outcome", "at": at, "how": how})

    def memory_trader_keys(self) -> list[str]:
        return [r["trader_key"] for r in self.db.execute("SELECT DISTINCT trader_key FROM memory_facts ORDER BY trader_key")]

    def memory_card_written(self, trader_key: str) -> str | None:
        row = self.db.execute("SELECT text FROM memory_cards WHERE trader_key = ?", (trader_key,)).fetchone()
        return row["text"] if row else None

    def set_memory_card(self, trader_key: str, text: str, at: str) -> None:
        self.db.execute("INSERT INTO memory_cards (trader_key, text, written_at) VALUES (?, ?, ?) ON CONFLICT (trader_key) "
                        "DO UPDATE SET text = excluded.text, written_at = excluded.written_at", (trader_key, text, at))

    def memory_runs(self) -> dict[str, dict]:
        return {r["chat_id"]: dict(r) for r in self.db.execute("SELECT * FROM memory_runs").fetchall()}

    def memory_run(self, chat_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM memory_runs WHERE chat_id = ?", (chat_id,)).fetchone()
        return dict(row) if row else None

    def set_memory_run(self, chat_id: str, covered_until: str | None, at: str, failures: int = 0) -> None:
        self.db.execute("INSERT INTO memory_runs (chat_id, covered_until, updated_at, failures) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (chat_id) DO UPDATE SET covered_until = excluded.covered_until, "
                        "updated_at = excluded.updated_at, failures = excluded.failures",
                        (chat_id, covered_until, at, failures))

    def last_inbound_by_chat(self) -> dict[str, str]:
        """Each chat's newest inbound message time (ISO, as stored), the newest by the moment it was sent."""
        rows = self.db.execute("SELECT chat_id, sent_at AS last, MAX(julianday(sent_at)) FROM messages "
                               "WHERE direction = 'inbound' GROUP BY chat_id").fetchall()
        return {r["chat_id"]: r["last"] for r in rows}

    def offer_activity(self, chat_id: str, since: str) -> tuple[str | None, int]:
        """A chat's newest offer time and how many offer threads began since `since` (ISO)."""
        row = self.db.execute("SELECT MAX(created_at) AS last FROM offers WHERE chat_id = ?", (chat_id,)).fetchone()
        recent = self.db.execute("SELECT COUNT(DISTINCT thread_id) AS n FROM offers WHERE chat_id = ? AND created_at >= ?",
                                 (chat_id, since)).fetchone()
        return (row["last"] if row else None), (recent["n"] if recent else 0)

    def waiting_on_us(self, chat_id: str) -> list[dict]:
        """The chat's questions waiting on a person (our "team will get back"): the Trader Questions rows still open."""
        rows = self.db.execute("SELECT kind, summary, created_at FROM asks WHERE chat_id = ? AND status = 'needs_reply' "
                               "ORDER BY created_at", (chat_id,)).fetchall()
        return [dict(r) for r in rows]

    def add_trader_update(self, message_id: str, phone: str, at: str, fields: dict, note: str, prompt_version: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO trader_updates (message_id, phone, at, fields, note, prompt_version) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (message_id, phone, at, json.dumps(fields), note, prompt_version))
        capture.record("profile_change", ids={"message_id": message_id, "chat_id": phone},
                       payload={"at": at, "fields": fields, "note": note, "prompt_version": prompt_version})

    def has_trader_update(self, phone: str, note_start: str) -> bool:
        """A Traders-tab update of this kind (its note's start) was ever made for the number."""
        return self.db.execute("SELECT 1 FROM trader_updates WHERE phone = ? AND note LIKE ? LIMIT 1",
                               (phone, note_start + "%")).fetchone() is not None

    def unsynced_trader_updates(self) -> list[dict]:
        rows = self.db.execute("SELECT * FROM trader_updates WHERE synced_at IS NULL ORDER BY at").fetchall()
        return [{**dict(r), "fields": json.loads(r["fields"])} for r in rows]

    def mark_trader_updates_synced(self, message_ids: list[str]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.db.executemany("UPDATE trader_updates SET synced_at = ? WHERE message_id = ?", [(now, i) for i in message_ids])

    def unsynced_opt_outs(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM opt_outs WHERE synced_at IS NULL")]

    def mark_opt_outs_synced(self, phones: list[str]) -> None:
        now = _now()
        self.db.executemany("UPDATE opt_outs SET synced_at = ? WHERE phone = ?", [(now, p) for p in phones])
