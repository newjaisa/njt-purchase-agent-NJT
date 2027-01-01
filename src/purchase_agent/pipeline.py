"""Offline run over exported chats: parse → extract (LLM) → normalise → match demand → price → decide.

    uv run python -m purchase_agent.pipeline --chat eval/synthetic/chats --staff "Ravi (NJT Purchase)" \
        --demand eval/synthetic/to_purchase.csv [--to-sheet] [--read-files]

Every trader message gets at least one record (coverage); the run stops if one doesn't. Nothing is
sent to traders. A PDF or Excel list exported with the chat is read only with --read-files. Records go
to a CSV (default data/out/records.csv); --to-sheet also writes the tabs to outputs.google_sheet_id,
for invented chats only until that sheet is NJT's own (Hard rule 5).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

from pydantic import BaseModel

from purchase_agent.config import ROOT, Settings, get_secrets, get_settings
from purchase_agent.core import capture, documents
from purchase_agent.core.llm import LLM
from purchase_agent.core.message import Message
from purchase_agent.core.sinks import GoogleSheet, write_csv
from purchase_agent.core.whatsapp_export import chat_files, parse_file
from purchase_agent.njt import sources
from purchase_agent.njt import lot_workbook, lots, replies, specs
from purchase_agent.njt.vocabulary import brand_from_lot_model, canonical_brand, gen_from_processor_number
from purchase_agent.njt.decide import BAREBONE, NEWEST_FIRST, TABS, Rules, decide, far_off, route
from purchase_agent.njt.demand import Demand
from purchase_agent.njt.extract import (DOCUMENT_PROMPT_VERSION, ITEM_INTENTS, PAPERWORK, PROMPT_VERSION, ExtractedItem,
                                        FileLayout, extract, extract_document, guess_models, read_layout)
from purchase_agent.njt.normalise import PER_PIECE_IN_BAND, normalise
from purchase_agent.njt import erp_pricing, gst
from purchase_agent.njt.pricing import PriceTemplate, target_for

INBOUND_ROLES = {"trader", "unknown"}
SYNTHETIC = ROOT / "eval" / "synthetic"  # invented chats: the only ones a non-NJT sheet may hold


class Record(BaseModel):
    record_id: str
    price_source: str | None = None  # DEC-195: "ERP", or the engine and why (the Offers Log's price_source)
    erp_gaps: list[dict] = []  # DEC-196: values the ERP lacks for this offer, one Escalations row each (njt/erp_pricing)
    message_id: str
    chat: str
    chat_id: str | None = None  # DEC-147: tells a group's record from a DM's on the sheet (the channel column)
    sender: str | None = None
    sender_phone: str | None = None
    line_no: int | None
    sent_at: str
    intent: str | None = None
    asks: list[dict] = []  # what the message asks NJT (DEC-046): [{kind, summary}], kind requirements, best_price...
    item_index: int | None = None
    item: str = ""
    condition: str | None = None
    gst_terms: str | None = None
    qty: int | None = None
    their_price_inr: float | None = None
    status: str  # what processing found: priced, incomplete, ask_njt...
    llm_confidence: str | None = None  # the item's reading: high / medium / low (an automatic counter needs high)
    extracted: dict | None = None  # the item as read (after carry_over): what an answer to it builds on (DEC-060)
    outcome: str = ""  # spec §9, from njt/decide.py
    tab: str = ""  # where the record appears besides the Offers Log
    target_basis: str | None = None
    target_inr: float | None = None  # cash target: the comparison basis
    target_grade_a_inr: float | None = None  # every priced offer (DEC-174) and lot row: both cash targets, shown to the
    target_as_is_inr: float | None = None  # buyer only, never compared or sent (DEC-045)
    quote_inr: float | None = None  # the template's quote for that grade (GST-inclusive)
    ratio: float | None = None
    demand_match: str | None = None  # match, partial, none or no_demand_data (spec §8); items only
    requirement_ref: str = ""  # the To Purchase rows the item fits
    requirements: str = ""  # those rows as written in that version (records CSV only: no sheet tab shows it)
    requirement_ids: str = ""  # the fitting rows' ids ("2, 4"): a reply to a push prefers the pushed ones (B3)
    push_id: str = ""  # the push this message answers, if any (spec §12)
    missing: str = ""
    reason: str = ""
    flags: str = ""
    attachment_kind: str | None = None  # on a stock list's items too: pdf or spreadsheet (B4)
    media_ref: str | None = None
    page: int | None = None  # a stock list item's page (PDF) and row (the sheet's row, or the list's serial number)
    row: int | None = None
    sheet: str = ""  # a spreadsheet item's sheet
    sheet_labels: str = ""
    battery: str | None = None  # DEC-027's Grade A checks, as the trader wrote them (asked when not stated)
    display: str | None = None
    paint: str | None = None
    paint_check: str | None = None  # what they mean (DEC-073): the config column shows these
    screen_check: str | None = None
    battery_check: str | None = None
    offer_status: str = ""  # spec §6.4's lifecycle, kept by the conversation layer (B2); "" offline
    stage: str = ""  # who has the offer and what it waits for, in words: the Offers Log's status (26 Oct); "" offline
    sheet_hidden: bool = False  # a price waiting on "which offer is this for?": no row until settled (DEC-077)
    lot_id: str = ""  # DEC-091: a row of a lot: the lot's own record; in the lot's quotation, not a sheet row of its own
    lot: dict | None = None  # DEC-091: on a lot's own record, its totals (njt/lots.summary) and quotation file
    units: list[int] = []  # a lot row standing for several of the sheet's rows (grouped): each of them
    labels: dict = {}  # the template's inputs as priced (pricing.RowLabels), for a lot's quotation
    quote_grade_a_inr: float | None = None  # a lot row's quote per unit at each grade, GST included (DEC-091)
    quote_as_is_inr: float | None = None
    spec_check: dict | None = None  # DEC-095: the offer's specs against the model's, from the web (njt/specs.check)
    thread_id: str = ""  # the offer this version belongs to: its sheet rows are keyed by it (B2); "" offline
    last_counter_inr: float | None = None  # our last counter, in the trader's GST terms
    lost_reason: str = ""  # price_above_band / trader_declined / no_reply
    model: str | None = None
    prompt_version: str | None = None
    pipeline_version: str
    config_hash: str
    sheet_hash: str
    demand_hash: str = ""  # which To Purchase version it was matched against (njt/sources.py); "" without demand


# what a stock list's row may leave out (list_assumptions); the base config since DEC-092
ASSUMABLE = {"working", "touch", "gpu_gb", "screen_in", "ram_gb", "storage_gb", "storage_type"}
ASSUMED_FLAGS = {"working": "working_assumed", "touch": "touch_assumed", "gpu_gb": "gpu_assumed",
                 "screen_blank": "screen_not_stated", "ram_gb": "ram_assumed", "storage_gb": "storage_assumed"}
# DEC-117: what an offer's questions left unanswered after the asks, assumed (decide.assume_after_asks)
AFTER_ASKS_FLAGS = {"touch": "touch_assumed", "gpu_gb": "gpu_assumed", "working": "working_assumed",
                    "screen_in": "screen_assumed", "ram_gb": "ram_assumed_none", "storage_gb": "storage_assumed_none",
                    "gst_terms": "gst_terms_assumed_cash", "condition": "condition_assumed_as_is"}
AFTER_ASKS_KEYS = {"condition": "condition_norm"}  # a missing detail's name → the reading's field it fills
WHICH_MODEL = "which_model"  # DEC-210: the model asked, once, when the offer names none (the ERP prices by model)
# DEC-215: what the ERP prices by (model + processor + RAM + storage, by device), and what is asked of an offer it
# prices whatever it doesn't use: whether all pieces work (a deal term), and erp_pricing.also_ask (none since DEC-229:
# a model's ERP value covers its graphics card)
ERP_FIELDS = ("device_type", "brand", "cpu_tier", "cpu_gen", "ram_gb", "storage_gb", "storage_type", "touch")
ERP_ALSO_ASKED = ("working",)
MODEL_NOT_GIVEN = "model_not_given"  # asked once, not given: the engine prices it, never asked again
UNSTATED = {"device_type": "unknown", "working": "unknown", "condition_norm": "unknown", "price_kind": "unknown",
            "gst_terms": "unknown"}  # an item field's "not written", besides null
READING_ONLY = {"item_index", "raw_span", "references_previous", "llm_confidence"}  # each reading's own: never carried
TEXT_LIST = "text_stock_list"  # the flag on each item of a text message offering more than decide.text_list_over_items


# DEC-152: an attachment nobody reads, in words: the Escalations row says what it is
UNREAD = {"photo": "a photo, not read", "video": "a video: the agent doesn't open videos",
          "voice": "a voice note: the agent doesn't listen to them", "pdf": "a PDF, not read",
          "spreadsheet": "a spreadsheet, not read", "other": "a file the agent can't open"}


def carry_over(before: dict, now: dict) -> dict:
    """DEC-060: an item read from an answer or revision, laid over the item it answers. Each field the new reading
    states wins; each it leaves unstated keeps its earlier value, so a reading that lost sight of the offer never
    erases what is known."""
    return {k: v if k in READING_ONLY or (v is not None and v != UNSTATED.get(k)) else before.get(k, v)
            for k, v in now.items()}


# DEC-211: what a message must say for an answer's reading to change the offer's spec (code, not the LLM's word)
_CONFIG = r"\b\d{1,2}\s*/\s*\d{2,4}\b"  # "8/256"
_SAYS = {
    "device_type": r"laptop|desktop|\baio\b|all\s*-?\s*in\s*-?\s*one|\bpc\b|tower|\bsff\b|\btiny\b|\bcpu\b|chrome\s*book|"
                   r"mac\s*book|imac|notebook|workstation",
    "brand": r"\bdell\b|\bhp\b|lenovo|apple|asus|acer|samsung|microsoft|toshiba|fujitsu|thinkpad|latitude|elitebook|probook|"
             r"optiplex|thinkcentre|elitedesk|prodesk|vostro|inspiron|macbook|zbook|precision|thinkbook|ideapad",
    "cpu": r"\bi[3579]\b|\bi[3579](?=[\s-]|\d)|ryzen|celeron|pentium|xeon|athlon|\bcore\b|\bm[1-5]\b|processor|"
           r"\b\d{1,2}\s*(?:st|nd|rd|th)\b|\bgen\b",
    "ram": r"\bram\b|ddr\s*\d|\b\d{1,2}\s*gb\b|\b\d{1,2}\s*g\b|" + _CONFIG,
    "storage": r"ssd|hdd|nvme|emmc|m\.2|hard\s*disk|\bdisk\b|\bdrive\b|storage|\b\d{2,4}\s*(?:gb|tb)\b|\b\d\s*tb\b|" + _CONFIG,
    "screen_in": r"inch|\"|screen|display|\b1[1-7]\.\d\b",
    "touch": r"touch",
    "gpu_gb": r"graphic|gpu|nvidia|radeon|\bgtx\b|\brtx\b|dedicated|\bvga\b",
}
_SPEC_SAYS = {"device_type": "device_type", "brand": "brand", "cpu_vendor": "cpu", "cpu_tier": "cpu", "cpu_gen": "cpu",
              "ram_gb": "ram", "ram_type": "ram", "storage_gb": "storage", "storage_type": "storage",
              "storage2_gb": "storage", "storage2_type": "storage", "screen_in": "screen_in", "touch": "touch",
              "gpu_gb": "gpu_gb"}


def evidenced(now: dict, before: dict, text: str | None) -> tuple[dict, list[str]]:
    """DEC-211: an answer's reading, keeping only the specs its own message says something of. A spec it would change
    with nothing in the message about it (the reading copied it from the chat around) is left to the offer. No text
    (a picture, a file): nothing to judge by, the reading as it is."""
    if not (text or "").strip():
        return now, []
    import re as _re

    said = text.lower()
    out, dropped = dict(now), []
    for field, kind in _SPEC_SAYS.items():
        new, old = now.get(field), before.get(field)
        if new is None or new == UNSTATED.get(field) or new == old:
            continue
        if not _re.search(_SAYS[kind], said):
            out[field] = None
            dropped.append(field)
    model, old_model = now.get("model_raw"), before.get("model_raw")
    if model and model != old_model:
        tokens = [t for t in _re.findall(r"[a-z0-9]+", str(model).lower()) if any(c.isdigit() for c in t)]
        if tokens and not any(t in said for t in tokens) and old_model:
            out["model_raw"] = None
            dropped.append("model_raw")
    return out, dropped


def _both_grades(priced, cfg) -> dict:
    """Grade A and As Is cash targets, for the buyer (DEC-045), and the template's quotes behind them (DEC-091)."""
    both = {g: target_for(priced, g, cfg)[1] for g in ("grade_a", "as_is")}
    quotes = {g: priced.targets[g].quote_inr if g in priced.targets else None for g in ("grade_a", "as_is")}
    return dict(target_grade_a_inr=both["grade_a"] and round(both["grade_a"], 2),
                target_as_is_inr=both["as_is"] and round(both["as_is"], 2),
                quote_grade_a_inr=quotes["grade_a"], quote_as_is_inr=quotes["as_is"])


