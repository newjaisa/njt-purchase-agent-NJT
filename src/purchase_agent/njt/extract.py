"""Classify one trader message and extract its offer items (LLM). Spec §6.2–6.3. And read a stock list sent as a
file, one part at a time (spec §13): its rows become items with the same fields, plus page and row.

The LLM only reads. Prices are copied as written (price_text) and turned into numbers by code
(njt/normalise.py); targets and outcomes never come from here. Senders are labelled TRADER / NJT
rather than by name or number, but message text goes to the model as written (it may contain names).
"""

from __future__ import annotations

import re
from dataclasses import fields
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from purchase_agent.core.documents import Chunk
from purchase_agent.core.llm import LLM, LLMResult, Usage
from purchase_agent.core.message import Message
from purchase_agent.njt.vocabulary import CpuTier

MEMORY_READER_VERSION = "extract_v17"  # memory (design 24 Nov 2026): v16 + the trader's memory, open offers, ages
MEMORY_READER = (Path(__file__).parent / "prompts" / f"{MEMORY_READER_VERSION}.md").read_text(encoding="utf-8")
PROMPT_VERSION = "extract_v16"  # v6: whole computers only, MRP, MOQ, "ok", LPDDR, no RAM/SSD, two drives; v7: options and codes, clean models, barebone, M.2, buy requests; v8: a buy request asks other (DEC-051); v9: offers sent in pieces (DEC-052); v10: a reply about working read against NJT's question (DEC-065); v11: turning down NJT's price is a push on price, not a decline (DEC-071); v12: a reference copies the item in full, the one NJT's latest message is about; the Grade A answers' meaning (DEC-073); v13: v12 without its copy-in-full rule (DEC-073); v14: meanings, not words: graphics in GB, "taxpaid", never infer only what wasn't said (DEC-076); v15: v14 with "A+"/"A++" not a stated grade again (DEC-027); v16: values under a name that fits two items stay null (DEC-081)
INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{PROMPT_VERSION}.md").read_text(encoding="utf-8")
DOCUMENT_PROMPT_VERSION = "document_v7"  # v7: pictures of lists, never an item read off a device (DEC-121); v2: desktop form factors (DEC-047); v3: what the file is (DEC-048); v4, v5: as extract_v6, v7 (DEC-051)
DOCUMENT_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{DOCUMENT_PROMPT_VERSION}.md").read_text(encoding="utf-8")

Intent = Literal["new_offer", "price_revision", "acceptance", "decline", "details_answer", "question", "other"]
# What a message asks NJT, whatever its intent (DEC-046): the agent answers some itself, a person the rest
AskKind = Literal["requirements", "quantity_needed", "our_price", "best_price", "payment_pickup_po",
                  "photos_inspection", "other"]
ITEM_INTENTS = {"new_offer", "price_revision", "details_answer"}


class ExtractedItem(BaseModel):
    # No defaults: structured outputs require every field; null means "not written".
    item_index: int
    raw_span: str
    references_previous: bool
    device_type: Literal["laptop", "desktop", "aio", "unknown"]
    brand: str | None
    model_raw: str | None
    cpu_vendor: Literal["intel", "amd", "apple", "other"] | None
    cpu_tier: CpuTier | None
    cpu_gen: int | None
    ram_gb: float | None
    ram_type: Literal["ddr3", "ddr4", "ddr5"] | None
    storage_gb: float | None
    storage_type: Literal["ssd", "nvme", "hdd"] | None
    storage2_gb: float | None  # a second drive, only when two are written ("1TB HDD + 256GB SSD"; DEC-051)
    storage2_type: Literal["ssd", "nvme", "hdd"] | None
    screen_in: float | None
    touch: bool | None
    gpu: str | None
    gpu_gb: int | None  # DEC-076: the model's reading, 0 = none however worded; code no longer parses the words
    working: Literal["working", "not_working", "unknown"]
    condition_raw: str | None
    condition_norm: Literal["grade_a", "grade_b", "as_is", "unknown"]  # no "import" (DEC-036)
    battery_raw: str | None
    display_raw: str | None
    paint_raw: str | None
    # DEC-073: what those answers mean, against NJT's Proposal Form (Paint: Done / Need to Paint; Display: Grade A /
    # K/B Imprint / White Patches; Battery: > 70% & 2 hrs backup / Not Good); null when nothing is written
    paint_check: Literal["fine", "needs_paint"] | None
    screen_check: Literal["clean", "keyboard_imprint", "white_patches", "other_marks"] | None
    battery_check: Literal["good", "not_good"] | None
    qty: int | None
    price_text: str | None
    price_kind: Literal["per_unit", "lot", "unknown"]
    # plus_gst: GST extra, the rate not told; _9 / _18 only when the message says so (njt/gst.py checks: PUR-CR-024)
    gst_terms: Literal["plus_gst", "plus_gst_9", "plus_gst_18", "incl_gst", "cash", "unknown"]
    location: str | None
    llm_confidence: Literal["low", "medium", "high"]


