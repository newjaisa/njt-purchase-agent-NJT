"""The sheet in buyers' words (DEC-069). NJT's buyers read the sheet; the codes, flags, setting names and decision
numbers the agent works with mean nothing to them. The database and the logs keep the codes (the pilot report and
debugging use them); everything written to the sheet goes through here."""

from __future__ import annotations

import re

OUTCOMES = {
    "above_band": "Above our price", "near_target": "Within 5% of our target (Winning)",
    "at_or_below_target": "At or below our target (Winning)", "accepted_counter": "Accepted our counter (Winning)",
    "incomplete": "Details missing", "lot_joined": "Part of a list sent as several pictures", "not_in_demand": "Not in NJT's To Purchase", "not_bought": "Not bought: i3 5th gen or older", "not_an_offer": "Not an offer",
    "needs_human": "Needs a person", "ask_njt": "Not in the pricing sheet", "unclear_after_ask": "Question not answered",
    "needs_negotiation": "Negotiation", "large_lot": "Large lot", "attachment_linked": "Photo or file",
    "lost": "Lost", "details_added": "Details added to a Winning offer", "reference_target": "Priced for reference",
    "impossible_config": "CPU and RAM don't go together", "grade_b": "Grade B", "link_ambiguous": "Can't tell which offer",
    "price_out_of_range": "Price looks wrong", "llm_low_confidence": "Unclear message",
    "barebone_stated": "Barebone or without processor", "target_at_floor": "Our target is the sheet's lowest price", "price_far_above_target": "Far above our target",
    "document_lot_price": "One price for the whole list", "lot_quoted": "Lot, quoted for the buyer",
    "pdf_no_items": "No offers in the PDF",
    "spreadsheet_no_items": "No offers in the spreadsheet", "document_too_large": "File too long to read",
    "document_unreadable": "File couldn't be opened", "document_not_offer": "Paperwork, not an offer",
    "document_read": "List read", "deleted": "Deleted message",
    "group_member_unlisted": "Group member not on the group's row",
    "trader_email": "The trader's email address", "mail_sent": "Sent by email",  # DEC-176
}
FLAGS = {
    "erp_priced": "priced by NJT's ERP", "erp_value_missing": "the ERP lacks a value: our engine priced it (see Escalations)",
    "erp_unavailable": "the ERP didn't answer: our engine priced it", "erp_barebone_engine": "a barebone: our engine priced it",
    "erp_model_variant_assumed": "the ERP's closest model row (touch or form factor not as offered)",
    "erp_model_family_matched": "the ERP's model matched without its family name",
    "erp_processor_series_generic": "the ERP's plain Ryzen row (none for its series)",
    "erp_nvme_as_ssd": "an NVMe on the ERP's SSD row", "ram_ddr5_as_ddr4": "DDR5 at DDR4 rates for now",
    "grade_a_from_engine": "Grade A from our engine (not in the ERP yet)",  # DEC-195 to DEC-209
    "model_not_given": "the model asked once, not given: our engine priced it",  # DEC-210
    "restated_item": "the item said again, with no model or price: its offer",  # DEC-211
    "answer_specs_not_in_message": "specs the answer's reading had but its message didn't say: the offer's kept",  # DEC-211
    "old_i3_lot_value": "an old i3: the lot's fixed value a unit", "old_i3_not_bought": "an old i3: NJT doesn't buy it",
    "trader_email": "wrote an email address", "mail_sent": "says it went by email",  # DEC-176
    "touch_mixed": "touch and non-touch mixed (priced as non-touch)",  # DEC-187
    "condition_mixed": "grades mixed (priced as As Is)",
    "gst_terms_from_memory": "GST terms from what the trader said earlier for all their stock",  # memory (24 Nov)
    "condition_from_memory": "grade from what the trader said earlier for all their stock",
    "terms_from_buyer_note": "the GST terms or grade from a buyer's note",  # DEC-217
    "item_not_in_message": "an item not in this message (from the chat's history)",
    "ram_type_from_gen_rule": "RAM type from the generation", "storage_type_assumed": "SSD or HDD from the size",
    "storage_250_as_256_ssd": "250 GB read as a 256 GB SSD", "series_not_stated": "series not stated",
    "references_previous": "continues an earlier message", "demand_partial": "fits NJT's needs in part",
    "details_carried_over": "details kept from earlier messages", "price_scaled_k": "price read as thousands",
    "gst_terms_assumed_cash": "cash assumed, GST terms not stated", "brand_from_model": "brand from the model name", "brand_from_erp_model": "brand from the ERP's record of the model", "gen_from_processor_number": "generation from the processor number written", "row_alternatives_lower": "a row giving alternatives (i3/i5, 10th/11th): one line, priced at the lower", "row_alternatives_unpriced": "a row giving alternatives: one line, for a person to price", "brand_from_model_words": "brand from the model as written (the list's maker column said another)", "device_from_erp_model": "laptop or desktop from the ERP's record of the model", "grade_a_on_assumed_specs": "Grade A target on assumed screen, touch and graphics (the ERP priced As Is)", "brand_not_stated": "brand not stated (priced without it)", "device_from_model": "laptop, from the model name", "details_not_answered": "not answered when asked twice",
    "matched_pushed_requirement": "fits a requirement we sent", "text_stock_list": "a list pasted as text",
    "caption_with_list": "offer in a list's caption", "pricing_rules_unconfirmed": "NJT's pricing rules not confirmed yet",
    "accepted_our_counter": "accepted our counter", "link_ambiguous": "can't tell which offer",
    "price_out_of_range": "price looks wrong", "impossible_config": "CPU and RAM don't go together",
    "barebone_stated": "barebone or without processor (the trader's words)", "target_at_floor": "our target is the sheet's lowest price", "price_far_above_target": "their price far above our target",
    "device_from_model_words": "laptop or desktop from the model's name", "storage_not_in_template": "storage size not in NJT's sheet: no value added",
    "storage_as_256_ssd": "SSD of 240-270 GB counted as 256 GB",
    "spec_mismatch": "specs don't match the model (web check)",
    "per_piece_from_price_size": "per piece, read from the price's size", "lot_price_from_price_size": "for the whole lot, read from the price's size", "per_piece_assumed_in_band": "per piece assumed (the message didn't say)", "photos_sent": "photos or videos sent with this offer: see the media link", "lot_price_assumed_from_target": "for the whole lot assumed: per piece it would be far above our price", "grade_a_from_a_plus": "Grade A, from A+ / A++ / A+++",
    "cpu_from_model_table": "processor from NJT's model table", "cpu_guessed_from_model": "processor guessed from the model: check",
    "ram_assumed": "RAM not stated, base config assumed", "storage_assumed": "storage not stated, base config assumed",
    "touch_assumed": "touch not stated, assumed", "working_assumed": "working assumed", "gpu_assumed": "no graphics card assumed",
    "screen_not_stated": "screen size not stated", "device_type_assumed": "assumed to be a laptop",
    "condition_assumed_as_is": "grade not given when asked twice: As Is assumed",
    "ram_assumed_none": "RAM not given when asked twice: priced with none", "storage_assumed_none": "storage not given when asked twice: priced with none",
    "screen_assumed": "screen size not given when asked twice: 14\" assumed", "screen_from_model": "screen size from the model's specs",
    "identical_rows_merged": "repeated rows counted together", "media_download_failed": "file not downloaded yet",
    "media_upload_pending": "file not copied to Drive yet", "requirement_models_not_checked": "model not checked",
    "b2b_model_differs": "model differs from the B2B order", "llm_low_confidence": "read with low confidence",
    "price_is_mrp": "an MRP, not a price", "price_hidden": "price hidden",
    "reopened": "reopened: a new price for an offer that had ended",
    "reply_interpreted": "the reply's meaning read on a second look",
    "group_member_unlisted": "from a group member on neither list of the group's row: not answered",
}
FIELDS = {
    "price": "price", "which_model": "model", "device_type": "laptop or desktop", "brand": "brand", "cpu_tier": "processor",
    "cpu_gen": "generation", "ram_gb": "RAM", "ram_type": "RAM type", "storage_gb": "storage", "storage_type": "SSD or HDD",
    "condition": "grade", "working": "working", "screen_in": "screen size", "touch": "touch", "gpu_gb": "graphics card",
    "price_kind": "per piece or lot", "gst_terms": "GST terms", "gst_rate": "GST 9% or 18%", "qty": "quantity", "paint": "body scratches",
    "paint_raw": "body scratches", "display": "screen marks", "display_raw": "screen marks", "battery": "battery",
    "battery_raw": "battery",
}
STATUSES = {
    "new": "New", "priced": "Priced", "awaiting_trader": "Waiting for the trader",
    "countered": "Countered: waiting for the trader", "winning_pending_confirmation": "Winning: a buyer confirms",
    "escalated": "With a person: see Escalations", "human_handling": "A buyer is handling this chat",
    "lost": "Lost", "closed": "Closed", "superseded": "Replaced by a newer message",
}
CONDITIONS = {"grade_a": "Grade A", "as_is": "As Is", "import": "Import", "grade_b": "Grade B", "unknown": "not stated"}
GST = {"plus_gst": "+ GST", "plus_gst_9": "+ GST 9%", "plus_gst_18": "+ GST 18%", "incl_gst": "incl. GST", "cash": "cash", "unknown": "not stated"}
CHECKS = {  # DEC-073: the Grade A answers' meaning, as the config column shows them
    "paint_check": ("body", {"fine": "no paint needed", "needs_paint": "needs paint"}),
    "screen_check": ("screen", {"clean": "clean", "keyboard_imprint": "keyboard imprint", "white_patches": "white patches",
                                "other_marks": "other marks"}),
    "battery_check": ("battery", {"good": "good (2 hrs+ backup)", "not_good": "not good"}),
}
LOST = {"trader_declined": "Trader declined", "no_reply": "No reply after our counter",
        "price_above_band": "Their price stayed above ours"}