def _spaced(phrase: str) -> str:
    """A phrase as a pattern whose spaces also take commas, "&", "+" or "-" ("no ram, no ssd"; DEC-241)."""
    return r"[\s,&+-]*".join(re.escape(w) for w in phrase.lower().split())


def _split(joined: str) -> list[str]:
    return joined.split(", ") if joined else []


def _config(labels: dict) -> str:
    """The template inputs a price came from, for the Offers Log's config column: in the template's own words, so a
    buyer can price it again there; the screen in inches and the graphics card in words (DEC-072)."""
    words = {"display": lambda v: f'{v:g}"', "gpu_gb": lambda v: f"graphics {v:g} GB" if v else "no graphics card"}
    return " | ".join(words.get(k, str)(v) for k, v in labels.items())


def _summary(i: ExtractedItem) -> str:
    cpu = f"{i.cpu_tier or '?'}" + (f"-{i.cpu_gen}" if i.cpu_gen else "")
    ram = f"{i.ram_gb:g}" if i.ram_gb is not None else "?"  # 0: "no RAM" written
    storage = (f"{i.storage_gb:g}" if i.storage_gb is not None else "?") + (f" {i.storage_type}" if i.storage_type else "")
    if i.storage2_gb is not None:
        storage += f" + {i.storage2_gb:g}" + (f" {i.storage2_type}" if i.storage2_type else "")
    parts = [p for p in (i.brand, i.model_raw) if p] + [cpu, f"{ram}/{storage}"]
    if i.screen_in:
        parts.append(f'{i.screen_in:g}"')
    if i.touch is not None:  # both ways, so a touch and a non-touch offer never read the same (DEC-082)
        parts.append("touch" if i.touch else "non-touch")
    if i.gpu:
        parts.append(f"gpu {i.gpu}")
    if i.working == "not_working":
        parts.append("dead")
    return " ".join(parts)