class Ask(BaseModel):
    kind: AskKind
    summary: str  # what is asked, in a few English words: the Trader Questions tab shows it


class MessageExtraction(BaseModel):
    intent: Intent
    items: list[ExtractedItem]
    asks: list[Ask]  # every question for NJT in the message; empty when none


class DocumentItem(ExtractedItem):
    page: int | None  # within the part of the PDF the model was given; the caller adds the part's first page
    row: int | None  # the sheet's row number, or a PDF row's serial number


# What a file is (DEC-048): paperwork with no offers goes to the Offers Log, not to a buyer
DocumentKind = Literal["stock_list", "invoice", "delivery_document", "account_statement", "certificate",
                       "purchase_order", "other"]
PAPERWORK = {"invoice", "delivery_document", "account_statement", "certificate", "purchase_order"}


class DocumentExtraction(BaseModel):
    document_kind: DocumentKind
    items: list[DocumentItem]
    list_price_text: str | None  # one price for the whole list: no row's price, shown to the buyer
    no_items_reason: str | None  # what the file seems to be when no row offers a device


_ROLE = {"trader": "TRADER", "staff": "NJT", "agent": "NJT"}


def _line(m: Message) -> str:
    body = m.text
    if m.attachment_kind:
        body = f"[{m.attachment_kind} attached] {m.text}".strip()
    return f"[{m.sent_at:%d/%m %H:%M}] {_ROLE.get(m.sender_role, 'UNKNOWN')}: {body}"


def render(message: Message, context: list[Message], asked: str | None = None, background: str | None = None) -> str:
    """The model's input: the chat so far, the question an offer still waits on (DEC-076), the message. With memory
    on (`background`: the trader's memory and the chat's open offers), those first, and each earlier line's age."""
    if background is None:
        ctx = "\n".join(_line(m) for m in context) or "(none)"
    else:
        ctx = "\n".join(f"{_line(m)} ({_age(m, message)})" for m in context) or "(none)"
    question = f"OPEN QUESTION:\n{asked}\n\n" if asked else ""
    return f"{background + chr(10) + chr(10) if background else ''}CONTEXT:\n{ctx}\n\n{question}MESSAGE:\n{_line(message)}"


def _age(m: Message, now: Message) -> str:
    """How long before the message being read an earlier one was sent, in words."""
    try:
        seconds = (now.sent_at - m.sent_at).total_seconds()
    except TypeError:  # one with a time zone, one without
        return "earlier"
    if seconds < 3600:
        return f"{max(1, round(seconds / 60))} min earlier"
    if seconds < 172800:  # within the two days the reader sees: hours
        return f"{round(seconds / 3600)} h earlier"
    return f"{round(seconds / 86400)} d earlier"


# A line naming a processor: about one item each in a stock list. A message with more of them than
# extraction.item_lines_per_call is read in parts, so no one answer outgrows the output cap (DEC-053).
_ITEM_LINE = re.compile(r"\b(i[3579]|ryzen|core\s*m|celeron|pentium|xeon|ultra\s*[579]|m[1-4])\b", re.I)
_PART_NOTE = ("\n\nPART {k} OF {n}: this message is too long to read at once, so it is read in {n} parts. Return only "
              "the items written between the PART {k} markers; an item whose lines cross a marker belongs to the part "
              "that holds its processor. Read terms that cover the whole list (GST, condition, quantity, location) "
              "from anywhere in the message. Give the message's intent and asks as usual.")


