"""Outcome and routing rules (spec §9): what processing found, the outcome, and which tabs show it.
Plus the inputs of rules 6 and 7: demand matching (spec §8), on invented To Purchase rows, and a trader's
price as written."""

import pytest

from purchase_agent.njt.decide import ESCALATIONS, OFFERS_LOG, WINNING, Rules, decide, route
from purchase_agent.njt.demand import Demand
from purchase_agent.njt.normalise import parse_price

RULES = Rules(tolerance_pct=5, large_lot_qty=100, large_lot_value_inr=500_000)


@pytest.mark.parametrize("status, facts, outcome, tab", [
    ("attachment_linked", {"attachment_kind": "photo"}, "attachment_linked", ESCALATIONS),  # rule 1
    ("attachment_linked", {"attachment_kind": "photo", "usable_text": True}, "attachment_linked", OFFERS_LOG),
    ("attachment_linked", {"attachment_kind": "pdf", "usable_text": True}, "attachment_linked", ESCALATIONS),  # not read
    ("document_read", {"attachment_kind": "pdf"}, "attachment_linked", OFFERS_LOG),  # §13: its rows carry outcomes
    ("pdf_no_items", {"attachment_kind": "pdf"}, "needs_human", ESCALATIONS),  # §13: a list the agent couldn't read
    ("document_not_offer", {"attachment_kind": "pdf"}, "not_an_offer", OFFERS_LOG),  # paperwork (DEC-048)
    ("spreadsheet_no_items", {"attachment_kind": "spreadsheet"}, "needs_human", ESCALATIONS),
    ("document_too_large", {"attachment_kind": "pdf"}, "needs_human", ESCALATIONS),  # above documents.max_pages
    ("document_unreadable", {"attachment_kind": "spreadsheet"}, "needs_human", ESCALATIONS),
    ("not_an_offer", {}, "not_an_offer", OFFERS_LOG),  # rule 2
    ("deleted", {}, "not_an_offer", OFFERS_LOG),
    ("needs_human", {}, "needs_human", ESCALATIONS),  # rule 3
    ("priced", {"flags": ["llm_low_confidence"], "ratio": 0.9}, "needs_human", ESCALATIONS),  # 3 before 10
    ("ask_njt", {"flags": ["price_out_of_range"]}, "needs_human", ESCALATIONS),  # 3 before 4
    ("grade_b", {}, "needs_human", ESCALATIONS),  # DEC-023
    ("ask_njt", {"missing": ["touch"]}, "ask_njt", ESCALATIONS),  # rule 4, before 7
    ("impossible_config", {"flags": ["impossible_config"]}, "needs_human", ESCALATIONS),  # rule 5
    ("ask_njt", {"demand_match": "none"}, "ask_njt", ESCALATIONS),  # 4 before 6
    ("incomplete", {"missing": ["cpu_gen"], "demand_match": "none"}, "not_in_demand", OFFERS_LOG),  # rule 6, before 7
    ("priced", {"ratio": 0.9, "demand_match": "none"}, "not_in_demand", OFFERS_LOG),  # 6 before 10
    ("incomplete", {"missing": ["touch"], "demand_match": "partial"}, "incomplete", OFFERS_LOG),  # asked, not ruled out
    ("incomplete", {"missing": ["working"]}, "incomplete", OFFERS_LOG),  # rule 7
    ("reference_priced", {}, "reference_target", OFFERS_LOG),  # a list row priced only by assuming: never compared
    ("priced", {"missing": ["gst_terms"], "ratio": 0.9}, "incomplete", OFFERS_LOG),  # 7 before 10
    ("priced", {"ratio": 0.9, "qty": 101, "unit_price_inr": 10_000}, "large_lot", ESCALATIONS),  # rule 9: units
    ("priced", {"ratio": 0.9, "qty": 40, "unit_price_inr": 15_000}, "large_lot", ESCALATIONS),  # rule 9: value
    ("priced", {"ratio": 0.9, "qty": 100, "unit_price_inr": 5_000}, "at_or_below_target", WINNING),  # at the limits
    ("priced", {"ratio": 1.0}, "at_or_below_target", WINNING),  # rule 10
    ("priced", {"ratio": 1.05}, "near_target", WINNING),  # rule 11: the band's edge is in
    ("priced", {"ratio": 1.0504}, "above_band", OFFERS_LOG),  # rule 12: just past the edge, unrounded
    ("priced", {"ratio": 11.0, "flags": ["target_at_floor"]}, "needs_human", ESCALATIONS),  # DEC-237: the sheet's floor
    ("priced", {"ratio": 0.9, "flags": ["target_at_floor"]}, "needs_human", ESCALATIONS),  # never Winning on it either
    ("incomplete", {"missing": ["cpu_gen"], "flags": ["barebone_stated"]}, "needs_human", ESCALATIONS),  # DEC-241: what it is, never asked
    ("priced", {}, "needs_human", ESCALATIONS),  # priced, but no price to compare
    ("a_new_status", {}, "needs_human", ESCALATIONS),  # never dropped
])
def test_outcome_and_tabs(status, facts, outcome, tab):
    assert decide(status, rules=RULES, **facts) == (outcome, tab)
    record = dict(record_id="r1", message_id="m1", chat="chat", sender="Trader", sender_phone=None, line_no=7,
                  sent_at="2026-10-14T10:00:00+05:30", item="Dell i5-8 8/256", condition="grade_a",
                  gst_terms="cash", qty=facts.get("qty"), their_price_inr=facts.get("unit_price_inr"),
                  status=status, outcome=outcome, tab=tab, target_inr=None, ratio=facts.get("ratio"),
                  missing=", ".join(facts.get("missing", [])), reason="", flags=", ".join(facts.get("flags", [])),
                  attachment_kind=facts.get("attachment_kind"), media_ref=None, sheet_labels="")
    shown_in = {name for name, rows in route([record]).items() if any(r["offer_id"] == "r1" for r in rows)}
    # every record is in the Offers Log, and in its own tab; a text with no offer (a greeting, thanks, a deleted
    # message) only in the database (DEC-065, 26 Oct): a file, paperwork included, still shows
    hidden = outcome == "not_an_offer" and not facts.get("attachment_kind")
    assert shown_in == (set() if hidden else {OFFERS_LOG, tab})