class Pipeline:
    def __init__(self, settings: Settings, sheet: PriceTemplate, llm: LLM, demand: Demand | None = None,
                 export_files: bool = False, check_specs: bool = False,
                 erp: erp_pricing.ErpPricing | None = None) -> None:
        self.s = settings
        self.erp = erp  # DEC-195: the ERP's prices, when erp_pricing.source is "erp"; None or off: the engine's
        self.check_specs = check_specs  # DEC-095: the web spec check, on the live path (jobs) and the simulator
        self.sheet = sheet
        self.llm = llm
        self.demand = demand  # None: no demand data, so rule 6 rules nothing out
        self.export_files = export_files  # read lists found next to exported chats (--read-files); live files always
        self.rules = Rules.from_settings(settings)
        self.calls: list[dict] = []  # one entry per extraction call: counts only, no text
        self._searched: set[str] = set()  # DEC-113: the models a list's spec search covered

    def _base(self, m: Message, suffix: str = "") -> dict:
        return dict(
            record_id=m.message_id + suffix, message_id=m.message_id, chat=m.chat_name, chat_id=m.chat_id,
            sender=m.sender, sender_phone=m.sender_phone,
            line_no=m.line_no, sent_at=m.sent_at.isoformat(), pipeline_version=self.s.pipeline_version,
            config_hash=self.s.config_hash, sheet_hash=self.sheet.sheet_hash, media_ref=m.media_ref,
            demand_hash=self.demand.source_hash if self.demand else "",
        )

    def _asks_model(self, item: ExtractedItem, listed: bool, model_asked: bool) -> bool:
        """DEC-210: while the ERP prices, an offer that names no model is asked for it, once; a stock list's rows never."""
        return bool(self.erp and self.erp.on and not listed and not model_asked and not (item.model_raw or "").strip())

    def _erp_brand(self, model: str | None) -> str | None:
        """DEC-214: while the ERP prices, the brand of a model its family name doesn't give ("5490", "3080 MT"): the one
        brand NJT's items give that model in the ERP; None when the ERP has it under none or two (the trader is asked)."""
        if not (self.erp and self.erp.on and (model or "").strip()) or not (names := self.erp.names()):
            return None
        brands = names.brands_for(model)
        return next(iter(brands)) if len({b.lower() for b in brands}) == 1 else None

    def _erp_device(self, model: str | None) -> str | None:
        """DEC-220 (F3): while the ERP prices, a list row's device from the ERP's own record of its model: the item
        group of every row it holds for it, when they agree; None otherwise."""
        if not (self.erp and self.erp.on and (model or "").strip()) or not (names := self.erp.names()):
            return None
        groups = {(names.models.get(n) or {}).get("group") for n in names.rows_for(model)} - {None}
        devices = {ERP_GROUP_DEVICE.get(g) for g in groups}
        return devices.pop() if len(devices) == 1 and None not in devices else None

    def _erp_quote(self, q, priced, condition: str | None = None, listed: bool = True) -> erp_pricing.ErpQuote | None:
        """The ERP's price for an offer, or a list's row, the engine priced or can't price (Ask NJT), when switched on.
        DEC-215: an offer naming a model, As Is or its grade not given yet, the ERP is asked first even while the
        engine still lacks details (the ERP's request says what it lacks itself); a list's row and a Grade A offer
        (the engine's, DEC-198) are the engine's to ask about first."""
        if not (self.erp and self.erp.on):
            return None
        if priced.status in ("priced", "ask_njt") or self._erp_first(q, priced, condition, listed):
            return self.erp.quote(q)
        return None

    def _erp_first(self, q, priced, condition: str | None, listed: bool) -> bool:
        return bool(priced.status == "incomplete" and not listed and condition != "grade_a"
                    and (q.model or "").strip() and self.erp.cfg.get("ask_only_what_it_prices", True))

    def _erp_missing(self, engine, erp: erp_pricing.ErpQuote, asked: list[str]) -> list[str] | None:
        """DEC-215: what an offer the ERP prices, or will once told, is asked: the offer's own (the rate, grade, GST),
        what the ERP's request lacks, and what is asked whatever the ERP uses; never the screen, the RAM type, the
        series, or touch for a model the ERP holds one row of. None: the engine prices it (a value the ERP lacks, a
        barebone, the ERP not answering), and the engine's questions are asked, as before."""
        req = erp.request
        if erp.status == "priced":
            erp_lacks: list[str] = []
        elif req and req.missing and not req.problems and not req.engine_only and "erp_unavailable" not in erp.flags:
            erp_lacks = list(req.missing) + [f for f in engine.missing_fields if f in ERP_FIELDS and f != "touch"]
        else:
            return None
        also = set(ERP_ALSO_ASKED) | set(self.erp.cfg.get("also_ask") or [])
        return list(dict.fromkeys(erp_lacks + [f for f in engine.missing_fields if f in also] + asked))

    def _grade_a_reference(self, q, engine):
        """DEC-215 with DEC-174: the engine's Grade A target, for the buyer only, on an offer the ERP prices without
        the engine's details: those it lacks taken at decide.assume_after_asks (non-touch, no graphics card, the
        screen size). None when that still doesn't price it."""
        assume = self.s.decide.get("assume_after_asks") or {}
        fill = {f: assume[f] for f in engine.missing_fields if f in ("screen_in", "touch", "gpu_gb") and f in assume}
        if "working" in engine.missing_fields:
            fill["working"] = assume.get("working", "working") == "working"
        ref = self.sheet.price(q.model_copy(update=fill)) if fill else None
        return ref if ref is not None and ref.status == "priced" else None

    def _prefetch_erp(self, items: list[ExtractedItem]) -> None:
        """DEC-197: a stock list's rows go to the ERP in one call before they are priced, each as it is and with what
        the list's assumptions give it; each row then finds its answer."""
        if not (self.erp and self.erp.on):
            return
        queries = []
        for it in items:
            q = normalise(it, self.s.pricing).query
            if not q.brand and (brand := brand_from_lot_model(it.model_raw) or self._erp_brand(it.model_raw)):
                q = q.model_copy(update={"brand": brand})
            queries.append(q)
            if fill := self._list_assumptions(q):
                queries.append(q.model_copy(update=fill))
        try:
            self.erp.prefetch(queries)
        except Exception:  # each row asks on its own instead
            pass

    def _mail(self, m: Message, versions: dict) -> Record | None:
        """DEC-176: the trader wrote an email address, or says they sent (or will send) something by email: a row on
        Escalations for a person (check the inbox, note the address). Never when they ask for ours (DEC-175)."""
        kind = replies.mail_mention(m.text or "")
        if not kind:
            return None
        address = replies.EMAIL_ADDRESS.search(m.text or "")
        reason = (f"wrote an email address: {address[0]}" if kind == "trader_email" else
                  f"says they sent, or will send, something by email (NJT's purchase email: {replies.NJT_EMAIL})")
        return Record(**self._base(m, "-mail"), **versions, status="needs_human", reason=reason, flags=kind)

    def _failed(self, m: Message, suffix: str, what: str, e: Exception, **extra) -> Record:
        return Record(**{**self._base(m, suffix), "model": self.s.llm.model, "prompt_version": PROMPT_VERSION,
                         "status": "needs_human", "reason": f"{what} failed: {type(e).__name__}: {e}"[:300], **extra})

    def process(self, m: Message, context: list[Message], asked: str | None = None,
                background: str | None = None, standing: dict | None = None) -> list[Record]:
        """At least one record per inbound message, whatever fails (coverage invariant), each with
        its outcome and tab. asked: the question an offer in this chat waits on (DEC-076). background: with memory
        on, the trader's memory and the chat's open offers, for the reader."""
        records = self._barebones(m, self._records(m, context, asked, background, standing))
        usable_text = any(r.item_index is not None for r in records)  # the text (or caption) held an offer
        return [self.decided(r, usable_text) for r in records]

    def _barebones(self, m: Message, records: list[Record]) -> list[Record]:
        """2G (DEC-241; 8-9 Dec: a trader offering units without processor was asked processor, RAM and storage over
        three messages): an item the trader calls a barebone or without processor (decide.barebone_words, in its own
        line, or anywhere in a message offering one item) is flagged barebone_stated: a buyer prices it, once the
        trader has given the deal terms (DEC-244), never asked what the item is. Never a stock list's or a lot's
        rows: their quotation prices them."""
        words = self.s.decide.get("barebone_words") or []
        said = re.compile("|".join(rf"(?<![a-z]){_spaced(w)}(?![a-z])" for w in words), re.I) if words else None
        items = [r for r in records if r.item_index is not None and not r.lot_id and not r.attachment_kind
                 and "text_stock_list" not in r.flags]
        if not said or not items:
            return records
        out = []
        for r in records:
            text = (m.text or "") if len(items) == 1 else ((r.extracted or {}).get("raw_span") or "")
            out.append(self._barebone(r) if r in items and said.search(text) else r)
        return out

    def _barebone(self, r: Record) -> Record:
        """A barebone in the trader's words (DEC-241): flagged, and missing only the deal terms (DEC-244: the rate,
        grade and working, GST), so those are all the agent asks; with none missing, a buyer prices it."""
        reason = "the trader says it is a barebone or without processor: a buyer prices it"
        return r.model_copy(update={
            "flags": ", ".join(dict.fromkeys([*_split(r.flags), BAREBONE])),
            "missing": ", ".join(f for f in _split(r.missing) if f in self.rules.deal_terms),
            "reason": r.reason if reason in (r.reason or "") else "; ".join(filter(None, [r.reason, reason]))})

    def decided(self, r: Record, usable_text: bool = False) -> Record:
        d = decide(r.status, rules=self.rules, flags=_split(r.flags), missing=_split(r.missing), ratio=r.ratio,
                   qty=r.qty, unit_price_inr=r.their_price_inr, attachment_kind=r.attachment_kind,
                   usable_text=usable_text, demand_match=r.demand_match)
        if capture.active():  # nothing built while the capture is off
            capture.record("decision", ids={"record_id": r.record_id, "message_id": r.message_id},
                           payload={"outcome": d.outcome, "tab": d.tab, "inputs": {
                               "status": r.status, "flags": r.flags, "missing": r.missing, "ratio": r.ratio, "qty": r.qty,
                               "unit_price_inr": r.their_price_inr, "attachment_kind": r.attachment_kind,
                               "usable_text": usable_text, "demand_match": r.demand_match}})
        update = {"outcome": d.outcome, "tab": d.tab}
        if d.outcome == "needs_human" and r.status == "priced" and (why := far_off(_split(r.flags), r.ratio, self.rules)):
            # DEC-237: the flag and the reason say why a priced offer got no counter
            said = (f"our target ({round(r.target_inr or 0):,}) is the pricing sheet's lowest price, not a price for "
                    "this item" if why == "target_at_floor" else f"their price is {r.ratio:.1f} times our target "
                    f"({round(r.target_inr or 0):,}): the item or the target may be wrong")
            update["flags"] = ", ".join(dict.fromkeys([*_split(r.flags), why]))
            update["reason"] = "; ".join(filter(None, [r.reason, said + ": no counter, a buyer prices it"]))
        return r.model_copy(update=update)

    def _records(self, m: Message, context: list[Message], asked: str | None = None,
                 background: str | None = None, standing: dict | None = None) -> list[Record]:
        if m.deleted:
            return [Record(**self._base(m), status="deleted")]
        records, listed = [], None
        if m.attachment_kind:  # stored and linked; a stock list is read (B4), anything else never is
            listed = self.document(m, context)
            records = listed if listed is not None else [Record(  # what it is, in words (DEC-152)
                **self._base(m, "-att"), status="attachment_linked", attachment_kind=m.attachment_kind,
                reason=UNREAD.get(m.attachment_kind or "", m.attachment_kind or "a file"))]
            if not m.text:
                return records
        list_items = any(r.item_index is not None for r in listed or [])
        try:
            result = extract(self.llm, m, context, self.s.extraction.item_lines_per_call, asked,
                             **({"background": background} if background is not None else {}))
        except Exception as e:  # API error, refusal, truncated output
            self.calls.append({"line": m.line_no, "source": "error"})
            return records + [self._failed(m, "", "extraction", e)]

        u = result.usage
        self.calls.append({"line": m.line_no, "source": "local cache" if result.from_cache else "api",
                           **({} if result.from_cache else u.__dict__)})
        ex = result.parsed
        versions = dict(model=result.model, prompt_version=result.prompt_version, intent=ex.intent,
                        asks=[a.model_dump() for a in ex.asks])
        mail = self._mail(m, versions)  # DEC-176: an email address, or something sent by email: Escalations
        if not ex.items:
            status = "needs_human" if ex.intent in ITEM_INTENTS else "not_an_offer"
            reason = f"{ex.intent} but no items extracted" if status == "needs_human" else ""
            if status == "needs_human" and list_items:  # "stock list attached": the offer is the list, read above
                status, reason = "not_an_offer", "the offer is the attached list"
            if mail and status == "not_an_offer":
                return records + [mail.model_copy(update={"record_id": m.message_id})]  # the message's one record
            return records + [Record(**self._base(m), **versions, status=status, reason=reason)] + ([mail] if mail else [])
        # Record ids use the item's position, not the LLM's item_index, so they can't collide.
        over = self.s.decide.get("text_list_over_items")
        text_list = not list_items and bool(over) and len(ex.items) > over
        batch = not list_items and any(normalise(it, self.s.pricing).lot_price_inr is not None for it in ex.items)
        if text_list or batch:  # a lot pasted as text, or priced as a whole: quoted on the Lots tab (DEC-061, DEC-094)
            return records + self._text_lot(m, ex.items, versions, text_list) + ([mail] if mail else [])
        ex.items = [gst.checked(it, m.text) for it in ex.items]  # 9% or 18% only as the message says (PUR-CR-024)
        items, from_memory = _with_standing(ex.items, standing)
        caption = [self.item(m, f"-{n}", item, versions) for n, item in enumerate(items, start=1)]
        caption = [r.model_copy(update={"flags": ", ".join(filter(None, [r.flags, *from_memory[i]]))}) if from_memory[i] else r
                   for i, r in enumerate(caption)]
        if background is not None:  # memory on: a "new" item whose words aren't in the message goes to a person
            caption = [_not_in_message(r, it, m) for r, it in zip(caption, ex.items)]
        if list_items:  # an offer in a list's caption: kept, and marked, as it may repeat one of the list's rows
            caption = [r.model_copy(update={"flags": ", ".join(filter(None, [r.flags, "caption_with_list"]))}) for r in caption]
        return records + caption + ([mail] if mail else [])

    def _text_lot(self, m: Message, items: list, versions: dict, text_list: bool) -> list[Record]:
        """DEC-094: a lot written as text (a list of more than text_list_over_items items, or a price for the whole
        batch): its own lot record, with its rows priced as a file lot's are (the list's assumptions, the processor
        from the model, NJT's storage and device rules) and quoted on the Lots tab; the trader gets no price."""
        own = dict(**self._base(m, "-lot"))
        rows = []
        resolved = self._model_cpus(m, items)
        self._prefetch_specs([it for it, _ in resolved])
        self._prefetch_erp([it for it, _ in resolved])
        for n, (it, flag) in enumerate(resolved, start=1):
            r = self.item(m, f"-{n}", it, versions, listed=True)
            flags = ", ".join(dict.fromkeys(filter(None, [*_split(flag), *_split(r.flags), TEXT_LIST if text_list else ""])))
            rows.append(r.model_copy(update={"flags": flags, "lot_id": own["record_id"]}))
        lines = lots.quote_lines([r.model_dump() for r in rows])
        totals = lots.summary(lines, self.s.pricing.cash_gst_factor)
        whole = [it.price_text for it in items if it.price_text and normalise(it, self.s.pricing).lot_price_inr is not None]
        lot = {**totals, "lot_ref": lots.lot_ref(m.text, None), "list_price": "; ".join(dict.fromkeys(whole)),
               "quotation": self._quotation(m, lines, totals, None, None)}
        reason = (f"text: {'a list of ' + str(len(items)) + ' items' if text_list else 'a price for the whole lot'}; "
                  f"quoted as a lot: {totals['units']} units in {totals['lines']} lines"
                  + (f", {totals['units_not_priced']} units not priced" if totals["units_not_priced"] else ""))
        return [Record(**own, **versions, status="lot_quoted", reason=reason[:300], lot=lot), *rows]

    def document(self, m: Message, context: list[Message]) -> list[Record] | None:
        """A stock list sent as a PDF, a spreadsheet or a picture (spec §13, DEC-121): every row an item, priced and
        routed like a text item, plus the file's own record. A picture with no list in it (a photo of the laptops)
        is linked as every photo was: None. The caption goes with the file, for terms that cover the whole list
        (it is also read on its own, by _records). None when the file isn't one to read (another kind, switched
        off, not on disk, or next to an export without export_files): it is linked for a buyer as before."""
        d = self.s.documents
        if (not {"pdf": d["pdf_enabled"], "spreadsheet": d["xlsx_enabled"], "photo": d.get("image_enabled")}.get(m.attachment_kind)
                or (m.source == "export" and not self.export_files) or not (path := self.file(m))):
            return None
        kind = m.attachment_kind
        own = dict(**self._base(m, "-att"), attachment_kind=kind)
        layouts: list[FileLayout] = []  # what each column holds (DEC-091), for the quotation's Details
        joined: dict = {}  # DEC-114: list sheets with their inspection's values; and the inspection sheets used

        def layout(raw: dict) -> dict | None:
            """DEC-091: one small call names the columns, so rows are grouped on the device's own columns; if it
            fails, the reader merges as before and nothing is lost."""
            try:
                result = read_layout(self.llm, m, documents.preview(raw))
            except Exception:
                self.calls.append({"line": m.line_no, "source": "error"})
                return None
            self.calls.append({"line": m.line_no, "source": "local cache" if result.from_cache else "api",
                               **({} if result.from_cache else result.usage.__dict__)})
            parsed, sheets, used = lots.inspection_join(result.parsed, raw)  # DEC-114: inspection wins, by serial
            layouts.append(parsed)
            joined.update(sheets=sheets, used=used)
            groups = lots.grouping(parsed, {**raw, **sheets})
            for name, lines in sheets.items():
                if name in groups:
                    groups[name].lines = lines
            return groups

        try:
            doc = documents.read(path, pages_per_call=d["pages_per_call"], rows_per_call=d["rows_per_call"],
                                 max_pages=d["max_pages"], max_rows=d["max_rows"], max_mb=d["max_file_mb"],
                                 source_sheet=d.get("source_sheet_marker"), merge=d.get("merge_repeated_rows", True),
                                 layout=layout if kind == "spreadsheet" and self.llm else None)
        except documents.TooLarge as e:
            return [Record(**own, status="document_too_large", reason=f"{kind}: {e}")]
        except (documents.Unreadable, OSError) as e:
            return [Record(**own, status="document_unreadable", reason=f"{kind}: {e}")]
        records: list[Record] = []
        failed, notes, list_prices, kinds = 0, [], [], set()
        failed_chunks: list = []  # the parts whose reading failed: their lines are in the quotation, unpriced (DEC-111)
        read: list[tuple] = []  # every row, priced once the lot's models are resolved (DEC-092)
        for chunk in doc.chunks:
            try:
                result = extract_document(self.llm, m, chunk, context, self.s.llm.document_model, d["max_output_tokens"])
            except Exception as e:  # this part only: the others' items stand
                self.calls.append({"line": m.line_no, "source": "error"})
                failed += 1
                failed_chunks.append(chunk)
                records.append(self._failed(m, f"-x{failed}", f"reading {chunk.label}", e, attachment_kind=kind,
                                            model=self.s.llm.document_model or self.s.llm.model,
                                            prompt_version=DOCUMENT_PROMPT_VERSION))
                continue
            self.calls.append({"line": m.line_no, "source": "local cache" if result.from_cache else "api",
                               **({} if result.from_cache else result.usage.__dict__)})
            ex = result.parsed
            kinds.add(ex.document_kind)
            versions = dict(model=result.model, prompt_version=DOCUMENT_PROMPT_VERSION, intent="new_offer")
            for it in ex.items:
                # the page within the part the model saw, made the file's page; one outside the part is a misreading
                page = chunk.first_page + it.page - 1 if doc.kind == "pdf" and it.page and 1 <= it.page <= chunk.pages else None
                row = None if doc.kind == "xls" else it.row  # an old .xls had no row numbers from us: the model's would be guesses
                merged = chunk.counts.get(row) if row else None  # one line for identical rows: its count is the quantity
                if merged and it.qty in (None, 1):
                    it = it.model_copy(update={"qty": merged})
                read.append((chunk, it, versions, page, row, merged))
            list_prices += [ex.list_price_text] if ex.list_price_text else []
            notes += [ex.no_items_reason] if ex.no_items_reason and not ex.items else []
        # DEC-221: a row naming a server, a switch, a printer... (and no computer), read with no device: not an item; its
        # line goes to the quotation for a person to price, as every line the reader leaves out does (DEC-111)
        read = [t for t in read if not (t[1].device_type in (None, "unknown")
                                        and lots.not_a_computer(t[1].raw_span, t[1].model_raw, t[1].brand))]
        read, alternatives = _one_line_each(read, (getattr(self.s, "lots", None) or {}).get("row_alternatives", "lower"))
        cpus = self._model_cpus(m, [it for _, it, *_ in read], [chunk.sheet for chunk, *_ in read])
        cpus = [(it, ", ".join(filter(None, [flag, alternatives.get(n, "")]))) for n, (it, flag) in enumerate(cpus)]
        self._prefetch_specs([it for it, _ in cpus])
        self._prefetch_erp([it for it, _ in cpus])
        for (chunk, _, versions, page, row, merged), (it, cpu_flag) in zip(read, cpus):
            n = sum(r.item_index is not None for r in records) + 1
            r = self.item(m, f"-d{n}", it, versions, listed=True)
            rows_merged = len(chunk.members.get(row) or []) > 1 if chunk.members else bool(merged)
            flags = ", ".join(dict.fromkeys(filter(None, [*_split(cpu_flag), *_split(r.flags),
                                                          "identical_rows_merged" if rows_merged else ""])))
            records.append(r.model_copy(update={"attachment_kind": kind, "page": page, "row": row, "flags": flags,
                                                "sheet": chunk.sheet, "units": chunk.members.get(row) or []}))
        items = sum(r.item_index is not None for r in records)
        returned = {(chunk.sheet, row) for chunk, _, _, _, row, _ in read}  # the lines the reader gave back (DEC-111)
        if not items and failed:  # nothing read: one record, for a buyer to open the file (Escalations)
            why = "; ".join(r.reason for r in records)
            return [Record(**own, status="attachment_linked", reason=f"{kind}: nothing read: {why}"[:300])]
        if not items and doc.kind == "image":  # DEC-121: a photo, not a list: linked for a person, as before, with what
            seen = "; ".join(dict.fromkeys(n for n in notes if n))  # the reader saw in it (DEC-152)
            return [Record(**own, status="attachment_linked",
                           reason=("a photo, not a stock list" + (f" (the reader saw: {seen})" if seen else ""))[:300])]
        unit = {"pdf": "page", "image": "image"}.get(doc.kind, "row") + ("s" if doc.size != 1 else "")
        merged = f" ({doc.lines} after merging identical rows)" if doc.lines and doc.lines < doc.size else ""
        read = f"{kind}: {f'{doc.size} {unit}{merged}, ' if doc.size else ''}{items} items read" + (f", {failed} parts failed" if failed else "")
        # A price for the whole list goes to a buyer: it can't be split across the rows (DEC-026)
        status = f"{kind}_no_items" if not items else "document_lot_price" if list_prices else "document_read"
        if not items and kinds and kinds <= PAPERWORK:  # an invoice, e-way bill, ledger…: recorded, not a buyer's job (DEC-048)
            status = "document_not_offer"
        lot = None
        if items:  # DEC-091: a stock list is a lot, quoted as a whole for the buyer; its rows live in the quotation
            unread = self._unread_lines(m, doc, returned, failed_chunks, kind, items)
            records += unread
            records = [r.model_copy(update={"lot_id": own["record_id"]}) if r.item_index is not None else r for r in records]
            lines = lots.quote_lines([r.model_dump() for r in records if r.lot_id])
            totals = lots.summary(lines, self.s.pricing.cash_gst_factor, doc.units)
            lot = {**totals, "units_not_read": sum(r.qty or 0 for r in unread), "lot_ref": lots.lot_ref(m.text, _file_label(m)),
                   "list_price": "; ".join(dict.fromkeys(list_prices)),
                   "quotation": self._quotation(m, lines, totals, doc, layouts[0] if layouts else None, joined)}
            status = "lot_quoted"
            read += (f"; quoted as a lot: {totals['units']} units in {totals['lines']} lines"
                     + (f", {totals['units_not_priced']} units not priced" if totals["units_not_priced"] else ""))
            if not totals["units_match_file"]:
                read += f"; the file holds {totals['expected_units']} units: check the quotation"
        reason = "; ".join([read, *(f"a price for the whole list: {p}" for p in dict.fromkeys(list_prices)),
                            *(k.replace("_", " ") for k in sorted(kinds - {"stock_list", "other"})), *dict.fromkeys(notes)])
        return [Record(**own, status=status, reason=reason[:300], lot=lot), *records]

    def requote(self, m: Message, lot: dict, rows: list[dict]) -> dict:
        """DEC-225: a lot read from several pictures sent together, quoted as one list: its totals and a new
        quotation over every picture's lines (m: the first picture). The earlier quotation file stays as it was."""
        lines = lots.quote_lines(rows)
        totals = lots.summary(lines, self.s.pricing.cash_gst_factor)
        return {**lot, **totals, "quotation": self._quotation(m, lines, totals, None, None)}

    def _unread_lines(self, m: Message, doc, returned: set, failed_chunks: list, kind: str, items: int) -> list[Record]:
        """DEC-111: every line of a grouped sheet sent to the reader that it didn't return (a monitor, a switch, a
        printer, a part whose reading failed) is a line of the lot with no price, as NJT's lot-quotation skill keeps
        every unit: the row as the list wrote it, its units, and why, for a person to price by hand."""
        out = []
        for chunk in doc.chunks:
            g = doc.grouping.get(chunk.sheet)
            for row, members in (chunk.members or {}).items():
                if (chunk.sheet, row) in returned:
                    continue
                cells = next((line.cells for line in doc.sheets.get(chunk.sheet, []) if line.row == row), [])
                shown = [cells[j].strip() for j in (g.key if g else range(len(cells))) if j < len(cells) and cells[j].strip()]
                listed = " | ".join(shown)[:120] or f"row {row}"
                why = ("this part of the list couldn't be read: price by hand" if chunk in failed_chunks
                       else "not read as a laptop or desktop: price by hand")
                n = items + len(out) + 1
                out.append(Record(**self._base(m, f"-d{n}"), model=self.s.llm.document_model or self.s.llm.model,
                                  prompt_version=DOCUMENT_PROMPT_VERSION, item_index=n, attachment_kind=kind, row=row,
                                  sheet=chunk.sheet, units=members, qty=len(members), status="not_read", reason=why,
                                  item=listed, extracted={"model_raw": listed, "raw_span": listed}))
        return out

    def _quotation(self, m: Message, lines: list, totals: dict, doc, layout, joined: dict | None = None) -> str:
        """DEC-091: the lot's quotation workbook, named as NJT names theirs; its file name, or "" if it couldn't be
        written (the lot's row says so; nothing else depends on it)."""
        trader = m.sender or m.chat_name or m.sender_phone or "Trader"
        folder = ROOT / ((getattr(self.s, "lots", None) or {}).get("quotation_dir") or "data/out/quotations")
        name = lot_workbook.file_name(trader, totals["units"], m.sent_at)
        path, n = folder / name, 2
        while path.exists():
            path, n = folder / name.replace(".xlsx", f"-{n}.xlsx"), n + 1
        assumed = self.s.documents.get("list_assumptions") or {}
        leaves_out = ("assumed, and named on each line: " + ", ".join(f"{k} {v}" for k, v in assumed.items())
                      if assumed else "asked")
        basis = [
            ("Quotation", f"{trader}: {totals['units']} units in {totals['lines']} lines"),
            ("Received", f"{m.sent_at:%d %b %Y %H:%M}"),
            ("Lot", lots.lot_ref(m.text, _file_label(m)) or "(no name given)"),
            ("Units in the file", str(totals["expected_units"] or "not counted (read by the model)")),
            ("Units in this quotation", str(totals["units"])),
            ("Pricing", "NJT's Target-ROCE quotation template with the master quotation sheet's rates "
                        f"(pricing version {self.sheet.sheet_hash})"),
            ("Quotes", f"per unit, GST included; the cash equivalent is the quote / {self.s.pricing.cash_gst_factor:g}"),
            ("Grade", "As Is by default; set a line's Grade (column P) to Grade A, or pick another processor, RAM or "
                      "storage from its drop-downs, and the line recalculates"),
            ("Assumptions", "NJT's quotation template's, with the numbers the agent priced with: the master's selling "
                            "prices, RAM and storage rates, K, C and GST; edit a value and every line recalculates"),
            ("Check", "the column after the agent's quotes: the line's Quote Price minus the agent's, 0 while the "
                      "line is as the agent priced it"),
            ("What the list leaves out", leaves_out),
            ("Agent", f"pipeline {self.s.pipeline_version}, config {self.s.config_hash}"),
        ]
        title = f"{trader} - {totals['units']} units - received {m.sent_at:%d %b %Y} - quotes per unit, GST included"
        try:
            lot_workbook.write(path, title=title, lines=lines, totals=totals, cash_factor=self.s.pricing.cash_gst_factor,
                               raw=doc.sheets if doc else {}, layout=layout, basis=basis,
                               details_from=_details_from(doc, joined), engine=self.sheet)  # DEC-123: NJT's template
        except Exception as e:  # the lot is recorded either way; its row says the file is missing
            print(f"quotation not written: {type(e).__name__}: {e}")
            return ""
        return path.name

    def _list_assumptions(self, q) -> dict:
        """What documents.list_assumptions fills in for a stock list's row that leaves it out."""
        a = self.s.documents.get("list_assumptions") or {}
        fill = {k: a[k] for k in ("working", "touch", "gpu_gb", "ram_gb") if a.get(k) is not None and getattr(q, k) is None}
        if a.get("screen") == "blank" and q.screen_in is None:
            fill["screen_blank"] = True
        if a.get("storage_gb") is not None and q.storage_gb is None:  # NJT's base config for a lot (DEC-092)
            fill["storage_gb"] = a["storage_gb"]
            if a.get("storage_type") and q.storage_type is None:
                fill["storage_type"] = a["storage_type"]
        return fill

    def _spec_check(self, m: Message, q, listed: bool = False) -> dict | None:
        """DEC-095: the offer's stated specs against its model's, from one web search per model (cached); None when
        it isn't checked (switched off, no model named, offline), "unknown" when the search found nothing usable. A
        list's row (DEC-113): only a model searched for the list (specs.max_models_per_lot) or looked up before;
        else "not_checked", never a search of its own."""
        cfg = getattr(self.s, "specs", None) or {}
        if listed and not cfg.get("lots", True):  # DEC-120: a lot's row against NJT's model table, not the web
            lot_cfg = self.s.lots or {}
            if not lot_cfg.get("check_generation", True):
                return None
            brand = canonical_brand(q.brand) or brand_from_lot_model(q.model)
            return lots.generation_check(lot_cfg.get("model_cpu") or {}, brand, q.model, q.cpu_tier, q.cpu_gen)
        if not (self.check_specs and cfg.get("enabled") and self.llm) or not (name := specs.model_name(q.brand, q.model)):
            return None
        if listed and name not in self._searched:
            try:
                result = specs.lookup(self.llm, name, cfg, cache_only=True)
            except Exception:
                return {"status": "not_checked", "mismatches": [], "fields": [], "model": "", "source": ""}
            return specs.check(result.parsed, {k: getattr(q, k) for k in ("device_type", "cpu_tier", "cpu_gen", "screen_in",
                                                                           "touch", "gpu_gb", "ram_gb", "ram_type")})
        try:
            result = specs.lookup(self.llm, name, cfg)
        except Exception:
            self.calls.append({"line": m.line_no, "source": "error"})
            return specs.check(None, {})
        self.calls.append({"line": m.line_no, "source": "local cache" if result.from_cache else "api",
                           **({} if result.from_cache else result.usage.__dict__)})
        return specs.check(result.parsed, {k: getattr(q, k) for k in ("device_type", "cpu_tier", "cpu_gen", "screen_in",
                                                                       "touch", "gpu_gb", "ram_gb", "ram_type")})

    def _prefetch_specs(self, items: list) -> None:
        """DEC-095: a lot's models searched before its rows are priced, several at once (specs.parallel), the most
        units first, at most specs.max_models_per_lot; the rows then find them in the cache."""
        cfg = getattr(self.s, "specs", None) or {}
        if not (self.check_specs and cfg.get("enabled") and self.llm and cfg.get("lots", True)):  # DEC-120: off for lots
            return
        units: dict[str, int] = {}
        for it in items:
            if name := specs.model_name(canonical_brand(it.brand) or it.brand, it.model_raw):
                units[name] = units.get(name, 0) + (it.qty or 1)
        names = sorted(units, key=lambda n: -units[n])[: cfg.get("max_models_per_lot", 30)]
        self._searched |= set(names)  # DEC-113: the rows of every other model don't search on their own
        if not names:
            return
        from concurrent.futures import ThreadPoolExecutor

        def one(name: str) -> None:
            try:
                specs.lookup(self.llm, name, cfg)
            except Exception:
                pass  # its rows say "couldn't check"

        with ThreadPoolExecutor(max(1, cfg.get("parallel", 6))) as pool:
            list(pool.map(one, names))

    def _model_cpus(self, m: Message, items: list, sheets: list[str] | None = None) -> list[tuple]:
        """DEC-092 (lots only): each row's processor tier and generation, when it doesn't say, from its model: NJT's
        table (lots.model_cpu) first, then one call on the lot's remaining models (lots.guess_cpu), the processor each
        most commonly shipped with, the lowest when several. A guess the model isn't sure of is left out: the row
        stays unpriced. (item, flag) per row, in order."""
        cfg = getattr(self.s, "lots", None) or {}
        out, pending = [], {}
        sheet_of = sheets or [""] * len(items)
        told = Counter(d for n, it in enumerate(items) if (d := it.device_type if it.device_type not in (None, "unknown")
                       else self._erp_device(it.model_raw) or lots.device_from_words(it.brand, it.model_raw, sheet_of[n])))
        usual = told.most_common(1)[0][0] if told and told.most_common(1)[0][1] * 3 >= sum(told.values()) * 2 else "laptop"
        for n, it in enumerate(items):
            flag = ""
            named = canonical_brand((it.model_raw or "").split()[0]) if (it.model_raw or "").split() else None
            if named not in BRAND_NAMES and it.model_raw and (  # the maker written just before the model (DEC-221)
                    before := re.search(rf"([A-Za-z]+)\s+{re.escape(it.model_raw.strip())}", it.raw_span or "", re.I)):
                named = canonical_brand(before[1])
            if named in BRAND_NAMES and named != canonical_brand(it.brand):  # "DELL VOSTRO 3669" in an "HP" maker
                it, flag = it.model_copy(update={"brand": named}), "brand_from_model_words"  # column (DEC-220, F3)
            if it.cpu_gen is None and it.cpu_tier in (None, "i3", "i5", "i7", "i9") and (
                    found := gen_from_processor_number(it.raw_span, it.cpu_tier)):  # DEC-220 (F1): before the table
                it = it.model_copy(update={"cpu_tier": found[0], "cpu_gen": found[1], "cpu_vendor": it.cpu_vendor or "intel"})
                flag = ", ".join(filter(None, [flag, "gen_from_processor_number"]))
            if it.device_type in (None, "unknown") and (device := self._erp_device(it.model_raw)):
                it, flag = it.model_copy(update={"device_type": device}), ", ".join(filter(None, [flag, "device_from_erp_model"]))
            if it.device_type in (None, "unknown"):  # DEC-093: laptop or desktop from the model's words (NJT's skill);
                # words that don't tell: priced as a laptop, as the skill's builder prices its "Others"
                if device := lots.device_from_words(it.brand, it.model_raw, (sheets or [""] * len(items))[n]):
                    it, flag = it.model_copy(update={"device_type": device}), ", ".join(filter(None, [flag, "device_from_model_words"]))
                else:  # DEC-220 (F3): as most of the list's rows that say (a list of desktops, its misspelt models too)
                    it, flag = it.model_copy(update={"device_type": usual}), ", ".join(filter(None, [flag, "device_type_assumed"]))
            if (it.cpu_tier is None or it.cpu_gen is None) and it.model_raw:
                brand = canonical_brand(it.brand) or brand_from_lot_model(it.model_raw)  # DEC-110: "L14" is a ThinkPad
                found = lots.model_cpu(cfg.get("model_cpu") or {}, brand, it.model_raw)
                if found and (filled := _with_cpu(it, *found)) is not None:
                    it, flag = filled, ", ".join(filter(None, [flag, "cpu_from_model_table"]))
            if (it.cpu_tier is None or it.cpu_gen is None) and it.model_raw and cfg.get("guess_cpu", True):
                kind = f" ({it.device_type})" if it.device_type not in (None, "unknown") else ""
                pending.setdefault(" ".join(filter(None, [it.brand, it.model_raw])) + kind, []).append(len(out))
            out.append((it, flag))
        if not pending or not self.llm:
            return out
        names = list(pending)
        try:
            result = guess_models(self.llm, names)
        except Exception:
            self.calls.append({"line": m.line_no, "source": "error"})
            return out
        self.calls.append({"line": m.line_no, "source": "local cache" if result.from_cache else "api",
                           **({} if result.from_cache else result.usage.__dict__)})
        for g in result.parsed.models:
            if g.confidence == "low" or not 1 <= g.index <= len(names) or not (g.cpu_tier or g.cpu_gen):
                continue
            for i in pending[names[g.index - 1]]:
                it, flag = out[i]
                if (filled := _with_cpu(it, g.cpu_tier, g.cpu_gen)) is not None:
                    out[i] = (filled, ", ".join(filter(None, [flag, "cpu_guessed_from_model"])))
        return out

    def file(self, m: Message) -> Path | None:
        """The message's file on disk: stored on receipt (live, under the project) or next to an export."""
        if not m.media_ref or m.media_ref.startswith("http"):
            return None
        ref = Path(m.media_ref)
        bases = [Path(m.source_file).parent] if m.source_file else []
        for p in [ref] if ref.is_absolute() else [b / ref for b in [*bases, ROOT]]:
            if p.is_file():
                return p
        return None

    def item(self, m: Message, suffix: str, item: ExtractedItem, versions: dict, listed: bool = False,
             model_asked: bool = False) -> Record:
        """One offer item's record, before decide(). The eval also runs gold items through here. `listed`: a row of a
        lot, a file's or a text's (DEC-091, DEC-094): both grades' targets, the list's assumptions, NJT's lot rules.
        `model_asked`: the model was asked once and not given (DEC-210): never asked again, the engine prices it."""
        try:
            return self._price_item(m, suffix, item, versions, listed, model_asked)
        except Exception as e:
            return self._failed(m, suffix, "pricing", e, intent=versions["intent"], asks=versions.get("asks", []), model=versions["model"],
                                prompt_version=versions["prompt_version"], item_index=item.item_index, item=_summary(item),
                                qty=item.qty, extracted=item.model_dump())

    def carried(self, m: Message, r: dict, before: dict | None, before_flags: str | None = None,
                standing: dict | None = None) -> Record | None:
        """DEC-060: an answer or revision linked to an offer, r, laid over the offer as it was read before: what this
        reading states wins, everything it leaves out is kept, then priced and decided again. None when the reading
        already holds everything the offer had. Memory: a term the trader said for all their stock (standing) fills
        only what the merged offer still lacks, and a value the offer had from memory keeps its flag (before_flags:
        the offer's own), so a remembered term never passes for a stated one (a counter never goes alone on it)."""
        now = r.get("extracted")
        if not (now and before):
            return None
        now = gst.answered(now, before, m.text)  # "18%": the GST rate of the price we have (PUR-CR-024)
        now, unsaid = evidenced(now, before, m.text)  # DEC-211: never another offer's specs from the chat around
        item = carry_over(before, now)
        kept = _kept_from_memory(before_flags, before, item, now)
        item, filled = _standing_fill(item, standing)
        if item == r["extracted"] and not kept:
            return None
        versions = dict(model=r.get("model"), prompt_version=r.get("prompt_version"), intent=r.get("intent"),
                        asks=r.get("asks") or [])
        asked = MODEL_NOT_GIVEN in _split(before_flags)  # DEC-210: asked once already
        rec = self.item(m, r["record_id"].removeprefix(m.message_id), ExtractedItem(**item), versions, model_asked=asked)
        rec = self.decided(self._barebone(rec) if BAREBONE in _split(before_flags) else rec, True)  # DEC-244: stays one
        return rec.model_copy(update={"flags": ", ".join(dict.fromkeys(filter(None, [*_split(rec.flags), "details_carried_over",
                                                                                     *kept, *filled,
                                                                                     MODEL_NOT_GIVEN if asked else "",
                                                                                     "answer_specs_not_in_message" if unsaid else ""])))})

    def assumed(self, m: Message, r: dict, fields: list[str], standing: dict | None = None) -> Record | None:
        """DEC-117 (finish the flow, DEC-085): an offer whose questions ran out, laid over the offer as it was read with
        what decide.assume_after_asks gives each of these details (non-touch, no graphics card, working, cash, As Is
        (DEC-119); no RAM and no SSD priced as none), the screen from the model when its specs give one size (else the
        config's), each flagged; then priced and decided again. None when none of them has a default."""
        before, values = r.get("extracted"), self.s.decide.get("assume_after_asks") or {}
        update, flags = {}, []
        if before:  # memory: a term the trader said for all their stock comes before an agreed default
            filled, flags = _standing_fill(before, standing, {AFTER_ASKS_KEYS.get(f, f) for f in fields})
            update = {k: v for k, v in filled.items() if before.get(k) != v}
        asked = WHICH_MODEL in fields or MODEL_NOT_GIVEN in _split(r.get("flags"))  # DEC-210: asked once, not given
        if WHICH_MODEL in fields:
            flags.append(MODEL_NOT_GIVEN)
        for f in (f for f in fields if f in values and before and AFTER_ASKS_KEYS.get(f, f) not in update):
            if f == WHICH_MODEL:
                continue  # nothing to fill: the engine prices it as it is
            if f == "screen_in" and (size := self._model_screen(before.get("brand"), before.get("model_raw"))):
                update[f], flag = size, "screen_from_model"
            else:
                update[AFTER_ASKS_KEYS.get(f, f)] = values[f]
                flag = f"condition_assumed_{values[f]}" if f == "condition" else AFTER_ASKS_FLAGS[f]
            flags.append(flag)
        if not update and not (WHICH_MODEL in fields and before):
            return None
        versions = dict(model=r.get("model"), prompt_version=r.get("prompt_version"), intent=r.get("intent"),
                        asks=r.get("asks") or [])
        item = ExtractedItem(**{**before, **update})
        flags = [*_kept_from_memory(r.get("flags"), before, {**before, **update}), *flags]
        rec = self.item(m, r["record_id"].removeprefix(m.message_id), item, versions, model_asked=asked)
        rec = self.decided(self._barebone(rec) if BAREBONE in _split(r.get("flags")) else rec, True)  # DEC-244
        return rec.model_copy(update={"flags": ", ".join(dict.fromkeys(filter(None, [*_split(rec.flags), *flags])))})

    def _model_screen(self, brand: str | None, model: str | None, fetch: bool = False, line: int | None = None) -> float | None:
        """DEC-117: the model's screen size when its specs (the web check's cache, DEC-095) give exactly one. fetch
        (DEC-138: before asking a text offer's screen): searched when not in the cache, the search the spec check
        makes anyway, so it costs nothing more."""
        cfg = getattr(self.s, "specs", None) or {}
        name = specs.model_name(canonical_brand(brand) or brand, model)
        if not (self.check_specs and cfg.get("enabled") and self.llm and name):
            return None
        try:
            result = specs.lookup(self.llm, name, cfg, cache_only=not fetch)
        except Exception:
            return None
        if fetch:
            self.calls.append({"line": line, "source": "local cache" if result.from_cache else "api",
                               **({} if result.from_cache else result.usage.__dict__)})
        spec = result.parsed
        sizes = sorted(set(spec.screen_sizes_in or [])) if spec and spec.found else []
        return sizes[0] if len(sizes) == 1 else None

    def _price_item(self, m: Message, suffix: str, item: ExtractedItem, versions: dict, listed: bool = False,
                    model_asked: bool = False) -> Record:
        cfg = self.s.pricing
        n = normalise(item, cfg)
        if listed and not n.query.brand and (brand := brand_from_lot_model(item.model_raw)):  # DEC-110: L470 is Lenovo's
            n.query = n.query.model_copy(update={"brand": brand})
            n.flags.append("brand_from_model")
        if not n.query.brand and (brand := self._erp_brand(item.model_raw)):
            n.query = n.query.model_copy(update={"brand": brand})  # DEC-214: "5490" is the ERP's Dell 5490
            n.flags.append("brand_from_erp_model")
        if (not listed and cfg.screen_from_model and n.query.device_type == "laptop" and n.query.screen_in is None
                and (size := self._model_screen(n.query.brand, item.model_raw, fetch=True, line=m.line_no))):
            n.query = n.query.model_copy(update={"screen_in": size})  # "Latitude 5430": 14", never asked (DEC-138)
            n.flags.append("screen_from_model")
        summary = _summary(item.model_copy(update={"brand": n.query.brand, "screen_in": n.query.screen_in}))
        q = n.query
        if listed:  # DEC-093: a lot's row priced as NJT's lot-quotation skill does (storage)
            q = n.query = n.query.model_copy(update={"lot_rules": True})
        dm = self.demand.match(q.device_type, q.brand, q.model, q.cpu_tier, q.cpu_gen) if self.demand else None
        demand = dict(demand_match=dm.result if dm else "no_demand_data",
                      requirement_ref=self.demand.ref(dm.req_ids) if dm else "",
                      requirements=self.demand.describe(dm.req_ids) if dm else "",
                      requirement_ids=", ".join(dm.req_ids) if dm else "")
        if dm:
            n.flags += [*dm.flags, *(["demand_partial"] if dm.result == "partial" else [])]
        if n.condition == "grade_b" and not listed:  # never priced: a buyer handles it (DEC-023); a lot's row is (DEC-091)
            return Record(**self._base(m, suffix), **versions, **demand, item_index=item.item_index, extracted=item.model_dump(),
                          item=summary, condition=n.condition, gst_terms=n.gst_terms, qty=n.qty,
                          their_price_inr=n.unit_price_inr, status="grade_b", reason="Grade B is not priced (DEC-023)",
                          flags=", ".join(dict.fromkeys(n.flags)))
        priced = engine = self.sheet.price(n.query)
        # DEC-195: the ERP's As Is price, when switched on; list rows too (DEC-197); asked first for a named model (DEC-215)
        erp = self._erp_quote(n.query, priced, n.condition, listed)
        erp_first = bool(erp) and self._erp_first(n.query, engine, n.condition, listed)
        if erp and erp.status == "priced":
            # the engine's Grade A on assumed specs, while the ERP gives none (DEC-215, DEC-233)
            reference = self._grade_a_reference(n.query, engine) if erp_first and not erp.grade_a_cost else None
            priced = erp_pricing.apply(reference or priced, erp, self.s)
            if reference:
                priced = priced.model_copy(update={"flags": [*priced.flags, "grade_a_on_assumed_specs"]})
            if n.condition == "grade_a" and "grade_a" not in priced.targets:  # no Grade A in the ERP yet (DEC-198)
                priced = priced.model_copy(update={
                    "status": "ask_njt", "reason": "Grade A isn't in the ERP yet, and our engine can't price this offer"})
        flags = n.flags + priced.flags + (erp.flags if erp and erp.status != "priced" else [])
        missing = list(dict.fromkeys(priced.missing_fields + n.missing))
        if erp_first and (only := self._erp_missing(engine, erp, n.missing)) is not None:
            missing = only  # DEC-215: only what the ERP prices by, and the deal terms
        if self._asks_model(item, listed, model_asked):
            missing.append(WHICH_MODEL)  # DEC-210: no model named, the ERP pricing: asked once, in the first message
        basis = target = quote = ratio = None
        grades: dict = {}
        reference = False
        assumed = None  # a list row priced only by assuming what it left out: that pricing's labels
        if listed and (fill := self._list_assumptions(q)):
            # A stock list's row: what the list leaves out is assumed, never asked (TBC with NJT).
            # The targets that gives are for the buyer only: never compared with the trader's price, never sent.
            filled = {*fill, *(['screen_in'] if fill.get('screen_blank') else [])}
            missing = [f for f in missing if f not in filled]  # what wasn't filled still shows as missing
            if priced.status == "incomplete":
                again = self.sheet.price(q.model_copy(update=fill))
                if (erp_again := self._erp_quote(q.model_copy(update=fill), again)) is not None:
                    erp = erp_again  # DEC-197: the ERP prices the row on what the list's assumptions give it too
                    if erp_again.status == "priced":
                        again = erp_pricing.apply(again, erp_again, self.s)
                flags += [ASSUMED_FLAGS[k] for k in fill if k in ASSUMED_FLAGS] + [f for f in again.flags if f not in flags]
                if again.status == "priced":
                    grades, reference, assumed = _both_grades(again, cfg), True, again
                elif again.status in ("ask_njt", "impossible_config"):  # the template can't price it even so
                    priced = again
        if priced.status == "priced":
            basis, target, tflags = target_for(priced, n.condition, cfg)
            # both grades, for the buyer only, never compared or sent (DEC-045, DEC-090): a lot's row, and since
            # DEC-174 every offer, its grade stated or not (NJT's feedback, 26 Nov: the Grade A target in the Offers Log)
            grades = _both_grades(priced, cfg)
            flags += tflags
            quote = priced.targets[basis].quote_inr if basis else None
            if target and PER_PIECE_IN_BAND in n.flags and (n.qty or 0) > 1 and n.unit_price_inr \
                    and n.unit_price_inr / n.qty >= cfg.lot_reading_min_unit_inr \
                    and n.unit_price_inr / cfg.gst_compare_divisors.get(n.gst_terms, 1.0) > cfg.lot_reading_over_target * target:
                # DEC-137: per piece it would be far above the target, for the lot a fair price a piece: the lot's
                n.unit_price_inr = n.unit_price_inr / n.qty
                flags = [f for f in flags if f != PER_PIECE_IN_BAND] + ["lot_price_assumed_from_target"]
            # asked, not assumed (DEC-032; "GST extra" without 9% or 18%: PUR-CR-024)
            gst_asked = (n.gst_terms == "unknown" and cfg.ask_gst_terms) or (n.gst_terms == "plus_gst" and cfg.ask_gst_rate)
            if target and target > 0 and n.unit_price_inr and not gst_asked:
                if n.gst_terms == "unknown":
                    flags.append("gst_terms_assumed_cash")  # DEC-020, when ask_gst_terms is off
                # Unrounded: the band's edge is compared exactly; the sheet shows it rounded.
                ratio = n.unit_price_inr / cfg.gst_compare_divisors.get(n.gst_terms, 1.0) / target
        if priced.status == "impossible_config":
            flags.append("impossible_config")
        status = priced.status  # priced, incomplete, ask_njt or impossible_config: decide() applies §9
        if reference:  # priced only by assuming: nothing to compare; asked only what the list must state
            status = "incomplete" if missing else "reference_priced"
        source = _price_source(erp, assumed or priced, None if listed else basis, bool(self.erp and self.erp.on))
        if old := _old_i3(q, self.s):
            if listed:  # DEC-201: an old i3 in a lot at a fixed value a unit, the ERP's and the engine's aside
                cash = round(old / cfg.cash_gst_factor, 2) if cfg.target_includes_gst else old
                grades = {**grades, "quote_as_is_inr": old, "quote_grade_a_inr": old, "target_as_is_inr": cash,
                          "target_grade_a_inr": cash}
                flags.append("old_i3_lot_value")
                source = f"fixed: an old i3, {old:g} a unit (DEC-201)"
            elif status not in ("needs_human", "grade_b"):  # DEC-201, DEC-210: a single one, NJT doesn't buy
                status = "old_generation"
                flags.append("old_i3_not_bought")
        shown = assumed or priced
        labels = shown.labels.model_dump(exclude_none=True) if shown.labels else {}
        spec = self._spec_check(m, q, listed)
        if spec and spec["status"] == "mismatch":
            flags.append("spec_mismatch")
        rec = Record(
            **self._base(m, suffix), **versions, **demand, item_index=item.item_index,
            price_source=source,
            erp_gaps=[dict(key=erp_pricing.gap_key(p), attribute=p.attribute, name=p.name, issue=p.issue,
                           column=p.column) for p in (erp.problems if erp else [])],
            item=summary, condition=n.condition, gst_terms=n.gst_terms, qty=n.qty, llm_confidence=item.llm_confidence,
            extracted=item.model_dump(), battery=item.battery_raw, display=item.display_raw, paint=item.paint_raw,
            paint_check=item.paint_check, screen_check=item.screen_check, battery_check=item.battery_check,
            their_price_inr=n.unit_price_inr, status=status, target_basis=basis,
            target_inr=round(target, 2) if target is not None else None, quote_inr=quote, ratio=ratio, **grades,
            missing=", ".join(missing), reason=priced.reason or "",
            flags=", ".join(dict.fromkeys(flags)), sheet_labels=_config(labels), labels=labels if listed else {},
            spec_check=spec,
        )
        if capture.active():  # nothing built while the capture is off
            capture.record("price_computed", ids={"record_id": rec.record_id, "message_id": m.message_id, "chat_id": m.chat_id},
                           payload={"query": q.model_dump(mode="json"), "listed": listed, "reference": reference,
                                    "normalised": {"unit_price_inr": n.unit_price_inr, "gst_terms": n.gst_terms, "qty": n.qty,
                                                   "condition": n.condition, "flags": n.flags},
                                    "result": priced.model_dump(mode="json"),
                                    "assumed_result": assumed.model_dump(mode="json") if assumed else None,
                                    "basis": basis, "target_inr": target, "quote_inr": quote, "ratio": ratio, "grades": grades,
                                    "gst_divisor": cfg.gst_compare_divisors.get(n.gst_terms, 1.0),
                                    "erp": {"status": erp.status, "reason": erp.reason, "flags": erp.flags,
                                            "request": erp.request.payload() if erp.request else None,
                                            "base_cost": erp.base_cost, "selling_price": erp.selling_price,
                                            "problems": [p.__dict__ for p in erp.problems]} if erp else None,
                                    "demand": {"result": dm.result, "req_ids": list(dm.req_ids), "flags": list(dm.flags)} if dm else None})
        return rec


