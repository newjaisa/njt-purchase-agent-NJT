"""Outcome rules and tab routing (spec §9, §14): what processing found in, the outcome and tab out.

Every record appears in the Offers Log; `tab` says where else it appears. Rule 8 (unclear_after_ask) and
the Lost tab come from the conversation layer (njt/conversation.py), which sets a record's outcome, tab and
offer_status as the negotiation moves.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from purchase_agent.njt import plain
from purchase_agent.njt.specs import words as specs_words

OFFERS_LOG, WINNING, LOST, ESCALATIONS, LOTS = "Offers Log", "Winning", "Lost", "Escalations", "Lots"
DOCUMENTS = {"pdf", "spreadsheet"}  # stock lists: one the agent didn't read (switched off, file missing) goes to a buyer
BAREBONE = "barebone_stated"  # DEC-241: a barebone or without processor, in the trader's words: a buyer prices it
VALIDATION = {"llm_low_confidence", "price_out_of_range",  # rule 3: flags that send an item to a human
              BAREBONE}
# A stock list that couldn't be read into items (spec §13): a buyer opens the file
DOCUMENT_PROBLEMS = {"pdf_no_items", "spreadsheet_no_items", "document_too_large", "document_unreadable"}


@dataclass(frozen=True)
class Rules:
    tolerance_pct: float
    large_lot_qty: int
    large_lot_value_inr: float
    large_first: bool = False  # DEC-188: decide.large_lot_first facts: a large lot before any question (rule 7)
    max_ratio: float | None = None  # DEC-237: decide.max_ratio_to_counter: a price this far above target, a person
    deal_terms: frozenset[str] = frozenset()  # DEC-244: what a barebone is asked before a buyer prices it

    @classmethod
    def from_settings(cls, s) -> Rules:
        return cls(s.pricing.tolerance_pct, s.decide["large_lot_qty"], s.decide["large_lot_value_inr"],
                   (s.decide.get("large_lot_first") or "collect") == "facts", s.decide.get("max_ratio_to_counter"),
                   deal_terms(s))


def deal_terms(s) -> frozenset[str]:
    """DEC-244: the deal terms a barebone is asked (DEC-154's deal-breakers, decide.ask_first: the rate, grade and
    working, GST, quantity), never what the item is: a buyer prices it from them."""
    return frozenset(s.decide.get("ask_first") or ()) - {"which_model"}


class Decision(NamedTuple):
    outcome: str
    tab: str  # the tab besides the Offers Log; OFFERS_LOG when it appears there only


def _large(qty, unit_price_inr, rules: Rules) -> bool:
    """Spec §9 rule 9: over decide.large_lot_qty units or decide.large_lot_value_inr in value."""
    return bool(qty) and (qty > rules.large_lot_qty or (unit_price_inr or 0) * qty > rules.large_lot_value_inr)


def far_off(flags, ratio: float | None, rules: Rules) -> str | None:
    """DEC-237 (9 Dec: a desktop was countered at a tenth of the trader's price, the pricing sheet's lowest price for a
    desktop with no RAM and no disk): a target no counter may come from, as the flag that says why. The sheet's
    lowest price (target_at_floor) is no price for the item; a price over decide.max_ratio_to_counter times the
    target says the target or the reading is wrong. None: the target can be countered."""
    if "target_at_floor" in flags:
        return "target_at_floor"
    if rules.max_ratio and ratio is not None and ratio > rules.max_ratio:
        return "price_far_above_target"
    return None


def decide(status: str, *, rules: Rules, flags=(), missing=(), ratio: float | None = None,
           qty: int | None = None, unit_price_inr: float | None = None, attachment_kind: str | None = None,
           usable_text: bool = False, demand_match: str | None = None) -> Decision:
    """Spec §9, first match wins. `status` is what processing found: attachment_linked, document_read,
    document_lot_price, document_not_offer, one of DOCUMENT_PROBLEMS, not_an_offer, deleted, needs_human, grade_b, or pricing's priced / incomplete / ask_njt /
    impossible_config.
    `demand_match` is njt/demand.py's result. An unknown status escalates: a record is never dropped."""
    if status == "attachment_linked":  # rule 1. If the caption held an offer, its records carry the outcome
        escalate = not usable_text or attachment_kind in DOCUMENTS
        return Decision("attachment_linked", ESCALATIONS if escalate else OFFERS_LOG)
    if status == "lot_quoted":  # DEC-091: a stock list is one lot, quoted as a whole for the buyer; no price to the trader
        return Decision("lot_quoted", LOTS)
    if status == "document_read":  # rule 1 for a stock list read into items: its rows carry the outcomes (§13)
        return Decision("attachment_linked", OFFERS_LOG)
    if status == "document_not_offer":  # paperwork (an invoice, e-way bill, ledger…), no offers: recorded only (DEC-048)
        return Decision("not_an_offer", OFFERS_LOG)
    if status == "document_lot_price":  # read, with one price for the whole list: a buyer compares it (DEC-026)
        return Decision("attachment_linked", ESCALATIONS)
    if status in DOCUMENT_PROBLEMS:  # §13: no items, too long or unreadable
        return Decision("needs_human", ESCALATIONS)
    if status in ("not_an_offer", "deleted"):  # rule 2: a deleted message has nothing to act on
        return Decision("not_an_offer", OFFERS_LOG)
    if status in ("needs_human", "grade_b") or (VALIDATION - {BAREBONE}) & set(flags):  # rule 3; Grade B (DEC-023)
        return Decision("needs_human", ESCALATIONS)
    if BAREBONE in flags:  # rule 3 too, once the trader has given the deal terms (DEC-244): then a buyer prices it
        return Decision("incomplete" if set(missing) & rules.deal_terms else "needs_human",
                        OFFERS_LOG if set(missing) & rules.deal_terms else ESCALATIONS)
    if status == "old_generation":  # DEC-201, DEC-210: a single i3 of 5th gen or older: NJT doesn't buy it
        return Decision("not_bought", OFFERS_LOG)
    if status == "ask_njt":  # rule 4
        return Decision("ask_njt", ESCALATIONS)
    if status == "impossible_config":  # rule 5, flagged impossible_config
        return Decision("needs_human", ESCALATIONS)
    if demand_match == "none":  # rule 6: every requirement row rules it out
        return Decision("not_in_demand", OFFERS_LOG)
    if rules.large_first and _large(qty, unit_price_inr, rules):
        # DEC-188 (23 Nov: a 500-unit offer went through three rounds of questions before reaching a buyer): with
        # large_lot_first facts (DEC-143), a large lot goes to a buyer before any question, priced or not
        return Decision("large_lot", ESCALATIONS)
    if status == "incomplete" or missing:  # rule 7: the agent asks (B2)
        return Decision("incomplete", OFFERS_LOG)
    if status == "reference_priced":  # a list row priced only by assuming what it left out: shown, never compared
        return Decision("reference_target", OFFERS_LOG)
    if status != "priced" or ratio is None:  # nothing to compare a price with
        return Decision("needs_human", ESCALATIONS)
    if _large(qty, unit_price_inr, rules):
        return Decision("large_lot", ESCALATIONS)  # rule 9: still priced, for the buyer
    if far_off(flags, ratio, rules):  # DEC-237: a target no counter or Winning may come from: a buyer prices it
        return Decision("needs_human", ESCALATIONS)
    if ratio <= 1:
        return Decision("at_or_below_target", WINNING)  # rule 10
    if ratio <= 1 + rules.tolerance_pct / 100:
        return Decision("near_target", WINNING)  # rule 11
    return Decision("above_band", OFFERS_LOG)  # rule 12: the agent counters at target (B2)