def test_a_price_far_above_target_gets_no_counter():
    """DEC-237 (9 Dec: countered at a tenth of the trader's price): over decide.max_ratio_to_counter times the target, a buyer checks
    the item and the target; at it, the ladder as before; null: off."""
    rules = Rules(tolerance_pct=5, large_lot_qty=100, large_lot_value_inr=500_000, max_ratio=2.0)
    assert decide("priced", rules=rules, ratio=2.01) == ("needs_human", ESCALATIONS)
    assert decide("priced", rules=rules, ratio=2.0) == ("above_band", OFFERS_LOG)
    assert decide("priced", rules=RULES, ratio=11.0) == ("above_band", OFFERS_LOG)


def test_a_barebone_in_the_traders_words_goes_to_a_buyer(monkeypatch):
    """DEC-241 (9 Dec: units offered "without processor" were asked processor, RAM and storage over three messages):
    an item its line calls a barebone or without processor (decide.barebone_words; any line of a message offering
    one item) goes to a buyer, never asked what it is; the other items of the message as before. DEC-244 (10 Dec: a
    barebone with no price went to a buyer unasked): its deal terms are asked first, and the answer keeps it a
    barebone, to a buyer. Invented messages."""
    from types import SimpleNamespace

    from purchase_agent import pipeline
    from purchase_agent.config import get_settings
    from purchase_agent.core.message import Message
    from purchase_agent.njt.extract import ExtractedItem, MessageExtraction
    from purchase_agent.njt.pricing import PriceResult

    base = dict({f: None for f in ExtractedItem.model_fields}, references_previous=False, working="working", device_type="desktop", cpu_vendor="intel", cpu_tier="i5", cpu_gen=None,
                ram_gb=None, storage_gb=None, condition_norm="as_is", qty=30, unit_price_inr=6000, gst_terms="cash",
                price_text="6k", price_kind="per_unit", llm_confidence="high")
    lines = {"HP 800 G3 mini w/o processor 30 pcs 6k": ("HP", "800 G3"), "Dell 7050 micro i5 30 pcs 6k": ("Dell", "7050")}
    items = [ExtractedItem(**{**base, "item_index": n, "raw_span": text, "brand": brand, "model_raw": model})
             for n, (text, (brand, model)) in enumerate(lines.items(), start=1)]
    pick = []
    monkeypatch.setattr(pipeline, "extract", lambda *a, **k: SimpleNamespace(
        parsed=MessageExtraction(intent="new_offer", items=pick, asks=[]), from_cache=True, model="stub",
        prompt_version="stub", usage=None))
    pipe = pipeline.Pipeline(get_settings(), SimpleNamespace(sheet_hash="stub", price=lambda q: PriceResult(status="incomplete")),
                             llm=None)

    def read(text, chosen):
        pick[:] = chosen
        m = Message(message_id=f"m{len(text)}", source="live", chat_id="919800000000", chat_name="t", sender="t",
                    sender_role="trader", direction="inbound", sent_at="2026-12-09T11:00:00+05:30", text=text, msg_type="text")
        return {r.item_index: r for r in pipe.process(m, []) if r.item_index}

    both = read("\n".join(lines), items)
    assert "barebone_stated" in both[1].flags and (both[1].outcome, both[1].tab) == ("needs_human", ESCALATIONS), both[1]
    assert "barebone_stated" not in both[2].flags and both[2].outcome != "needs_human", both[2]
    one = read("Dell 7050 micro i5 30 pcs 6k\nall barebones, no RAM no SSD", [items[1]])  # one item: the whole message
    assert "barebone_stated" in one[2].flags and one[2].outcome == "needs_human", one[2]
    unpriced = {**base, "item_index": 1, "brand": "HP", "model_raw": "840 G6", "device_type": "laptop", "qty": None,
                "unit_price_inr": None, "price_text": None, "price_kind": "unknown", "raw_span": "HP 840 G6 i5 8th no ram no ssd"}
    asked = read("HP 840 G6 i5 8th gen\nno RAM no SSD", [ExtractedItem(**unpriced)])[1]
    assert (asked.outcome, asked.tab) == ("incomplete", OFFERS_LOG) and "barebone_stated" in asked.flags, asked
    assert set(asked.missing.split(", ")) == {"price"}, asked.missing  # never its processor, RAM, storage or screen
    m = Message(message_id="a1", source="live", chat_id="919800000000", chat_name="t", sender="t", sender_role="trader",
                direction="inbound", sent_at="2026-12-09T11:05:00+05:30", text="14800", msg_type="text")
    answer = {"record_id": "a1-1", "intent": "details_answer", "extracted": {**{f: None for f in ExtractedItem.model_fields},
              "item_index": 1, "references_previous": True, "raw_span": "14800", "llm_confidence": "high", "price_text": "14800", "unit_price_inr": 14800, "price_kind": "per_unit"}}
    priced = pipe.carried(m, answer, asked.extracted, asked.flags)
    assert (priced.outcome, priced.tab) == ("needs_human", ESCALATIONS) and "barebone_stated" in priced.flags, priced
    rules = Rules(tolerance_pct=5, large_lot_qty=100, large_lot_value_inr=500_000, deal_terms=frozenset({"price"}))
    assert decide("incomplete", rules=rules, missing=["price"], flags=["barebone_stated"]) == ("incomplete", OFFERS_LOG)