def _old_i3(q, s: Settings) -> float | None:
    """DEC-201: an i3 of lots.old_i3_max_gen or older: its lot value a unit (lots.old_i3_unit_inr), else None."""
    cfg = getattr(s, "lots", None) or {}
    top, value = cfg.get("old_i3_max_gen"), cfg.get("old_i3_unit_inr")
    if top and value and q.cpu_tier == "i3" and q.cpu_gen and 1 <= q.cpu_gen <= top:
        return float(value)
    return None


def _price_source(erp: erp_pricing.ErpQuote | None, priced, basis: str | None, on: bool) -> str:
    """The Offers Log's price_source (DEC-195): whose target this is, and why the engine's when the ERP is on."""
    if priced.status != "priced":
        return ""
    if not on or erp is None:
        return "engine"
    if erp.status == "priced":  # DEC-233: Grade A is the ERP's once the API gives it
        return "engine: Grade A isn't in the ERP yet" if basis == "grade_a" and not erp.grade_a_cost else "ERP"
    return f"engine: {erp.reason}"


STANDING_FILLS = (("gst_terms", "gst_terms", "gst_terms_from_memory"), ("grade", "condition_norm", "condition_from_memory"))
MEMORY_FLAGS = {flag: field for _, field, flag in STANDING_FILLS}  # memory's flags → the reading's field each fills
TERMS_FROM_NOTE = "terms_from_buyer_note"  # DEC-217: a filled term came from a buyer's note