# --- Tabs (spec §14) --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Tab:
    name: str
    columns: tuple[str, ...]  # written by the agent on every run; the first is the hidden row key
    buyer_columns: tuple[str, ...] = ()  # written once, when the row is added; buyers edit them after


TABS = (
    # DEC-147: "channel" (DM or Group) goes last, so a sheet made before it only grows a column: after the agent's
    # columns where a tab has no buyer columns, else after those, written when the row is added (it never changes)
    Tab(OFFERS_LOG, ("offer_id", "received_at", "trader", "trader_phone", "source", "item", "config", "condition",
                     "gst_terms", "qty", "their_price", "target_price", "ratio", "requirement_ref", "outcome",
                     "status", "missing", "flags", "media_link", "message_ref", "target_grade_a", "target_as_is",
                     "our_counter", "spec_check", "channel", "price_source")),  # price_source after channel:
    # the sheet's header can only grow at its end (DEC-195: the ERP's price or the engine's, and why)
    Tab(WINNING, ("offer_id", "date", "trader", "trader_phone", "config", "condition", "qty", "their_price",
                  "our_target", "ratio", "requirement_ref"), ("status", "buyer", "notes", "channel")),
    Tab(LOST, ("offer_id", "date", "trader", "trader_phone", "config", "qty", "their_last_price",
               "our_last_counter", "target", "reason_lost", "requirement_ref", "channel")),
    Tab(ESCALATIONS, ("offer_id", "date", "trader", "reason", "summary", "media_link", "suggested_next_step"),
        ("assigned_buyer", "resolved", "channel")),
    # DEC-091: one row per lot, quoted as a whole; its lines and units are in the quotation workbook
    Tab(LOTS, ("lot_id", "date", "trader", "trader_phone", "lot", "units", "config_lines", "quote_as_is_lakh",
               "cash_lakh", "quote_grade_a_lakh", "avg_per_unit", "units_not_priced", "units_fit_to_purchase",
               "their_ask", "gst_terms", "full_lot", "latest_from_trader", "quotation", "file_link", "status"),
        ("decision", "our_offer", "notes", "channel")),
)