@pytest.mark.parametrize("first, outcome", [(True, "large_lot"), (False, "incomplete")])
def test_a_large_lot_goes_to_a_buyer_before_any_question(first, outcome):
    """DEC-188 (23 Nov: a 500-unit offer was asked three rounds of questions before it counted as a large lot): with
    decide.large_lot_first facts (DEC-143), a lot over the size is a large lot before rule 7 asks anything, priced or
    not; collect keeps rule 7 first."""
    rules = Rules(tolerance_pct=5, large_lot_qty=100, large_lot_value_inr=500_000, large_first=first)
    assert decide("incomplete", rules=rules, missing=["touch", "price"], qty=500).outcome == outcome
    assert decide("incomplete", rules=rules, missing=["touch"], qty=20).outcome == "incomplete"  # a small one is asked


def test_the_sheet_reads_in_plain_words():
    """DEC-069 (26 Oct): buyers read the sheet; decision numbers, setting names and codes mean nothing to them.
    Every column they read is in words: outcomes, flags, missing details, reasons, next steps, lost reasons."""
    import re

    from purchase_agent.njt.plain import clean

    base = dict(message_id="m1", chat="chat", sender="Trader", sender_phone=None, line_no=None,
                sent_at="2026-10-26T10:00:00+05:30", item="Dell 5480 i5-7 8/256 14\"", condition="grade_a",
                gst_terms="plus_gst", qty=20, their_price_inr=14000.0, status="priced", target_inr=11400.0, ratio=1.2,
                missing="", flags="", attachment_kind=None, media_ref=None, sheet_labels="", reason="")
    records = [
        dict(base, record_id="n", outcome="needs_negotiation", tab=ESCALATIONS,
             reason="Still above the band after our 2 counters (DEC-063)"),
        dict(base, record_id="u", outcome="unclear_after_ask", tab=ESCALATIONS, missing="price_kind, gpu_gb",
             reason="asked for price_kind: the reply didn't answer it (decide.ask_timeout_hours)"),
        dict(base, record_id="k", status="ask_njt", outcome="ask_njt", tab=ESCALATIONS, reason="no row for this processor"),
        dict(base, record_id="w", outcome="near_target", tab=WINNING, flags="ram_type_from_gen_rule, storage_type_assumed"),
        dict(base, record_id="i", status="incomplete", outcome="incomplete", tab=OFFERS_LOG, missing="price_kind, condition+working"),
        dict(base, record_id="l", outcome="lost", tab="Lost", lost_reason="trader_declined"),
    ]
    shown = ("outcome", "status", "flags", "missing", "reason", "suggested_next_step", "reason_lost")
    for tab, rows in route(records).items():
        for row in rows:
            for column in shown:
                text = str(row.get(column) or "")
                assert not re.search(r"DEC-\d|\b[a-z]+_[a-z_]+\b|\(\w+\.\w+", text), (tab, column, text)
    assert clean("a buyer counters (DEC-026, DEC-061); asked (autonomy.ask_missing off)") == "a buyer counters; asked"


def test_answers_and_unsettled_prices_have_no_rows_of_their_own():
    """DEC-077 (28 Oct): "dell 5420", answering which offer a price was for, became a row of its own beside the
    offer it added details to; a price waiting on that question was a blank row. An answer that only adds details
    updates its offer's row; a price waiting on "which offer?" shows once it is settled as a new offer or goes to a
    person, never when it moved to an earlier offer."""
    base = dict(message_id="m1", chat="chat", sender="Trader", sender_phone=None, line_no=None,
                sent_at="2026-10-28T10:00:00+05:30", item="Dell 5420 i5-11 16/512", condition="grade_a", gst_terms="incl_gst",
                qty=10, their_price_inr=27000.0, status="priced", target_inr=26000.0, ratio=1.04, missing="", flags="",
                attachment_kind=None, media_ref=None, sheet_labels="", reason="", tab=OFFERS_LOG)
    records = [dict(base, record_id="added", outcome="details_added"),
               dict(base, record_id="asking", outcome="incomplete", sheet_hidden=True),
               dict(base, record_id="shown", outcome="incomplete", sheet_hidden=False)]
    shown = {r["offer_id"] for rows in route(records).values() for r in rows}
    assert shown == {"shown"}, shown


