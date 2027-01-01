"""The code half of extraction: turn what the LLM read into numbers and a pricing query.

Prices are parsed here from the text the trader wrote, never taken as numbers from the LLM:
"17.5k" → 17500, "3.6 lakh" → 360000, and a bare price below price_shorthand_k_threshold is read
as thousands ("17" → 17000) and flagged price_scaled_k. Spec §9 notes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from purchase_agent.config import PricingConfig
from purchase_agent.njt.extract import ExtractedItem
from purchase_agent.njt.pricing import PriceQuery
from purchase_agent.njt.vocabulary import (brand_from_model, brand_from_number, canonical_brand, device_from_model,
                                           gen_from_processor_number)

BINARY_TB = {1024.0: 1000.0, 2048.0: 2000.0, 4096.0: 4000.0}  # "1024 GB" is 1 TB, which the sheet calls 1000

_NUMBER = r"(\d+(?:\.\d+)?)"
_LAKH = re.compile(rf"{_NUMBER}\s*(?:lakhs?|lacs?|l)\b")
_THOUSAND = re.compile(rf"{_NUMBER}\s*k\b")
_PLAIN = re.compile(_NUMBER)
# digits masked or unreadable: "55???", "59xxx", "1xxxxx" (DEC-051); "14---/--", "????/??": an open quote (DEC-213);
# "_ _000", "1__00" (10 Dec: read as a price of 0)
_HIDDEN = re.compile(r"\d[?x*_]|[?x*_]\d|\d-{2,}|\?{2,}|_\s*_")
_LETTER_O = re.compile(r"(?<=\d)o|o(?=\d)")  # "25,45O": a letter O typed for a zero
A_PLUS = re.compile(r"(?<![a-z])a\s*\+{1,3}", re.IGNORECASE)  # "A+", "A++ condition", "A+++ class" (DEC-139)
PER_PIECE_IN_BAND = "per_piece_assumed_in_band"  # DEC-137: a price between the two sizes, read per piece


@dataclass
class NormalisedItem:
    query: PriceQuery
    unit_price_inr: float | None
    lot_price_inr: float | None
    qty: int | None
    condition: str
    gst_terms: str
    missing: list[str] = field(default_factory=list)  # what to ask the trader for
    flags: list[str] = field(default_factory=list)


def parse_price(text: str, k_threshold: int) -> tuple[float | None, list[str]]:
    """Rupees from a price as written. Ambiguous text (several numbers) gives None, and so do hidden
    digits and an MRP: the agent asks for the price rather than reading one in (DEC-051)."""
    s = text.lower().replace(",", "").replace("₹", " ").replace("rs.", " ").replace("/-", " ")
    if "mrp" in s:
        return None, ["price_is_mrp"]
    if _HIDDEN.search(s) or (re.search(r"\d", s) and not re.search(r"[1-9]", s)):  # "000": no price is 0
        return None, ["price_hidden"]
    flags = []
    if _LETTER_O.search(s):
        s, flags = _LETTER_O.sub("0", s), ["price_letter_o"]
    for pattern, scale in ((_LAKH, 100_000), (_THOUSAND, 1_000)):
        if len(found := pattern.findall(s)) == 1:
            return float(found[0]) * scale, flags
    numbers = _PLAIN.findall(s)
    if len(numbers) != 1:
        return None, flags + ["price_unparsed"]
    value = float(numbers[0])
    if value < k_threshold:
        return value * 1_000, flags + ["price_scaled_k"]
    return value, flags


def normalise(item: ExtractedItem, cfg: PricingConfig) -> NormalisedItem:
    flags: list[str] = []
    missing: list[str] = []

    price = None
    if item.price_text:
        price, price_flags = parse_price(item.price_text, cfg.price_shorthand_k_threshold)
        flags += price_flags
    unit = lot = None
    kind = item.price_kind
    if kind == "unknown" and price is not None and item.qty != 1 and cfg.price_kind_by_size_inr:
        # DEC-094 (NJT): the message doesn't say; a small price is per piece, a large one for the lot; between, per
        # piece (DEC-137: the pipeline reads it for the lot only when per piece is far above the target), or asked
        per_piece_below, lot_above = cfg.price_kind_by_size_inr
        if price < per_piece_below:
            kind = "per_unit"
            flags.append("per_piece_from_price_size")
        elif price > lot_above:
            kind = "lot"
            flags.append("lot_price_from_price_size")
        elif cfg.price_kind_in_band == "assume":
            kind = "per_unit"
            flags.append(PER_PIECE_IN_BAND)
    if kind == "lot":
        lot = price
        if lot is not None and item.qty:
            unit = lot / item.qty
            flags.append("unit_from_lot")
    elif kind == "per_unit" or item.qty == 1:  # one piece: per piece and lot are the same
        unit = price
    elif price is not None:  # per piece or for the lot? Ask, don't assume (DEC-032)
        missing.append("price_kind")
    if price is None:
        missing.append("price")
    elif unit is not None:
        low, high = cfg.plausible_unit_price_inr
        if not low <= unit <= high:
            flags.append("price_out_of_range")

    condition = item.condition_norm
    if condition == "unknown" and cfg.a_plus_is_grade_a and A_PLUS.search(item.condition_raw or ""):
        condition = "grade_a"  # "A++ condition": Grade A, with the Grade A checks as any (DEC-139)
        flags.append("grade_a_from_a_plus")
    if condition == "unknown":  # a written "Import" comes back unknown: the grade is asked (DEC-023, DEC-036)
        missing.append("condition")
    if item.gst_terms == "unknown" and cfg.ask_gst_terms:
        missing.append("gst_terms")
    elif item.gst_terms == "plus_gst" and cfg.ask_gst_rate:  # "900+": 9% or 18%? Asked, not assumed (PUR-CR-024)
        missing.append("gst_rate")

    # Null stays null: pricing asks for anything it needs that the trader didn't write (DEC-032).
    gpu_gb = item.gpu_gb  # the model's reading of the graphics card, 0 = none (DEC-076)
    working = {"working": True, "not_working": False}.get(item.working)
    if item.references_previous:
        flags.append("references_previous")
    if item.llm_confidence == "low":
        flags.append("llm_low_confidence")

    brand = canonical_brand(item.brand)  # "Dell Inc." (asset lists) is Dell
    if not brand and cfg.brand_from_model and (brand := brand_from_model(item.model_raw) or brand_from_number(item.model_raw)):
        flags.append("brand_from_model")  # "Latitude 5490": Dell; "T14 Gen 2": Lenovo (code, not the LLM; DEC-138)
    device_type = item.device_type
    big_screen = (item.screen_in or 0) >= 19  # an all-in-one's: never read as a laptop
    if device_type in (None, "unknown") and cfg.device_from_model and not big_screen and device_from_model(brand, item.model_raw):
        device_type = "laptop"  # "dell 5420" is a Latitude: NJT's buyers never ask (code, not the LLM; DEC-080)
        flags.append("device_from_model")
    cpu_tier, cpu_gen, cpu_vendor = item.cpu_tier, item.cpu_gen, item.cpu_vendor
    if cpu_gen is None and cpu_tier in (None, "i3", "i5", "i7", "i9") and (
            found := gen_from_processor_number(item.raw_span, cpu_tier)):  # "i5-10310U": 10th (DEC-220, F1)
        (cpu_tier, cpu_gen), cpu_vendor = found, cpu_vendor or "intel"
        flags.append("gen_from_processor_number")
    query = PriceQuery(
        device_type=device_type, brand=brand, model=item.model_raw, cpu_vendor=cpu_vendor,
        cpu_tier=cpu_tier, cpu_gen=cpu_gen, ram_gb=item.ram_gb, ram_type=item.ram_type,
        storage_gb=BINARY_TB.get(item.storage_gb, item.storage_gb), storage_type=item.storage_type,
        storage2_gb=BINARY_TB.get(item.storage2_gb, item.storage2_gb), storage2_type=item.storage2_type,
        screen_in=item.screen_in, touch=item.touch,
        working=working, gpu_gb=gpu_gb,
    )
    return NormalisedItem(query, unit, lot, item.qty, condition, item.gst_terms, missing, flags)