# Tabs the conversation layer keeps (spec §14), besides the records' tabs above
PENDING_REPLIES = Tab("Approve Replies", ("reply_id", "created", "trader_phone", "action", "mode", "draft_text",
                                          "status", "detail", "offers"), ("approve", "edited_text", "channel"))
# DEC-242 (9 Dec: new drafts sat below weeks of finished ones): finished rows, a day on, out of Approve Replies
PAST_REPLIES = Tab("Past Replies", PENDING_REPLIES.columns, PENDING_REPLIES.buyer_columns)
PAST_STATUSES = ("sent", "cancelled", "expired", "undelivered")  # done: nothing left for a buyer to do on the row
CONTROL = Tab("Control", ("control", "last_job_run", "pipeline_version", "sources_warning"), ("sending_enabled",))
# DEC-046's 80/20: messages that went out on their own vs work for a person, over the last 7 days
AUTONOMY = Tab("Autonomy", ("window", "agent_share", "by_the_agent", "for_a_person", "counters_approved",
                            "counters_approved_unchanged", "updated", "llm_replies_approved",
                            "llm_replies_approved_unchanged"))  # new columns go last (sheets extend)
# DEC-046: what traders asked that only a person can answer (and what the agent did about each question)
NEEDS_REPLY = Tab("Trader Questions", ("ask_id", "date", "trader", "trader_phone", "asked", "summary", "status",
                                       "agent_did"), ("handled", "notes", "channel"))