def test_a_stock_lists_rows_read_before_lots_never_get_rows_of_their_own():
    """DEC-128 (17 Nov): a list read before lots (DEC-091) had one record per row. They were removed from the sheet,
    but a file of theirs copied to Drive at last updated their records, and every row came back (273 rows, 205 "Not in
    NJT's To Purchase" and 68 "Needs a person", with Escalations rows). The list's own row covers them: a row of a
    stock list with no lot never gets a sheet row, whatever its outcome. An offer in the list's caption still does."""
    base = dict(message_id="m1", chat="chat", sender="Trader", sender_phone=None, line_no=None,
                sent_at="2026-11-11T21:08:00+05:30", item="Dell Latitude 3420 i3-11 8/256", condition="as_is",
                gst_terms="cash", qty=2, their_price_inr=None, status="priced", target_inr=None, ratio=None, missing="",
                flags="", attachment_kind="spreadsheet", media_ref="https://drive.google.com/file/d/x/view",
                sheet_labels="", reason="", tab=OFFERS_LOG)
    records = [dict(base, record_id="m1-1", item_index=1, outcome="not_in_demand"),
               dict(base, record_id="m1-2", item_index=2, outcome="needs_human", tab=ESCALATIONS),
               dict(base, record_id="m1-pic", item_index=1, outcome="not_in_demand", attachment_kind="photo"),
               dict(base, record_id="m1-text", item_index=4, outcome="not_in_demand", attachment_kind=None,
                    flags="text_stock_list"),
               dict(base, record_id="m1-caption", item_index=1, outcome="above_band", flags="caption_with_list"),
               dict(base, record_id="m1", item_index=None, outcome="document_read", item="")]
    shown = {name: {r["offer_id"] for r in rows} for name, rows in route(records).items() if rows}
    assert shown == {OFFERS_LOG: {"m1-caption", "m1"}}, shown


def test_the_config_column_says_what_priced_it_and_the_grade_a_answers():
    """DEC-072 (26 Oct): "battery not extracted": it was, but no column showed the Grade A answers. No new
    columns: the config column gives the template's inputs, the screen in inches and the graphics card in words, then
    the Grade A answers. DEC-073 (27 Oct): what the answers mean, as read against NJT's Proposal Form, not the
    trader's words; their words, quoted, only when no meaning was read."""
    from purchase_agent.pipeline import _config

    assert _config({"type": "Laptop", "processor": "I5-8TH", "display": 14.0, "working": "Working", "gpu_gb": 0.0}) == \
        'Laptop | I5-8TH | 14" | Working | no graphics card'
    assert _config({"type": "Laptop", "gpu_gb": 2.0}) == "Laptop | graphics 2 GB"
    r = dict(message_id="m1", record_id="r1", chat="chat", sender="Trader", sender_phone=None, line_no=None,
             sent_at="2026-10-26T10:00:00+05:30", item='Lenovo T480 i5-8 8/256 14"', condition="grade_a",
             gst_terms="incl_gst", qty=20, their_price_inr=15000.0, status="priced", target_inr=13245.0, ratio=1.04,
             missing="", flags="", attachment_kind=None, media_ref=None, reason="", outcome="near_target", tab=WINNING,
             sheet_labels='Laptop | I5-8TH | 8GB DDR4 | 256SSD | 14" | Working | no graphics card',
             paint="nhi kuch nhi hai", display="nhi screen bhi shi hai", battery="battery bhi shi ahi",
             paint_check="fine", screen_check="clean", battery_check="good")
    rows = route([r])
    for tab in (OFFERS_LOG, WINNING):
        assert rows[tab][0]["config"] == ('Laptop | I5-8TH | 8GB DDR4 | 256SSD | 14" | Working | no graphics card | '
                                          "body: no paint needed | screen: clean | battery: good (2 hrs+ backup)")
    unread = route([{**r, "battery_check": None, "screen_check": "white_patches", "paint_check": "needs_paint"}])
    assert unread[OFFERS_LOG][0]["config"].endswith('body: needs paint | screen: white patches | battery: "battery bhi shi ahi"')


CFG = {"source": "to_purchase", "overlapping_rows": "alternative_pools", "to_purchase_tab": "To Purchase",
       "model_must_match_sources": ["B2B", "B2B/B2C"], "desktops_enabled": False}