def _standing_fill(item: dict, standing: dict | None, only: set[str] | None = None) -> tuple[dict, list[str]]:
    """The item with the terms the trader said for all their stock filled where it has none (only: these fields),
    and the flags saying so."""
    update, why = {}, []
    for key, field, flag in STANDING_FILLS:
        if standing and standing.get(key) and item.get(field) in (None, "unknown") and (only is None or field in only):
            update[field] = standing[key]
            why.append(flag)
            if key in (standing.get("from_note") or ()):  # DEC-217: a buyer's note gave it: said back "as discussed"
                why.append(TERMS_FROM_NOTE)
    return {**item, **update}, list(dict.fromkeys(why))


def _kept_from_memory(flags: str | None, before: dict, item: dict, now: dict | None = None) -> list[str]:
    """Memory's flags on an offer whose remembered value still stands: the field unchanged, and not stated by the
    new reading (now)."""
    kept = [flag for flag, field in MEMORY_FLAGS.items() if flag in _split(flags or "") and item.get(field) == before.get(field)
            and (now is None or now.get(field) in (None, "unknown"))]
    return kept + ([TERMS_FROM_NOTE] if kept and TERMS_FROM_NOTE in _split(flags or "") else [])


def _with_standing(items: list, standing: dict | None) -> tuple[list, list[list[str]]]:
    """Memory (design 24 Nov 2026): GST terms or grade the trader said for all their stock fill what a new offer
    leaves out, flagged (the recap says them back); what the offer itself says wins. An answer or revision is filled
    only once it is laid over its offer (Pipeline.carried): what the offer already holds comes first."""
    out, flags = [], []
    for it in items:
        filled, why = ({}, []) if it.references_previous else _standing_fill(it.model_dump(), standing)
        out.append(it.model_copy(update={field: filled[field] for _, field, _ in STANDING_FILLS}) if why else it)
        flags.append(why)
    return out, flags