def _parts(text: str, per_call: int) -> list[tuple[int, int]]:
    """Line ranges [start, end) holding equal shares of the item lines, at most per_call each. A cut goes just
    before an item line; lines above the first item go with the first part, lines below the last with the last."""
    lines = text.splitlines()
    anchors = [i for i, line in enumerate(lines) if _ITEM_LINE.search(line)]
    n = -(-len(anchors) // per_call)
    if n <= 1:
        return [(0, len(lines))]
    size = -(-len(anchors) // n)
    bounds = [0, *anchors[size::size], len(lines)]
    return list(zip(bounds, bounds[1:]))


def _merged(results: list[LLMResult[MessageExtraction]]) -> LLMResult[MessageExtraction]:
    """One result from the parts: their items in order; intent and asks from the first part (every part sees
    the whole message); usage, cost and time added up."""
    first = results[0]
    items = [i for r in results for i in r.parsed.items]
    items = [i.model_copy(update={"item_index": n}) for n, i in enumerate(items, start=1)]
    usage = Usage(**{f.name: sum(getattr(r.usage, f.name) for r in results) for f in fields(Usage) if f.name != "cost_usd"})
    costs = [r.usage.cost_usd for r in results]
    usage.cost_usd = None if None in costs else sum(costs)
    calls = [r.call_seconds for r in results]
    return LLMResult(MessageExtraction(intent=first.parsed.intent, items=items, asks=first.parsed.asks), first.model,
                     first.prompt_version, usage, all(r.from_cache for r in results), sum(r.seconds for r in results),
                     None if None in calls else sum(calls))


def extract(llm: LLM, message: Message, context: list[Message], item_lines_per_call: int,
            asked: str | None = None, background: str | None = None) -> LLMResult[MessageExtraction]:
    """background: with memory on, the trader's memory and the chat's open offers (read with extract_v17)."""
    instructions, version = (MEMORY_READER, MEMORY_READER_VERSION) if background is not None else (INSTRUCTIONS, PROMPT_VERSION)
    parts = _parts(message.text or "", item_lines_per_call)
    if len(parts) == 1:
        return llm.parse(instructions=instructions, input=render(message, context, asked, background),
                         schema=MessageExtraction, prompt_version=version)
    lines, n, results = message.text.splitlines(), len(parts), []
    for k, (start, end) in enumerate(parts, start=1):
        marked = [*lines[:start], f"<<< PART {k} OF {n} STARTS >>>", *lines[start:end],
                  f"<<< PART {k} OF {n} ENDS >>>", *lines[end:]]
        part = message.model_copy(update={"text": "\n".join(marked)})
        results.append(llm.parse(instructions=instructions, input=render(part, context, asked, background)
                                 + _PART_NOTE.format(k=k, n=n), schema=MessageExtraction, prompt_version=version))
    return _merged(results)


def extract_document(llm: LLM, message: Message, chunk: Chunk, context: list[Message], model: str | None = None,
                     max_output_tokens: int | None = None) -> LLMResult[DocumentExtraction]:
    """One part of a stock list: a PDF's pages as a file, or a sheet's rows as text. The caption and the chat
    context go with it, for terms that cover the whole list."""
    ctx = "\n".join(_line(m) for m in context) or "(none)"
    text = f"CONTEXT:\n{ctx}\n\nCAPTION: {message.text or '(none)'}\n\n{chunk.text}"
    return llm.parse(instructions=DOCUMENT_INSTRUCTIONS, input=text, schema=DocumentExtraction,
                     prompt_version=DOCUMENT_PROMPT_VERSION, files=[chunk.file] if chunk.file else None,
                     model=model, max_output_tokens=max_output_tokens)


LAYOUT_PROMPT_VERSION = "lot_columns_v1"  # DEC-091: what each sheet of a stock list is, and what each column holds
LAYOUT_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{LAYOUT_PROMPT_VERSION}.md").read_text(encoding="utf-8")
ColumnRole = Literal["device_type", "brand", "model", "processor", "generation", "ram", "storage", "screen", "touch",
                     "graphics", "grade", "working", "quantity", "price", "unit_id", "detail", "other"]


class ColumnOf(BaseModel):
    column: int  # as numbered in the preview: 1 = the first column
    role: ColumnRole


class SheetLayout(BaseModel):
    sheet: str
    kind: Literal["stock_list", "inspection_report", "rate_list", "summary", "paperwork", "other"]
    header_row: int | None
    columns: list[ColumnOf]


class FileLayout(BaseModel):
    sheets: list[SheetLayout]


def read_layout(llm: LLM, message: Message, preview: str) -> LLMResult[FileLayout]:
    """DEC-091: one small call per spreadsheet, on its first rows: which sheets list devices and what each column
    holds. Code reads every row with it; this call never reads an item."""
    return llm.parse(instructions=LAYOUT_INSTRUCTIONS, input=f"CAPTION: {message.text or '(none)'}\n\n{preview}",
                     schema=FileLayout, prompt_version=LAYOUT_PROMPT_VERSION)


MODELS_PROMPT_VERSION = "lot_models_v1"  # DEC-092: a lot row's processor from its model, when the row doesn't say
MODELS_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{MODELS_PROMPT_VERSION}.md").read_text(encoding="utf-8")


class ModelGuess(BaseModel):
    index: int  # the model's number in the list given
    cpu_tier: CpuTier | None
    cpu_gen: int | None
    confidence: Literal["low", "medium", "high"]


class ModelGuesses(BaseModel):
    models: list[ModelGuess]


def guess_models(llm: LLM, models: list[str]) -> LLMResult[ModelGuesses]:
    """DEC-092 (lots only, never a text offer): the processor each model most commonly shipped with, the lowest when
    it came with several, as NJT's own lot quotations work it out. One call per lot, on its models with no processor;
    every line priced this way says so, for the buyer to check."""
    listed = "\n".join(f"{n}. {name}" for n, name in enumerate(models, start=1))
    return llm.parse(instructions=MODELS_INSTRUCTIONS, input=f"MODELS:\n{listed}", schema=ModelGuesses,
                     prompt_version=MODELS_PROMPT_VERSION)


REPLY_PROMPT_VERSION = "reply_v2"  # v2: the trader's language (English or Hinglish), a person's tone (DEC-056)
REPLY_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{REPLY_PROMPT_VERSION}.md").read_text(encoding="utf-8")


class DraftReply(BaseModel):
    can_answer: bool  # false: the question needs a fact the prompt doesn't give; a person answers
    text: str | None


class Meaning(BaseModel):
    field: str
    value: str | None  # one of the field's allowed values, as listed; null when the reply doesn't say


class Interpretation(BaseModel):
    answers: list[Meaning]
    unclear: bool  # the reply answers none of the fields


INTERPRET_PROMPT_VERSION = "interpret_v3"  # v2 (DEC-079): a list of items answers nothing; never from what an item is; v3 (DEC-081): for one named item
INTERPRET_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{INTERPRET_PROMPT_VERSION}.md").read_text(encoding="utf-8")


def interpret(llm: LLM, question: str, fields: dict[str, str], replies: list[str]) -> Interpretation:
    """DEC-076: what a reply means for the fields the agent asked about, in their allowed values. One small call,
    made only when the reply didn't settle the question; code checks every value before using it."""
    spec = "\n".join(f"- {name}: {allowed}" for name, allowed in fields.items())
    said = "\n".join(f"- {r}" for r in replies if r) or "(no text)"
    return llm.parse(instructions=INTERPRET_INSTRUCTIONS, input=f"QUESTION:\n{question}\n\nFIELDS:\n{spec}\n\nREPLY:\n{said}",
                     schema=Interpretation, prompt_version=INTERPRET_PROMPT_VERSION).parsed


PROFILE_PROMPT_VERSION = "trader_profile_v1"  # DEC-098: what a trader says about their own business
PROFILE_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{PROFILE_PROMPT_VERSION}.md").read_text(encoding="utf-8")


class ProfileChange(BaseModel):
    kind: Literal["not_dealing", "only_deals_in", "also_deals_in", "out_of_business"]
    groups: list[Literal["laptop", "desktop", "mac", "chromebook", "aio"]]  # empty for out_of_business
    summary: str


class TraderProfile(BaseModel):
    changes: list[ProfileChange]  # empty when the message says nothing lasting about the trader's business


def read_profile(llm: LLM, message: Message, context: list[Message], pushed: str | None) -> LLMResult[TraderProfile]:
    """DEC-098: whether a trader's message (one with no offer) says what they don't, only or also deal in, or that
    they have left the business. One small call; njt/profiles.py decides what changes on the Traders tab."""
    lines = [_line(m) for m in context[-4:]]
    if pushed:
        lines.append(f"(NJT's latest requirement list to this trader: {pushed})")
    text = "\n".join(lines) or "(none)"
    return llm.parse(instructions=PROFILE_INSTRUCTIONS, input=f"RECENT MESSAGES:\n{text}\n\nTRADER'S MESSAGE:\n{message.text}",
                     schema=TraderProfile, prompt_version=PROFILE_PROMPT_VERSION)


MEMORY_PROMPT_VERSION = "memory_v3"  # v2: open promises judged against what was sent  # memory (design 24 Nov 2026): what a trader said that will matter later
MEMORY_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{MEMORY_PROMPT_VERSION}.md").read_text(encoding="utf-8")


class MemoryChange(BaseModel):
    action: Literal["add", "replace", "expire", "done"]
    kind: Literal["profile", "terms", "deals", "stock", "promise"]
    promise: str | None  # done / expire / replace of an open promise: its id as OPEN PROMISES shows it (P-xxxxxx)
    subject: str
    value: str | None
    scope: Literal["all_stock", "some"] | None  # terms only
    due: str | None  # YYYY-MM-DD or YYYY-MM-DDTHH:MM (India time): a promise's time, an arrival's date
    source_message_id: str
    quote: str  # the trader's exact words it rests on


class MemoryUpdate(BaseModel):
    changes: list[MemoryChange]  # empty when the messages say nothing lasting


def read_memory(llm: LLM, text: str, model: str | None = None) -> LLMResult[MemoryUpdate]:
    """Memory: one small call over a chat's new messages and the trader's known facts (njt/memory.py renders the
    input and checks every change before it is kept)."""
    return llm.parse(instructions=MEMORY_INSTRUCTIONS, input=text, schema=MemoryUpdate,
                     prompt_version=MEMORY_PROMPT_VERSION, model=model, purpose="memory")


NOTE_PROMPT_VERSION = "buyer_note_v1"  # 26 Nov: a buyer hands a trader back (buyer_has_it unticked): are their offers done?
NOTE_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{NOTE_PROMPT_VERSION}.md").read_text(encoding="utf-8")


class NoteVerdict(BaseModel):
    offers_closed: Literal["yes", "no", "unclear"]  # yes: every offer the buyer had is finished, the agent may go on
    why: str  # a few words from the note that say so


def read_buyer_note(llm: LLM, text: str) -> LLMResult[NoteVerdict]:
    """The buyer's note (the Traders tab's memory_notes) read once they untick buyer_has_it: whether the offers they
    had are finished. It only decides whether the agent may talk to the trader again; nothing in it is ever sent or
    priced (code decides, njt/conversation.py)."""
    return llm.parse(instructions=NOTE_INSTRUCTIONS, input=text, schema=NoteVerdict, prompt_version=NOTE_PROMPT_VERSION,
                     purpose="buyer note")


NOTE_FACTS_PROMPT_VERSION = "note_facts_v1"  # DEC-217 (29 Nov): a buyer's note read into the facts the agent acts on
NOTE_FACTS_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{NOTE_FACTS_PROMPT_VERSION}.md").read_text(encoding="utf-8")


class NoteFact(BaseModel):
    kind: Literal["profile", "terms", "deals"]
    subject: str
    value: str
    scope: Literal["all_stock", "some"] | None  # terms only
    quote: str  # the note's exact words it rests on


class NoteFacts(BaseModel):
    facts: list[NoteFact]  # empty when the note says nothing lasting


def read_note_facts(llm: LLM, text: str, model: str | None = None) -> LLMResult[NoteFacts]:
    """DEC-217: the facts a buyer's note states about a trader, in memory's kinds (njt/memory.py checks each before
    it is kept). Amounts in the note are hidden from it."""
    return llm.parse(instructions=NOTE_FACTS_INSTRUCTIONS, input=text, schema=NoteFacts,
                     prompt_version=NOTE_FACTS_PROMPT_VERSION, model=model, purpose="buyer note facts")


FAQ_PROMPT_VERSION = "faq_v1"  # 26 Nov: which of NJT's FAQ rows answers a trader's question
FAQ_INSTRUCTIONS = (Path(__file__).parent / "prompts" / f"{FAQ_PROMPT_VERSION}.md").read_text(encoding="utf-8")


class FaqPick(BaseModel):
    faq: int | None  # the number of the FAQ question that answers it, as listed; null when none does


def pick_faq(llm: LLM, message: Message, context: list[Message], asked: str, questions: list[str]) -> LLMResult[FaqPick]:
    """Which FAQ row answers a trader's question (the FAQ tab, written by NJT). The model only picks; the agent sends
    NJT's own answer, word for word, through the guardrails (njt/conversation.py)."""
    listed = "\n".join(f"{n}. {' '.join(q.split())}" for n, q in enumerate(questions, start=1))
    return llm.parse(instructions=FAQ_INSTRUCTIONS,
                     input=f"{render(message, context, None, None)}\n\nTHE QUESTION, IN SHORT: {asked}\n\nFAQ QUESTIONS:\n{listed}",
                     schema=FaqPick, prompt_version=FAQ_PROMPT_VERSION, purpose="faq")


def draft_reply(llm: LLM, message: Message, context: list[Message], background: str | None = None) -> LLMResult[DraftReply]:
    """A short reply to a trader's plain question (DEC-046): a draft, checked by njt/guardrails.py (no digits, no
    banned phrases) and approved by a buyer while autonomy.llm_reply is approve. Never a price."""
    return llm.parse(instructions=REPLY_INSTRUCTIONS, input=render(message, context, None, background), schema=DraftReply,
                     prompt_version=REPLY_PROMPT_VERSION)