DEMAND = Demand.from_rows([  # invented rows in the sheet's own spellings; the numbers are sheet rows
    (3, {"Item_group": "Laptops", "Brand": "Dell, HP, Lenovo", "Source": "B2C",
         "Processor": "I5 - 8TH, I5-10TH, Core i7 - 8th Gen, AMDRYZEN5-5000SERIES, AMDRYZEN7PRO"}),
    (4, {"Item_group": "Laptops", "Brand": "Dell", "Processor": "CORE I5 - 8TH GEN", "Source": "B2C"}),
    (5, {"Item_group": "Laptops", "Brand": "Lenovo", "Model": "T470, L13", "Processor": "I5 - 7TH", "Source": "B2C"}),
    (6, {"Item_group": "Laptops", "Brand": "HP", "Model": "ELITEBOOK 830 G6, PB 440 G6", "Processor": "I7-10TH",
         "Source": "B2B"}),
    (7, {"Item_group": "Laptops", "Brand": "Dell", "Model": 5410.0, "Processor": "I5-10TH", "Source": "B2B/B2C"}),
    (8, {"Item_group": "Desktops", "Brand": "Dell", "Processor": "I3 - 10TH", "Source": "B2C"}),
    (9, {"Item_group": "MONITOR", "Brand": "Zentek", "Processor": "22 INCH", "Source": "B2C"}),
    (10, {"Item_group": "Laptops", "Brand": "Acer", "Processor": "AMDRYZEN7", "Source": "B2C"}),
    (11, {"Item_group": "Laptops", "Brand": "Asus", "Processor": "MIXED PROCESSOR", "Source": "B2C"}),  # unmapped
    (12, {"Item_group": "Laptops", "Brand": "Any", "Processor": "I5-11TH", "Source": "B2C"}),  # any brand (DEC-074)
], CFG)



@pytest.mark.parametrize("text, kind, qty, unit, lot, note", [
    ("17500", "unknown", 10, 17500, None, "per_piece_from_price_size"),  # below 20,000: per piece (NJT, DEC-094)
    ("8.5 lakh", "unknown", 50, 17000, 850000, "lot_price_from_price_size"),  # above 50,000: the lot's
    ("35000", "unknown", 10, 35000, None, "per_piece_assumed_in_band"),  # between: per piece (DEC-137)
    ("35000", "unknown", None, 35000, None, "per_piece_assumed_in_band"),  # no quantity: per piece
    ("60000", "per_unit", 2, 60000, None, ""),  # what the trader wrote wins
    ("35000", "unknown", 1, 35000, None, ""),  # one piece: the same either way
])
def test_per_piece_or_lot_from_the_price(text, kind, qty, unit, lot, note):
    """DEC-094 (NJT, 6 Nov): a price that doesn't say per piece or for the lot is read from its size; between the
    two, per piece since DEC-137 (18 Nov: it was asked, and traders found
    "per piece or for the lot?" pointless for a laptop's price). Code decides, from pricing.price_kind_by_size_inr;
    the model only reports what was written."""
    from purchase_agent.config import get_settings
    from purchase_agent.njt.extract import ExtractedItem
    from purchase_agent.njt.normalise import normalise

    item = ExtractedItem(item_index=0, raw_span="", references_previous=False, device_type="laptop", brand="Dell",
                         model_raw="5490", cpu_vendor="intel", cpu_tier="i5", cpu_gen=8, ram_gb=8, ram_type=None,
                         storage_gb=256, storage_type="ssd", storage2_gb=None, storage2_type=None, screen_in=14,
                         touch=False, gpu=None, working="working", condition_raw=None, condition_norm="as_is",
                         battery_raw=None, display_raw=None, paint_raw=None, gpu_gb=0, paint_check=None,
                         screen_check=None, battery_check=None, qty=qty, price_text=text, price_kind=kind,
                         gst_terms="cash", location=None, llm_confidence="high")
    n = normalise(item, get_settings().pricing)
    assert (n.unit_price_inr, n.lot_price_inr) == (unit, lot)
    assert (note in n.flags or note in n.missing) if note else not {"price_kind"} & set(n.missing)


@pytest.mark.parametrize("offer, status, fields", [
    ({"cpu_tier": "i5", "cpu_gen": 8, "screen_in": 14}, "ok", []),
    ({"cpu_tier": "i5", "cpu_gen": 10}, "mismatch", ["cpu_gen"]),  # the model never had a 10th gen
    ({"cpu_tier": "i9", "cpu_gen": 8}, "mismatch", ["cpu_tier"]),
    ({"screen_in": 15.6}, "mismatch", ["screen_in"]),
    ({"gpu_gb": 2}, "ok", []),  # a graphics card was an option
    ({"touch": True, "ram_gb": 64}, "mismatch", ["ram_gb"]),
    ({"device_type": "desktop"}, "mismatch", ["device_type"]),
    ({}, "ok", []),  # nothing stated: nothing to check
])
def test_the_web_spec_check(offer, status, fields):
    """DEC-095: an offer's stated specs against its model's (as a web search found them, invented here); code decides,
    and only what the sources showed counts: an unknown field is never a mismatch."""
    from purchase_agent.njt.specs import ModelSpec, ProcessorOption, check, words

    spec = ModelSpec(found=True, model="Latitude 5490", device_type="laptop",
                     processors=[ProcessorOption(cpu_tier=t, cpu_gen=g) for t in ("i3", "i5", "i7") for g in (7, 8)],
                     screen_sizes_in=[14.0], touch="optional", graphics="optional", ram_types=["ddr4"], max_ram_gb=32,
                     sources=["https://www.dell.com/x"])
    result = check(spec, offer)
    assert (result["status"], result["fields"]) == (status, fields), result
    if status == "mismatch":
        assert words(result).startswith("doesn't match: the Latitude 5490") and words(result).endswith("(https://www.dell.com/x)")
    assert check(spec.model_copy(update={"found": False}), offer)["status"] == "unknown"  # a model not found: unknown
    assert check(spec.model_copy(update={"graphics": "none"}), {"gpu_gb": 2})["fields"] == ["gpu_gb"]
    assert "came with i3, i5 or i7 7th or 8th gen" in "; ".join(check(spec, {"cpu_tier": "i5", "cpu_gen": 10})["mismatches"])