def _not_in_message(r: Record, it, m: Message) -> Record:
    """Memory (design 24 Nov 2026): the reader also sees two days of the chat and the trader's memory. An item that
    doesn't point back (references_previous false) whose words are mostly not in this message, or whose model or
    price isn't (the reader's own raw_span isn't trusted alone), was taken from there: never an offer of its own, it
    goes to a person, flagged."""
    if it.references_previous or r.item_index is None:
        return r
    words = {w for w in re.findall(r"[a-z0-9]+", (it.raw_span or "").lower()) if len(w) > 1}
    text = set(re.findall(r"[a-z0-9]+", (m.text or "").lower()))
    compact = _compact(m.text)
    named = [v for v in (it.model_raw, it.price_text) if _compact(v)]
    if (not words or len(words & text) / len(words) >= 0.5) and all(_written(v, compact, text) for v in named):
        return r
    return r.model_copy(update={"status": "needs_human", "reason": "an item not in this message (read from the chat's history)",
                                "flags": ", ".join(filter(None, [r.flags, "item_not_in_message"]))})


def _written(value: str, compact: str, words: set[str]) -> bool:
    """A model or price written in the message: as one piece ("840 G5" or "840g5"), or word by word, for options that
    share words ("Latitude 7470 | 7480" holds "Latitude 7480", "T or X 14" holds "T 14"; DEC-230)."""
    parts = re.findall(r"[a-z0-9]+", value.lower())
    return _compact(value) in compact or bool(parts) and set(parts) <= words