RENAMED = {"Pending Replies": PENDING_REPLIES.name, "Needs Reply": NEEDS_REPLY.name}  # 26 Oct: names buyers can tell apart
# 26 Oct: the note on each tab's first row, above its header (outputs.header_row), saying what the tab is for
NOTES = {
    OFFERS_LOG: "Every offer the agent has read, one row per offer, updated as the conversation moves. Status says who "
                "has the offer now and what it is waiting for. Config: what NJT's quotation template priced (type, "
                "processor, RAM, storage, screen, touch, working, graphics card), then the Grade A answers as the "
                "trader wrote them. Read only.",
    WINNING: "Offers at or within 5% of NJT's target, waiting for NJT to confirm. Set status to bought or dropped, and "
             "fill in the buyer and notes.",
    LOST: "Offers that ended without a deal: the trader declined, didn't reply, or wanted more than we offered. Read only.",
    ESCALATIONS: "Offers and messages a person must handle, with the reason and a suggested next step. Assign a buyer; "
                 "tick resolved when it's done.",
    LOTS: "Every lot a trader offered (a stock list file, a message listing more than 15 items, or one price for "
          "the whole batch), one row per lot, quoted as a whole: NJT's quote As Is (GST "
          "included), its cash equivalent and the Grade A quote, in lakhs. The quotation file has a line per config "
          "and a row per unit; switch a line to Grade A there. The agent offers the trader a price only once you "
          "approve it in Approve Replies: NJT's As Is quote when every unit is priced, or the offer you enter in "
          "our_offer.",
    "Approve Replies": "Messages the agent wrote that need a buyer's OK before they go: tick approve (edit the text first "
                       "if you like). A suggestion is for you to send yourself from the WhatsApp Business app.",
    "Past Replies": "Rows from Approve Replies that are done (sent, cancelled, expired or not delivered), moved here "
                    "a day after they were made, as they were. Read only.",
    "Trader Questions": "Questions from traders that only a person can answer. The agent has told the trader you'll get "
                        "back; reply from the WhatsApp Business app, then tick handled.",
    "Traders": "NJT's traders. Day to day: tick buyer_has_it while you handle a trader yourself (a call, the app), and "
               "write in memory_notes what was agreed; untick it to hand them back. memory is what the agent remembers. "
               "The agent messages only traders ticked opted_in, pilot and agent_enabled. auto_counter: counters may go "
               "without approval; lot_seller: every counter waits for approval; language: english or hinglish (blank "
               "follows the trader).",
    "FAQ": "NJT's frequently asked questions. When a trader asks one of these, the agent sends the answer as written "
           "here (a buyer approves it first while the FAQ answers are on approval). Tick active for a row to be used. "
           "Never a price, payment, PO or anything that commits NJT: such an answer is stopped and goes to a person.",
    "Trader Groups": "One row per trader's WhatsApp group (DEC-125). The agent writes in a group only when its row is "
                     "ticked agent_enabled and pilot; njt_members: NJT people in the group, numbers separated by "
                     "commas: their messages are a buyer's, never the trader's. trader_numbers: the trader's side. "
                     "Only numbers in these two columns are let into the group, and the agent answers only the "
                     "trader's side: anyone on neither list is recorded and passed to you (Escalations, Trader "
                     "Questions) until their number is added. paused_until: no agent message in the group before "
                     "then.",
    "Pushes": "Requirement messages sent to traders, the one follow-up, and their delivery and replies. Read only.",
    "Autonomy": "How much the agent handled on its own versus work for a person, today and over 7 days (aim: 80/20). "
                "Read only.",
    "PO Tracking": "Each To Purchase row: PO due 5 days after Date Added, goods due 10 days after; on time, late or "
                   "overdue. Read only.",
    "Control": "The agent's switch. Untick sending_enabled to stop every message at once; last_job_run shows the agent "
               "is running (updated at least every 5 minutes).",
}
ITEM_GROUPS = ("laptop", "desktop", "mac", "chromebook", "aio")  # DEC-096: what a trader deals in, for requirement messages
# people keep it, in the order buyers use it (26 Nov): who; day to day (buyer_has_it: a person has the trader; their
# note; what the agent remembers, DEC-164); the switches, set once (auto_counter: this trader's counters may go on their
# own, DEC-046; language: english or hinglish fixes the replies' language, blank follows them, DEC-056); what they deal
# in; the agent's own log. The agent finds columns by name, never by position
TRADERS = ("name", "phone", "buyer_has_it", "memory_notes", "memory", "agent_enabled", "opted_in", "auto_counter",
           "lot_seller", "language", *ITEM_GROUPS, "notes", "opted_in_at", "pilot")