def test_a_lot_is_one_row_quoted_as_a_whole():
    """DEC-091: a stock list is one lot. Its rows become quotation lines, one per brand, model, config and seller
    grade, the same config written two ways landing on one line; the totals are each line's quote x quantity at As
    Is and at Grade A; a row the template can't price is counted, not summed, and no unit is lost. In the sheet the
    lot is one row on the Lots tab and one in the Offers Log; its rows have none of their own."""
    from purchase_agent.njt import lots

    item = dict(message_id="m9", chat="chat", sender="Trader", sender_phone="+919811111111",
                sent_at="2026-11-06T10:00:00+05:30", item="Dell 5490 i5-8 8/256", status="priced",
                outcome="reference_target", tab=OFFERS_LOG, reason="", missing="", flags="", attachment_kind="spreadsheet",
                media_ref=None, sheet="Stock", lot_id="m9-att", demand_match="match", line_no=None, ratio=None,
                condition=None, gst_terms=None, their_price_inr=None, target_inr=None, sheet_labels="")
    i5 = {"type": "Laptop", "processor": "I5-8TH", "ram": "8GB DDR4", "storage": "256SSD", "working": "Working"}
    rows = [
        dict(item, record_id="m9-d1", item_index=1, qty=40, units=list(range(3, 43)), labels=i5,
             quote_as_is_inr=15000.0, quote_grade_a_inr=18000.0, flags="working_assumed", their_price_inr=14000.0,
             extracted={"brand": "Dell", "model_raw": "Latitude 5490", "condition_raw": "A", "raw_span": "Dell 5490 i5"}),
        dict(item, record_id="m9-d2", item_index=2, qty=10, units=list(range(43, 53)), labels=i5,
             quote_as_is_inr=15000.0, quote_grade_a_inr=18000.0, demand_match="none",
             extracted={"brand": "Dell", "model_raw": "Latitude 5490", "condition_raw": "A", "raw_span": "DELL 5490"}),
        dict(item, record_id="m9-d3", item_index=3, qty=5, units=list(range(53, 58)), labels=dict(i5, working="Not Working"),
             quote_as_is_inr=6000.0, quote_grade_a_inr=7000.0,
             extracted={"brand": "Dell", "model_raw": "Latitude 5490", "condition_raw": "A", "raw_span": "dead"}),
        dict(item, record_id="m9-d4", item_index=4, qty=3, units=[58, 59, 60], labels={}, status="ask_njt",
             outcome="ask_njt", reason="no row for this processor",
             extracted={"brand": "Acer", "model_raw": "TravelMate", "condition_raw": "B", "raw_span": "Acer"}),
    ]
    lines = lots.quote_lines(rows)
    assert [(q.model, q.qty, q.priced) for q in lines] == [("Latitude 5490", 50, True), ("Latitude 5490", 5, True),
                                                            ("TravelMate", 3, False)]
    assert lines[0].units == [("Stock", n) for n in range(3, 53)] and lines[0].fits == 40
    assert lines[2].note.startswith("Ask NJT") and lines[0].assumed == "working assumed"
    totals = lots.summary(lines, 1.09, expected_units=58)
    assert totals["quote_as_is"] == 15000 * 50 + 6000 * 5 and totals["quote_grade_a"] == 18000 * 50 + 7000 * 5
    assert totals["cash_as_is"] == round(totals["quote_as_is"] / 1.09) and totals["avg_as_is"] == round(780000 / 55)
    assert (totals["units"], totals["units_not_priced"], totals["units_match_file"]) == (58, 3, True)
    assert (totals["their_total"], totals["their_units"], lines[0].their_price) == (14000 * 40, 40, "14,000")
    assert not lots.summary(lines, 1.09, expected_units=60)["units_match_file"]  # two units lost: said, not hidden

    assert decide("lot_quoted", rules=RULES) == ("lot_quoted", "Lots")
    lot = dict(item, record_id="m9-att", item_index=None, lot_id="", status="lot_quoted", outcome="lot_quoted",
               tab="Lots", item="", qty=None, lot={**totals, "lot_ref": "Lot 238.xlsx", "list_price": "", "quotation": "T-58.xlsx"})
    tabs = route([lot, *rows])
    assert [r["offer_id"] for r in tabs[OFFERS_LOG]] == ["m9-att"] and len(tabs["Lots"]) == 1
    row = tabs["Lots"][0]
    assert (row["lot_id"], row["units"], row["config_lines"], row["quote_as_is_lakh"]) == ("m9-att", 58, 3, 7.8)
    assert row["quotation"] == "on the agent's machine: T-58.xlsx" and row["file_link"] == "no link yet"
    assert row["their_ask"] == "5.6 lakh: their prices x quantities (40 units)"  # a rate list's own prices
    # DEC-109: the lot's Offers Log row shows its price, per unit and in cash as every offer's target is (the quote
    # / 1.09), averaged over the priced units; the totals, GST included, in words
    log = tabs[OFFERS_LOG][0]
    cash = round(totals["cash_as_is"] / 55)
    assert (log["qty"], log["target_price"], log["target_as_is"]) == (58, cash, cash)
    assert (log["target_grade_a"], log["their_price"]) == (round(935000 / 1.09 / 55), 14000)
    assert "7.8 lakh As Is" in log["item"] and "9.35 lakh Grade A" in log["item"], log["item"]
    asked = route([dict(lot, lot={**lot["lot"], "their_lot_price": 580000})])[OFFERS_LOG][0]
    assert asked["their_price"] == 10000  # a price for the whole lot: per unit over every unit