def _compact(text: str | None) -> str:
    """Letters and digits only, lower case: "840 G5" and "840g5" alike."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


TIER_ORDER = {"celeron": 0, "pentium": 1, "i3": 2, "ryzen_3": 2, "m5": 2, "i5": 3, "ryzen_5": 3, "ryzen_5_pro": 3,
              "m7": 3, "i7": 4, "ryzen_7": 4, "ryzen_7_pro": 4, "i9": 5}
ERP_GROUP_DEVICE = {"Laptops": "laptop", "Chromebooks": "laptop", "MacBooks": "laptop", "Desktops": "desktop",
                    "Full Set Desktops": "desktop", "Chromeboxes": "desktop", "AIO": "aio"}
BRAND_NAMES = {"Dell", "HP", "Lenovo", "Acer", "Asus", "Apple"}


def _one_line_each(read: list[tuple], mode: str) -> tuple[list[tuple], dict[int, str]]:
    """DEC-220 (F2; a "Working Laptops" sheet, 29 Nov: rows of "i3/i5, 10th/11th" read as every combination, each with
    the row's whole quantity, 1,419 units for 1,091): the items read from one line of a list (same sheet, page and row,
    same words, same quantity) are one line, its quantity once: the lower option (lots.row_alternatives: lower), or
    with the fields they differ in left blank, so a person prices it (none). The rest as read; each kept one's flag,
    by its new index."""
    groups: dict[tuple, list[int]] = {}
    for n, (chunk, it, _, page, row, _) in enumerate(read):
        if row is not None:
            key = (getattr(chunk, "sheet", None), page, row, " ".join((it.raw_span or "").lower().split()), it.qty)
            groups.setdefault(key, []).append(n)
    drop, flags = set(), {}
    fields = ("cpu_tier", "cpu_gen", "ram_gb", "storage_gb", "model_raw")
    for idx in groups.values():
        if len(idx) < 2:
            continue
        items = [read[i][1] for i in idx]
        keep = min(idx, key=lambda i: (TIER_ORDER.get(read[i][1].cpu_tier or "", 9), read[i][1].cpu_gen or 99,
                                       read[i][1].ram_gb or 0, read[i][1].storage_gb or 0))
        if mode == "none":
            differ = {f: None for f in fields if f != "model_raw" and len({getattr(it, f) for it in items}) > 1}
            chunk, it, *rest = read[keep]
            read[keep] = (chunk, it.model_copy(update=differ), *rest)
        flags[keep] = "row_alternatives_lower" if mode != "none" else "row_alternatives_unpriced"
        drop |= set(idx) - {keep}
    kept = [n for n in range(len(read)) if n not in drop]
    return [read[n] for n in kept], {new: flags[old] for new, old in enumerate(kept) if old in flags}


def _with_cpu(it, tier: str | None, gen: int | None):
    """The item with the processor tier and generation it lacked filled in (and the vendor they imply); None when
    there was nothing to fill."""
    update = {}
    if it.cpu_tier is None and tier:
        update["cpu_tier"] = tier
    if it.cpu_gen is None and gen:
        update["cpu_gen"] = gen
    if not update:
        return None
    tier = update.get("cpu_tier") or it.cpu_tier
    if it.cpu_vendor is None and tier:
        update["cpu_vendor"] = "amd" if str(tier).startswith("ryzen") else "intel"
    return it.model_copy(update=update)


def _details_from(doc, joined: dict | None) -> dict | None:
    """DEC-114: the rows the quotation's Details reads: a list sheet joined with its inspection, the other sheets as
    they are, the inspection sheets used left out (their units are the list's)."""
    if not (doc and joined and joined.get("sheets")):
        return None
    return {**{n: rows for n, rows in doc.sheets.items() if n not in joined["used"]}, **joined["sheets"]}


def _file_label(m: Message) -> str | None:
    """A file's own name, for a lot's name: as the sender's app gave it (live), or as the export attached it."""
    return m.file_name or (Path(m.media_ref).name if m.source == "export" and m.media_ref else None)


def context(messages: list[Message], m: Message, window: int) -> list[Message]:
    """The earlier messages the LLM sees with m (the eval must pass the same, or the cache misses)."""
    usable = [x for x in messages if x.msg_type != "system" and not x.deleted and x.line_no < m.line_no]
    return usable[-window:]


def _print(records: list[Record], show: int) -> None:
    """At most `show` rows: real chats are confidential (Hard rule 5). The CSV has everything."""
    def money(x: float | None) -> str:
        return f"{x:,.0f}" if x is not None else "-"

    head = f"{'line':>4}  {'intent':<15} {'item':<40} {'qty':>4} {'price':>8} {'target':>8} {'basis':<8} {'ratio':>5}  {'outcome':<18} notes"
    print(head + "\n" + "-" * len(head))
    if len(records) > show:
        print(f"(first {show} of {len(records)} records; --show N for more)")
    for r in records[:show]:
        target = money(r.target_inr)
        notes = f"missing: {r.missing}" if r.missing else r.reason
        print(f"{r.line_no or 0:>4}  {(r.intent or '-'):<15} {r.item[:40]:<40} {r.qty or '-':>4} "
              f"{money(r.their_price_inr):>8} {target:>8} {(r.target_basis or '-'):<8} "
              f"{(f'{r.ratio:.2f}' if r.ratio is not None else '-'):>5}  {r.outcome:<18} {notes[:70]}")


def _print_calls(calls: list[dict], llm_cfg) -> None:
    """Per-call token use. 'cached' = read from OpenAI's prompt cache, 'written' = written to it."""
    keys = ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens")
    print(f"\nLLM calls ({llm_cfg.model}, effort {llm_cfg.reasoning_effort}, prompt cache {llm_cfg.prompt_cache})")
    print(f"{'line':>4}  {'source':<11} {'input':>6} {'cached':>6} {'written':>7} {'output':>6} {'reason':>6} {'cost $':>8}")
    for c in calls:
        nums = " ".join(f"{c.get(k, 0):>{w}}" for k, w in zip(keys, (6, 6, 7, 6, 6))) if c["source"] == "api" else ""
        cost = f"{c['cost_usd']:>8.5f}" if c.get("cost_usd") is not None else ""
        print(f"{c['line'] or 0:>4}  {c['source']:<11} {nums} {cost}")
    api = [c for c in calls if c["source"] == "api"]
    total = {k: sum(c[k] for c in api) for k in keys}
    cost = sum(c["cost_usd"] or 0 for c in api)
    share = total["cached_input_tokens"] / total["input_tokens"] if total["input_tokens"] else 0
    print(f"total {len(calls)} calls ({len(api)} to the API): {total['input_tokens']} in, "
          f"{total['cached_input_tokens']} cached ({share:.0%} of input), {total['cache_write_tokens']} written, "
          f"{total['output_tokens']} out ({total['reasoning_tokens']} reasoning) ≈ ${cost:.4f}")


def _output_sheet(settings: Settings, chats: list[Path]) -> GoogleSheet:
    """The output sheet, opened before any LLM call so a setup problem stops the run early."""
    out = settings.outputs
    if not out.get("google_sheet_id"):
        raise SystemExit("--to-sheet: outputs.google_sheet_id is not set")
    real = [c for c in chats if c.resolve() != SYNTHETIC and SYNTHETIC not in c.resolve().parents]
    if real and out["google_sheet_id"] != out.get("real_data_sheet_id"):
        raise SystemExit("--to-sheet takes invented chats only (eval/synthetic/) unless google_sheet_id is "
                         "outputs.real_data_sheet_id, NJT's own sheet: real chats are NJT data (Hard rule 5)")
    key = get_secrets().google_sa_json
    if not key:
        raise SystemExit("--to-sheet: GOOGLE_SA_JSON is not set in .env")
    return GoogleSheet(out["google_sheet_id"], Path(key) if Path(key).is_absolute() else ROOT / key, out.get("header_row", 1),
                       newest_first=NEWEST_FIRST)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Parse exported chats, extract offers, price them.")
    ap.add_argument("--chat", action="append", required=True, type=Path, help="export file or folder; repeatable")
    ap.add_argument("--staff", action="append", default=[], help="NJT staff sender name as in the export; repeatable")
    ap.add_argument("--out", type=Path, help="records CSV (default: outputs.records_csv)")
    ap.add_argument("--sheet", type=Path, help="pricing template .xlsx (default: the one in use, njt/sources.py); numbers still come from the master in use")
    ap.add_argument("--demand", type=Path, help="To Purchase .xlsx or .json snapshot, or invented rows as .csv (default: the snapshot in use, njt/sources.py)")
    ap.add_argument("--parse-only", action="store_true", help="parse and count; no LLM calls")
    ap.add_argument("--show", type=int, default=10, help="records to print (default 10; the CSV has all)")
    ap.add_argument("--to-sheet", action="store_true", help="also write the tabs to outputs.google_sheet_id")
    ap.add_argument("--read-files", action="store_true",
                    help="read PDF/Excel lists found next to the exports (sends them to OpenAI; only with NJT's OK)")
    args = ap.parse_args()

    settings = get_settings()
    out_csv = args.out or ROOT / settings.outputs["records_csv"]
    out_sheet = _output_sheet(settings, args.chat) if args.to_sheet and not args.parse_only else None
    staff = settings.staff_senders() | set(args.staff)
    files = chat_files(args.chat)
    parsed = [(f, parse_file(f, staff or None)) for f in files]
    for i, (f, p) in enumerate(parsed, start=1):  # file names carry trader names: print an index
        roles = Counter(m.sender_role for m in p.messages)
        print(f"chat{i}: {len(p.messages)} messages {dict(roles)}, unparsed lines: {len(p.unparsed)}")
        for _, line_no in p.unparsed:
            print(f"  UNPARSED chat{i} line {line_no}")
    if args.parse_only:
        return

    for note in sources.refresh(settings, force=True):  # NJT's files: anything new is fetched and vetted first
        print(note)
    print(sources.describe(settings))
    template, master = sources.pricing_paths(settings)
    sheet = PriceTemplate.load(settings.pricing, template=args.sheet or template, master=master)
    if sheet.differences:  # labels only: the template values that disagree with or fill in for the master
        print(f"pricing: {len(sheet.differences)} template values differ from the master or fill a gap:")
        for d in sheet.differences:
            print(f"  {d}")
    demand_path = args.demand or sources.demand_path(settings)
    demand = Demand.load(demand_path, settings.demand) if demand_path.exists() else None
    print(demand.summary() if demand else f"demand: {demand_path} not found, so no item is ruled out (rule 6 off)")
    key = get_secrets().openai_api_key
    pipe = Pipeline(settings, sheet, LLM(settings.llm, key.get_secret_value() if key else None), demand,
                    export_files=args.read_files)
    window = settings.extraction.previous_messages_context
    records: list[Record] = []
    inbound: set[str] = set()
    for _, p in parsed:
        for m in p.messages:
            if m.sender_role not in INBOUND_ROLES:
                continue
            inbound.add(m.message_id)
            try:
                records += pipe.process(m, context(p.messages, m, window))
            except Exception as e:  # last-resort guard: the message still gets a record
                records.append(pipe.decided(pipe._failed(m, "", "processing", e)))
            print(f"  processed line {m.line_no}", end="\r", flush=True)

    uncovered = inbound - {r.message_id for r in records}
    if uncovered:
        raise SystemExit(f"COVERAGE FAILURE: {len(uncovered)} trader messages have no record")

    write_csv(out_csv, [r.model_dump() for r in records], list(Record.model_fields))
    if out_sheet:
        rows, run = route([r.model_dump() for r in records]), {r.record_id for r in records}
        for t in TABS:
            res = out_sheet.upsert(t.name, rows[t.name], t.columns, t.buyer_columns)
            # An offer that now routes elsewhere keeps its old row (buyers may have written on it): say so.
            moved = (res.existing & run) - {row["offer_id"] for row in rows[t.name]}
            print(f"sheet tab {t.name}: {res.added} added, {res.updated} updated"
                  + (f"; {len(moved)} rows now belong in another tab, left for a buyer to check" if moved else ""))

    print()
    _print(records, args.show)
    _print_calls(pipe.calls, settings.llm)
    print(f"\nCoverage: {len(inbound)}/{len(inbound)} trader messages have a record ({len(records)} records)")
    print(f"Outcomes: {dict(Counter(r.outcome for r in records))}")
    print(f"Tabs besides the Offers Log: {dict(Counter(r.tab for r in records))}")
    print(f"CSV: {out_csv}")


if __name__ == "__main__":
    main()