TRADER_TICKS = ("buyer_has_it", "opted_in", "pilot", "agent_enabled", "lot_seller", "auto_counter", *ITEM_GROUPS)
FAQ_TAB = "FAQ"  # 26 Nov: NJT's own questions and answers; the agent sends an answer word for word when a row answers a trader
FAQ_COLUMNS = ("question", "answer", "answer_hinglish", "active")
TRADER_DROPDOWNS = {"language": ["english", "hinglish"]}  # DEC-096: picked, not typed
TRADER_GROUPS_TAB = "Trader Groups"  # DEC-125: one row per trader's group; made only with groups.enabled
TRADER_GROUPS = ("group_name", "group_id", "trader", "trader_numbers", "invite_link", "members_joined", "njt_members", "opted_in",
                 "pilot", "agent_enabled", "lot_seller", "auto_counter", *ITEM_GROUPS, "language", "paused_until",
                 "notes")  # ITEM_GROUPS: what the trader deals in, for requirement messages (DEC-096)
TRADER_GROUP_TICKS = ("opted_in", "pilot", "agent_enabled", "lot_seller", "auto_counter", *ITEM_GROUPS)
PUSHES = Tab("Pushes", ("push_id", "date", "trader", "trader_phone", "requirements", "template", "category", "status",
                        "detail", "follow_up", "replied", "delivery", "cost_inr", "channel"))  # new columns go last (sheets extend)
# DEC-245 (10 Dec: "new logs/offers/entries should be at top"): the logs, newest row on top, each with the column
# that dates a row; lists people keep (Traders, FAQ, Trader Groups) and the agent's own tables stay as they are
NEWEST_FIRST = {OFFERS_LOG: "received_at", WINNING: "date", LOST: "date", ESCALATIONS: "date", LOTS: "date",
                PENDING_REPLIES.name: "created", PAST_REPLIES.name: "created", NEEDS_REPLY.name: "date",
                PUSHES.name: "date"}

GROUP_UNLISTED = "group_member_unlisted"  # DEC-130: a group member on neither list of the group's row
_NEXT_STEP = {
    GROUP_UNLISTED: "Add their number to the group's row on Trader Groups (trader_numbers if they are the "
                    "trader's side, njt_members if NJT's), then handle this message yourself: the agent doesn't "
                    "go back to it",
    "attachment_linked": "Open it (the link) and reply to the trader yourself: the reason says what it is and why the "
                         "agent couldn't use it",
    "needs_human": "Check the message and what was read from it",
    "trader_email": "The trader wrote an email address (in the reason): note it on the Traders tab (memory_notes), "
                    "and reply to them yourself if it came with a request",  # DEC-176
    "mail_sent": "The trader says they sent, or will send, something by email: check the purchase inbox and reply "
                 "to them yourself",  # DEC-176
    "llm_low_confidence": "Check what was read from the message",
    "price_out_of_range": "Check the price: it is outside the plausible range",
    "barebone_stated": "The trader says it is a barebone or without processor: price it yourself and reply to the "
                       "trader",  # DEC-241
    "target_at_floor": "Our target is the pricing sheet's lowest price, not a price for this item: price it "
                       "yourself and reply to the trader",  # DEC-237
    "price_far_above_target": "Their price is far above our target: check the item and our target, then reply to "
                              "the trader yourself",  # DEC-237
    "impossible_config": "CPU and RAM don't go together: confirm with the trader",
    "ask_njt": "Not in the pricing sheet: price it by hand",
    "grade_b": "Grade B is not priced: a buyer decides",
    "large_lot": "Large lot: a buyer handles it (priced for reference); the trader's answers to the agent's questions "
                 "are in the chat",
    "unclear_after_ask": "The trader didn't answer the agent's question: follow up yourself",
    "needs_negotiation": "Negotiate with the trader yourself: their prices, our target and the most we can pay are "
                         "in the reason",
    "link_ambiguous": "An answer or revision fits more than one open offer: say which",
    "document_lot_price": "One price for the whole list: compare it with the rows' targets by hand",
    "lot_quoted": "Open the quotation on the Lots tab",
    "pdf_no_items": "No offer rows were read from the PDF: open it",
    "spreadsheet_no_items": "No offer rows were read from the spreadsheet: open it",
    "document_too_large": "Too long to read automatically: open the file",
    "document_unreadable": "The file couldn't be opened (damaged, password-protected or another format): open it",
}