@pytest.mark.parametrize("offer, result, rows, flags", [
    ({"brand": "Dell", "cpu_tier": "i5", "cpu_gen": 8}, "match", ("3", "4"), ()),  # two pools, both recorded
    ({"brand": "hp", "cpu_tier": "i5", "cpu_gen": 8}, "match", ("3",), ()),
    ({"brand": "Dell", "cpu_tier": "i5"}, "partial", ("3", "4", "7", "12"), ()),  # generation not stated
    ({"brand": "Dell", "cpu_tier": "i5", "cpu_gen": 8, "device_type": "unknown"}, "partial", ("3", "4"), ()),
    ({"cpu_tier": "i5", "cpu_gen": 8}, "partial", ("3", "4", "11"), ()),  # brand not stated
    ({"brand": "Samsung", "cpu_tier": "i5", "cpu_gen": 8}, "none", (), ()),
    ({"brand": "Dell", "cpu_tier": "i3", "cpu_gen": 8}, "none", (), ()),
    ({"brand": "Asus", "cpu_tier": "i3", "cpu_gen": 8}, "partial", ("11",), ()),  # an unmapped spelling: can't tell
    ({"brand": "Dell", "cpu_tier": "i3", "cpu_gen": 10, "device_type": "desktop"}, "none", (),
     ("desktop_demand_off",)),  # desktops off
    ({"brand": "HP", "model": "EliteBook 830 G6", "cpu_tier": "i7", "cpu_gen": 10}, "match", ("6",), ()),  # B2B model
    ({"brand": "HP", "model": "440G6", "cpu_tier": "i7", "cpu_gen": 10}, "match", ("6",), ()),
    ({"brand": "HP", "model": "PRO-BOOK 440 G6 6XJ55AV", "cpu_tier": "i7", "cpu_gen": 10}, "match", ("6",),
     ()),  # a part number after the model doesn't count (DEC-051)
    ({"brand": "HP", "model": "840 G6", "cpu_tier": "i7", "cpu_gen": 10}, "none", (),
     ("b2b_model_differs",)),  # B2B, another model
    ({"brand": "HP", "model": "830 G6 Gen 2", "cpu_tier": "i7", "cpu_gen": 10}, "none", (),
     ("b2b_model_differs",)),  # more than a part number after it: another model
    ({"brand": "HP", "cpu_tier": "i7", "cpu_gen": 10}, "partial", ("6",), ()),  # B2B, model not stated
    ({"brand": "Dell", "model": "5410", "cpu_tier": "i5", "cpu_gen": 10}, "match", ("3", "7"), ()),  # B2B/B2C
    ({"brand": "Dell", "model": "Latitude5410", "cpu_tier": "i5", "cpu_gen": 10}, "match", ("3", "7"), ()),
    ({"brand": "Dell", "model": "5420", "cpu_tier": "i5", "cpu_gen": 10}, "match", ("3",), ()),
    ({"brand": "Lenovo", "model": "T470", "cpu_tier": "i5", "cpu_gen": 7}, "match", ("5",), ()),
    ({"brand": "Lenovo", "model": "E470", "cpu_tier": "i5", "cpu_gen": 7}, "match", ("5",),
     ("requirement_models_not_checked",)),  # a B2C row's model list
    ({"brand": "Lenovo", "cpu_tier": "ryzen_5"}, "partial", ("3",), ()),  # 5000 series not stated
    ({"brand": "Lenovo", "cpu_tier": "ryzen_7_pro"}, "match", ("3",), ()),
    ({"brand": "Lenovo", "cpu_tier": "ryzen_7"}, "partial", ("3",), ()),  # Pro not written
    ({"brand": "Acer", "cpu_tier": "ryzen_7"}, "match", ("10",), ()),
    ({"brand": "Acer", "cpu_tier": "ryzen_7_pro"}, "partial", ("10",), ()),  # a Pro on a plain row: can't tell
    ({"brand": "Dell", "model": "5420", "cpu_tier": "i5", "cpu_gen": 11}, "match", ("12",), ()),  # "Any" is any brand
    ({"brand": "Samsung", "cpu_tier": "i5", "cpu_gen": 11}, "match", ("12",), ()),  # a brand no other row names
    ({"cpu_tier": "i5", "cpu_gen": 11}, "match", ("12",), ()),  # brand not stated: any brand fits
])
def test_demand_match(offer, result, rows, flags):
    offer = {"device_type": "laptop", "brand": None, "model": None, "cpu_gen": None, **offer}
    assert DEMAND.match(**offer) == (result, rows, flags)
    assert Demand.from_rows([], CFG).match(**offer).result == "no_demand_data"