ACTIONS = {
    "ask_missing": "Question", "grade_a_check": "Grade A check", "counter_at_target": "Counter",
    "nudge": "Reminder of our unanswered message",  # DEC-218
    "llm_reply": "Reply to their question", "faq_reply": "NJT's FAQ answer", "ask_best_price": "Asked for their best price",
    "escalation_hold": "Holding reply", "offer_hold": "Holding reply", "list_hold": "Holding reply",
    "acknowledge": "Hello back", "greeting": "Greeting", "accepted_reply": "Recap",
    "declined_reply": "Closing reply", "winning_reply": "Recap", "not_needed": "Not needed reply", "not_bought": "Not bought reply", "lot_quote": "Our offer for a lot", "handover_reply": "Closing message (to a person)", "requirement_list": "Requirement list", "opt_out_confirmation": "Opt-out confirmation", "who_reply": "Who we are", "stock_reply": "Asked which models they have", "no_stock_reply": "No stock: let us know or share the list", "lot_ack": "Noted (lot details)", "call_reply": "We'll call you", "referral_reply": "Noted (another number)",
}
MODES = {"auto": "Sent by the agent", "approve": "Needs your approval", "suggest": "For you to send from the app"}
SEND_STATUS = {
    "waiting": "Waiting", "blocked": "Held", "failed": "Failed", "suggested": "Suggested", "sending": "Sending",
    "sent": "Sent", "unconfirmed": "Unconfirmed: check before resending", "undelivered": "Not delivered",
    "cancelled": "Cancelled", "expired": "Expired",
}