ATTACHMENTS = {"photo": "Photo", "video": "Video", "voice": "Voice note", "pdf": "PDF", "spreadsheet": "Spreadsheet",
               "other": "File"}  # DEC-152: the summary of a row that is only an attachment


def channel_of(chat_id: str | None, chat: str | None = None) -> str:
    """DEC-147: where a row came from: "Group" (a trader's WhatsApp group: its chat id is guardrails.GROUP + Meta's
    group id) or "DM" (a one-to-one chat). A record from before chat ids were kept: by its chat's name ("group 1a2b3c")."""
    if chat_id:
        return "Group" if chat_id.startswith("group:") else "DM"
    return "Group" if (chat or "").startswith("group ") else "DM"


def _lifecycle(r: dict) -> str:
    """The offer status of spec §6.4, in words: as far as an offline run gets (the live run writes its stage)."""
    if r.get("offer_status"):
        return plain.status(r["offer_status"])
    if r["tab"] == WINNING:
        return plain.status("winning_pending_confirmation")
    if r["tab"] == ESCALATIONS:
        return plain.status("escalated")
    return plain.status("priced" if r["outcome"] == "above_band" else "new")


def _config(r: dict) -> str:
    """The template's inputs, then the Grade A answers (DEC-072: no columns of their own): what each means (DEC-073),
    or the trader's words, quoted, when no meaning was read."""
    checks = []
    for (key, (name, words)), raw in zip(plain.CHECKS.items(), ("paint", "display", "battery")):
        if meaning := words.get(r.get(key) or ""):
            checks.append(f"{name}: {meaning}")
        elif r.get(raw):
            checks.append(f'{name}: "{r[raw]}"')
    return " | ".join(filter(None, [r.get("sheet_labels") or "", *checks]))