@pytest.mark.parametrize("text, rupees, flag", [  # rule 7's input: a trader's price as written (spec §9 notes)
    ("17.5k", 17_500, None), ("16,800/-", 16_800, None), ("3.6 lakh", 360_000, None), ("17", 17_000, "price_scaled_k"),
    ("55???", None, "price_hidden"), ("59XXX", None, "price_hidden"), ("₹18,XXX/-", None, "price_hidden"),
    ("1XXXXX", None, "price_hidden"), ("4?750", None, "price_hidden"),  # never a number read in: asked (DEC-051)
    ("1???/??", None, "price_hidden"), ("14---/--", None, "price_hidden"), ("????/??", None, "price_hidden"),  # DEC-213
    ("_ _000", None, "price_hidden"), ("1__00", None, "price_hidden"), ("000", None, "price_hidden"),  # never a price of 0
    ("MRP 199900", None, "price_is_mrp"),
    ("25,45O", 25_450, "price_letter_o"),
])
def test_price_as_written(text, rupees, flag):
    value, flags = parse_price(text, 1000)
    assert value == rupees and (flag is None or flag in flags), (value, flags)


# DEC-028: PO deadline tracking on invented To Purchase versions. Each row: (the versions' days and what each shows,
# today, the PO status, the goods status). A PO is due 5 days after Date Added, the goods 10 days after.
PO_CFG = {"po_days": 5, "goods_days": 10, "day_count": "calendar", "received_statuses": ["Closed", "Received"]}


def _versions(*states):
    from datetime import date
    base = {"Date Added": "1-Oct", "Item_group": "Laptops", "Brand": "Dell", "Model": "5490", "Processor": "i5 8th"}
    return [(date(2026, 10, d), [{**base, **state}]) for d, state in states]


@pytest.mark.parametrize("name, states, today, po, goods", [
    ("nothing yet, inside both deadlines", [(2, {})], 4, "not_yet_due", "not_yet_due"),
    ("no PO after 5 days", [(2, {})], 7, "overdue", "not_yet_due"),
    ("PO dated on time, goods late", [(2, {}), (4, {"Po": "PO-1", "Po Date": "4-Oct-2026"}), (13, {"Po": "PO-1", "Status": "Closed"})],
     14, "on_time", "late"),
    ("PO dated late", [(2, {}), (8, {"Po": "PO-1", "Po Date": "7-Oct-2026"})], 9, "late", "not_yet_due"),
    ("PO number without a date: the version's day", [(3, {"Po": "PO-1"})], 9, "on_time", "not_yet_due"),
    ("received on time", [(2, {"Po": "PO-1", "Po Date": "2-Oct-2026"}), (9, {"Po": "PO-1", "Status": "Received"})],
     20, "on_time", "on_time"),
    ("in transit isn't received", [(2, {"Po": "PO-1", "Po Date": "2-Oct-2026"}), (9, {"Po": "PO-1", "Status": "In Transit"})],
     12, "on_time", "overdue"),
])
def test_po_deadlines(name, states, today, po, goods):
    from datetime import date

    from purchase_agent.njt.po_tracking import track
    (t,) = track(_versions(*states), PO_CFG, date(2026, 10, today))
    assert (t.po_status, t.goods_status) == (po, goods), (name, t)


def test_po_working_days_skip_sundays():
    from datetime import date

    from purchase_agent.njt.po_tracking import add_days
    assert add_days(date(2026, 10, 24), 5, {"day_count": "working", "weekend_days": [6]}) == date(2026, 10, 30)  # Sat + 5, Sunday skipped
    assert add_days(date(2026, 10, 24), 5, {"day_count": "calendar"}) == date(2026, 10, 29)


@pytest.mark.parametrize("raw, norm, condition, flagged", [
    ("A++ condition", "unknown", "grade_a", True), ("A+++ superb condition", "unknown", "grade_a", True),
    ("A+ class", "unknown", "grade_a", True), ("A grade", "grade_a", "grade_a", False),
    ("as is", "as_is", "as_is", False), ("import", "unknown", "unknown", False),
])
def test_a_plus_grades_are_grade_a(raw, norm, condition, flagged):
    """DEC-139 (18 Nov): "A+", "A++" and "A+++ class" got "Grade A or as-is?" in four chats on the first
    day. They are Grade A, flagged, and get the Grade A checks as any Grade A offer; "import" is still asked."""
    from purchase_agent.config import get_settings
    from purchase_agent.njt.extract import ExtractedItem
    from purchase_agent.njt.normalise import normalise

    item = ExtractedItem(item_index=0, raw_span="", references_previous=False, device_type="laptop", brand="Dell",
                         model_raw="5490", cpu_vendor="intel", cpu_tier="i5", cpu_gen=8, ram_gb=8, ram_type=None,
                         storage_gb=256, storage_type="ssd", storage2_gb=None, storage2_type=None, screen_in=14,
                         touch=False, gpu=None, working="working", condition_raw=raw, condition_norm=norm,
                         battery_raw=None, display_raw=None, paint_raw=None, gpu_gb=0, paint_check=None,
                         screen_check=None, battery_check=None, qty=10, price_text="17500", price_kind="per_unit",
                         gst_terms="cash", location=None, llm_confidence="high")
    n = normalise(item, get_settings().pricing)
    assert n.condition == condition and ("grade_a_from_a_plus" in n.flags) == flagged
    assert ("condition" in n.missing) == (condition == "unknown")
