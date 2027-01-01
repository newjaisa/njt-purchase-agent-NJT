"""PUR-CR-024 (Vishesh, 31 Dec 2026): what "900+" means. GST extra is 9% or 18%; not told, the trader is asked, never
assumed. The rate is read from the trader's own words by code; what the AI says about it is only kept when they say it.
The ERP reads a supplier's quotation by the same rule (nj_features/purchase/quote_gst.py)."""
from __future__ import annotations

import re

_RATE = re.compile(r"(?<![\d.])(9|18)(?:\.0+)?\s*%|\bgst\s*@?\s*(9|18)(?![\d.]|\s*k\b|\s*,\d)|(?<![\d.])(9|18)\s*(?:percent|gst)\b", re.I)
_BARE = re.compile(r"\W*(?:gst|yes|haan|han|ji|sir|bhai|extra|only|it'?s|hai|bill|[\s,.+@])*(9|18)\s*(?:%|percent|per\s*cent)?"
                   r"(?:gst|yes|haan|han|ji|sir|bhai|extra|only|hai|hoga|bill|wala|[\s,.+!])*\W*", re.I)


def rate(text: str | None, asked: bool = False) -> int | None:
    """9 or 18 when the text says one of them, else None (both named: None). asked: the answer to our question, where a
    bare "18" is enough."""
    found = {int(next(g for g in m if g)) for m in _RATE.findall(text or "")}
    if not found and asked and (m := _BARE.fullmatch(text or "")):
        found = {int(m.group(1))}
    return found.pop() if len(found) == 1 else None


def checked(item, text: str | None):
    """A new reading's GST terms with the rate its own line, else the whole message, says."""
    if not str(item.gst_terms).startswith("plus_gst"):
        return item
    told = rate(item.raw_span) or rate(text)
    return item.model_copy(update={"gst_terms": f"plus_gst_{told}" if told else "plus_gst"})


def answered(now: dict, before: dict, text: str | None) -> dict:
    """An answer's reading laid over an offer whose price has GST extra. A bare "18%" is the rate and nothing else (never
    a price of 18 thousand or 18 pieces); a new "16.5k + gst" keeps the rate already told."""
    if not str(before.get("gst_terms")).startswith("plus_gst"):
        return now
    if (told := rate(text, asked=True)) and _BARE.fullmatch(text or ""):
        keep = {k: now[k] for k in ("item_index", "raw_span", "references_previous", "llm_confidence") if k in now}
        return {**{k: None for k in now}, **keep, "gst_terms": f"plus_gst_{told}"}
    if now.get("gst_terms") in (None, "unknown", "plus_gst"):
        if told := rate(text):
            return {**now, "gst_terms": f"plus_gst_{told}"}
        if now.get("gst_terms") == "plus_gst":
            return {**now, "gst_terms": before["gst_terms"]}
    return now