def _row(r: dict) -> dict:
    """One record's values under every tab's column names."""
    when = r["sent_at"]
    flags = r["flags"].split(", ") if r["flags"] else []
    # The most specific reason: impossible_config or a validation flag over the plain outcome
    label = GROUP_UNLISTED if GROUP_UNLISTED in flags else next(  # who to add comes first (DEC-130)
        (x for x in (r["status"], *flags) if x in _NEXT_STEP and x != "needs_human"), r["outcome"])
    return {
        "offer_id": r.get("thread_id") or r["record_id"], "received_at": when, "date": when[:10], "trader": r.get("sender") or r["chat"],
        "trader_phone": r.get("sender_phone"), "source": r.get("attachment_kind") or "text", "item": r["item"],
        "summary": r["item"] or ATTACHMENTS.get(r.get("attachment_kind") or "", r.get("attachment_kind") or ""),
        "config": _config(r),
        "condition": plain.condition(r["condition"]), "gst_terms": plain.gst(r["gst_terms"]), "qty": r["qty"],
        "their_price": r["their_price_inr"], "target_price": r["target_inr"], "our_target": r["target_inr"],
        "their_last_price": r["their_price_inr"], "our_last_counter": r.get("last_counter_inr"),
        "target": r["target_inr"], "reason_lost": plain.lost(r.get("lost_reason")),
        "target_grade_a": r.get("target_grade_a_inr"), "target_as_is": r.get("target_as_is_inr"),
        "our_counter": r.get("last_counter_inr"),
        "ratio": round(r["ratio"], 3) if r["ratio"] is not None else None,
        "requirement_ref": r.get("requirement_ref") or "",
        "outcome": plain.outcome(r["outcome"]), "status": r.get("stage") or _lifecycle(r),
        "missing": plain.fields(r["missing"]), "flags": plain.flags(r["flags"]), "media_link": r["media_ref"],
        "message_ref": (f"{r['chat']} line {r['line_no']}" if r["line_no"] else r["message_id"])
                       + (f", page {r['page']}" if r.get("page") else "") + (f", sheet {r['sheet']}" if r.get("sheet") else "")
                       + (f", row {r['row']}" if r.get("row") else ""),
        "reason": f"{plain.outcome(label)}: {plain.clean(r['reason'])}" if r["reason"] else plain.outcome(label),
        "suggested_next_step": _NEXT_STEP.get(label, ""),
        "spec_check": specs_words(r.get("spec_check")), "channel": channel_of(r.get("chat_id"), r.get("chat")),
        "price_source": r.get("price_source") or "",
        **(_lot_row(r) if r.get("lot") else {}),
    }


def _lakh(rupees: float | None) -> float | None:
    return round(rupees / 100_000, 2) if rupees else None


def _lot_row(r: dict) -> dict:
    """DEC-091: a lot's row on the Lots tab, and its summary in the Offers Log."""
    lot = r["lot"]
    file = lot.get("quotation") or ""
    status = (f"quoted: {lot['lines'] - lot['lines_not_priced']} of {lot['lines']} lines priced"
              if lot["lines"] else "nothing read")
    if lot.get("units_not_read"):  # DEC-111: in the quotation, unpriced, for a person
        status += f"; {lot['units_not_read']} units not read as laptops or desktops: price by hand (see the quotation)"
    if not lot.get("units_match_file", True):
        status += f"; the file holds {lot['expected_units']} units, the quotation {lot['units']}: check it"
    if lot.get("lines_spec_mismatch"):  # DEC-095: the web check found specs these models never came with
        status += (f"; {lot['lines_spec_mismatch']} lines ({lot['units_spec_mismatch']} units) with specs that don't "
                   f"match their model: see Spec Check in the quotation")
    if lot.get("lines_guessed"):  # DEC-092: the buyer checks these
        status += f"; {lot['lines_guessed']} lines ({lot['units_guessed']} units) with the processor guessed from the model: check"
    if not file:
        status += "; the quotation file couldn't be written"
    pictures = lot.get("pictures") or []
    if len(pictures) > 1:  # DEC-225: one list sent as several pictures together
        status += (f"; one list in {len(pictures)} pictures sent together ("
                   + ", ".join(str(p.get("units") or 0) for p in pictures)
                   + " units): the quotation's Ref Sheet says which picture each line came from")
    quote = lot.get("quote")  # DEC-116: NJT's price for the lot, to the trader once a buyer approves it
    if quote and quote.get("sent_at"):
        status += f"; our offer sent to the trader {quote['sent_at'][:16].replace('T', ' ')}: {quote['words']}"
    elif quote:
        status += f"; our offer for the trader ({quote['words']}) is in Approve Replies: tick approve to send it"
    else:
        status += "; to quote the trader, enter our_offer: the agent drafts the message for your approval"
    # DEC-109: the Offers Log's price columns hold a price per unit and every offer's target is in cash (the quote /
    # pricing.cash_gst_factor): for a lot, the averages over its priced units, in cash; the totals (GST in) in words
    priced_units = lot["units"] - lot["units_not_priced"]
    cash = lot["cash_as_is"] / lot["quote_as_is"] if lot.get("quote_as_is") and lot.get("cash_as_is") else None
    avg_as_is = round(lot["cash_as_is"] / priced_units) if cash and priced_units else None
    avg_grade_a = round(lot["quote_grade_a"] * cash / priced_units) if cash and priced_units and lot.get("quote_grade_a") else None
    their = (lot["their_lot_price"] / lot["units"] if lot.get("their_lot_price") and lot["units"]
             else lot["their_total"] / lot["their_units"] if lot.get("their_total") and lot.get("their_units") else None)
    quoted = (f": {_lakh(lot['quote_as_is'])} lakh As Is, {_lakh(lot['quote_grade_a'])} lakh Grade A (GST incl.)"
              if lot.get("quote_as_is") else "")
    return {
        "qty": lot["units"], "target_price": avg_as_is, "target_as_is": avg_as_is,
        "target_grade_a": avg_grade_a, "their_price": round(their) if their else None, "ratio": None,
        "lot_id": r["record_id"], "lot": lot.get("lot_ref") or "", "units": lot["units"], "config_lines": lot["lines"],
        "quote_as_is_lakh": _lakh(lot.get("quote_as_is")), "cash_lakh": _lakh(lot.get("cash_as_is")),
        "quote_grade_a_lakh": _lakh(lot.get("quote_grade_a")), "avg_per_unit": lot.get("avg_as_is"),
        "units_not_priced": lot["units_not_priced"], "units_fit_to_purchase": lot.get("units_fit"),
        "their_ask": lot.get("their_ask_text") or lot.get("list_price") or (
            f"{_lakh(lot['their_total'])} lakh: their prices x quantities ({lot['their_units']} units)"
            if lot.get("their_total") else ""),
        "gst_terms": lot.get("gst_terms") or "", "full_lot": lot.get("full_lot") or "",
        "latest_from_trader": lot.get("latest") or "",
        "quotation": file if file.startswith("http") else (f"on the agent's machine: {file}" if file else ""),
        "file_link": r["media_ref"] if (r.get("media_ref") or "").startswith("http")
        else ("no link yet" if r.get("attachment_kind") else ""),  # a lot written as text has no file (DEC-094)
        "status": status, "item": f"lot: {lot['units']} units in {lot['lines']} config lines{quoted}",
        "summary": f"lot: {lot['units']} units",
    }