_DECISIONS = re.compile(r"\s*\((?:DEC-\d+(?:,\s*DEC-\d+)*)\)|\s*\bDEC-\d+\b")
_SETTINGS = re.compile(r"\s*\((?:[a-z_]+\.)+[a-z_]+[^)]*\)")
_CODES = re.compile(r"\b[a-z]+(?:_[a-z]+)+(?:\+[a-z_]+)*\b|\b[a-z]+(?:\+[a-z_]+)+\b")


def _word(code: str) -> str:
    """A code met in running text, as words."""
    if "+" in code or code in FIELDS:
        return fields(code)
    if code in FLAGS:
        return FLAGS[code]
    for words in (CONDITIONS, GST, STATUSES, OUTCOMES, LOST, ACTIONS):
        if code in words:
            text = words[code]
            return text if words is CONDITIONS else text[0].lower() + text[1:]
    return _code(code)


def clean(text: str | None) -> str:
    """Text for a buyer: decision numbers and setting names taken out, and any code left in it as words."""
    return _CODES.sub(lambda m: _word(m[0]), _SETTINGS.sub("", _DECISIONS.sub("", text or ""))).strip()


def _code(text: str) -> str:
    return text.replace("_", " ")


def outcome(code: str | None) -> str:
    return OUTCOMES.get(code or "", _code(code or ""))


def flags(text: str | None) -> str:
    """A record's flags as words; a flag with a detail ("conversation_failed: KeyError") keeps it."""
    out = []
    for flag in (f.strip() for f in (text or "").split(",") if f.strip()):
        name, _, detail = flag.partition(":")
        out.append(FLAGS.get(name, _code(name)) + (f": {detail.strip()}" if detail else ""))
    return ", ".join(dict.fromkeys(out))


def fields(text: str | None) -> str:
    """Missing or asked-for details as words: "price_kind, condition+working" → "per piece or lot, grade and working"."""
    return ", ".join(" and ".join(FIELDS.get(p, _code(p)) for p in f.strip().split("+"))
                     for f in (text or "").split(",") if f.strip())


def status(code: str | None) -> str:
    return STATUSES.get(code or "", _code(code or ""))


def condition(code: str | None) -> str:
    return CONDITIONS.get(code or "", _code(code or ""))


def gst(code: str | None) -> str:
    return GST.get(code or "", _code(code or ""))


def lost(code: str | None) -> str:
    return LOST.get(code or "", _code(code or ""))


def action(code: str | None) -> str:
    return ACTIONS.get(code or "", _code(code or ""))


def mode(code: str | None) -> str:
    return MODES.get(code or "", _code(code or ""))


def send_status(code: str | None) -> str:
    return SEND_STATUS.get(code or "", _code(code or ""))