def _list_row(r: dict) -> bool:
    """DEC-128: an item read from a stock list (a file, a picture of a list, a list pasted as text), not an offer in
    the list's caption: since DEC-091 a list is one lot row; a row read before lots has no row of its own."""
    flags = r.get("flags") or ""
    listed = (r.get("attachment_kind") in DOCUMENTS or r.get("attachment_kind") == "photo" or "text_stock_list" in flags)
    return r.get("item_index") is not None and listed and "caption_with_list" not in flags


def route(records: list[dict]) -> dict[str, list[dict]]:
    """Rows per tab. Every record goes to the Offers Log, and to its own tab when it has one."""
    tabs: dict[str, list[dict]] = {t.name: [] for t in TABS}
    for r in records:
        row = _row(r)
        if r["outcome"] == "not_an_offer" and not r.get("attachment_kind"):
            continue  # a greeting, thanks or a deleted message: in the database, not the sheet (DEC-065)
        if r.get("lot_id") or _list_row(r):
            continue  # a row of a lot: in the lot's quotation, not a sheet row of its own (DEC-091); a row of a list read
            # before lots: the list's own row covers it, whatever became of it (DEC-107, DEC-128)
        if r["outcome"] == "details_added" or r.get("sheet_hidden"):
            continue  # an answer updates its offer's own row; a price waiting on "which offer?" shows once settled (DEC-077)
        tabs[OFFERS_LOG].append(row)
        if r["tab"] != OFFERS_LOG:
            tabs[r["tab"]].append({**row, "status": "pending NJT confirmation"} if r["tab"] == WINNING else row)
    return tabs

