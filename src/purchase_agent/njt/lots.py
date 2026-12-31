"""Lots (DEC-091): a stock list a trader sends as a file is one lot, quoted as a whole for NJT's buyers, the way NJT's
own lot quotations are built: one line per distinct config, quoted As Is with Grade A alongside, and a total.

- grouping(): from the column roles the model gave (njt/extract.read_layout) to how the reader groups a sheet's rows
  (core/documents.Grouping): only the columns that describe the device tell rows apart, so serials, tags and
  cosmetic notes no longer keep identical devices apart.
- quote_lines(): the lot's priced rows (pipeline records) as the quotation's lines, rows of one config together.
- summary(): the lot's totals for the Lots tab and the Offers Log.

The trader never gets a price for a lot from the agent (DEC-026; NJT, 23 Oct): this is for the buyer.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field

from purchase_agent.core.documents import Grouping, Line
from purchase_agent.njt import plain
from purchase_agent.njt.extract import ColumnOf, FileLayout, SheetLayout

READABLE = ("stock_list", "inspection_report", "rate_list")
KEY_ROLES = {"device_type", "brand", "model", "processor", "generation", "ram", "storage", "screen", "touch",
             "graphics", "grade", "working"}
SENT_ROLES = KEY_ROLES | {"quantity", "price"}
DETAIL_ROLES = ("unit_id", "grade", "working", "detail")  # a unit's own columns, for the quotation's Details
# What a lot line's price rests on besides what the list says, shown in words
ASSUMED = ("brand_not_stated", "device_from_model_words", "storage_not_in_template", "storage_as_256_ssd",
           "cpu_from_model_table", "cpu_guessed_from_model", "ram_assumed", "storage_assumed", "working_assumed",
           "touch_assumed", "gpu_assumed", "screen_not_stated", "device_type_assumed", "device_from_model",
           "brand_from_model", "brand_from_erp_model", "row_alternatives_lower", "device_from_erp_model", "brand_from_model_words", "ram_type_from_gen_rule", "storage_type_assumed", "storage_250_as_256_ssd",
           "gst_terms_assumed_cash")
GUESSED = "cpu_guessed_from_model"
LOT_NEVER_NEEDS = {"price", "condition", "gst_terms", "gst_rate", "qty"}  # asked of an offer, never what stops a lot line's price
LAKH = 100_000


def _ids(sheet: SheetLayout, lines: list[Line]) -> set[str]:
    """A sheet's unit ids (serials, tags) below its header."""
    cols = [c.column - 1 for c in sheet.columns if c.role == "unit_id"]
    return {line.cells[j].strip().upper() for line in lines if line.row > (sheet.header_row or 0)
            for j in cols if j < len(line.cells) and len(line.cells[j].strip()) >= 6}


def _read(layout: FileLayout, raw: dict[str, list[Line]]) -> list[SheetLayout]:
    """The sheets to read: device sheets that exist, have a header and a column naming the device. Every one is
    read: in NJT's real files several sheets hold different units (no serial shared). The one exception is an
    inspection sheet whose unit ids mostly repeat a list's: the same units, read once (joining the two is for
    later)."""
    usable = []
    for sheet in layout.sheets:
        roles = {c.role for c in sheet.columns}
        if (sheet.kind in READABLE and sheet.sheet in raw and sheet.header_row is not None
                and any(line.row == sheet.header_row for line in raw[sheet.sheet]) and roles & {"model", "processor"}):
            usable.append(sheet)
    listed = set().union(*(_ids(s, raw[s.sheet]) for s in usable if s.kind != "inspection_report"))
    keep = []
    for s in usable:
        ids = _ids(s, raw[s.sheet]) if s.kind == "inspection_report" else set()
        if not (ids and listed and len(ids & listed) >= len(ids) / 2):
            keep.append(s)
    return keep


# what an inspection found wins over the list (DEC-114); the processor too (DEC-220, F4: "inspection wins where it
# exists", NJT's skill)
JOINED_ROLES = ("ram", "storage", "working", "grade", "processor", "generation")
CARRIED_ROLES = (*JOINED_ROLES, "detail")  # an inspection's columns that go with each unit


def inspection_join(layout: FileLayout, raw: dict[str, list[Line]]) -> tuple[FileLayout, dict[str, list[Line]], set[str]]:
    """DEC-114: a stock list with an inspection sheet of the same units (its unit ids mostly the list's; read once,
    DEC-091): each unit's inspection row joined to its list row by serial, as NJT's lot-quotation skill does ("Join on
    serial. Inspection wins where it exists"). RAM, storage, working and grade as found replace the list's, or are
    added when the list has no such column, so units split by what was found; the inspection's notes go with the unit,
    and a last column says whether it was inspected. Returns the layout with the columns added, the list sheets' rows
    joined, and the inspection sheets used; the file's own rows are untouched (the quotation keeps the seller's
    sheets as they are)."""
    usable = [s for s in layout.sheets if s.kind in READABLE and s.sheet in raw and s.header_row is not None
              and any(line.row == s.header_row for line in raw[s.sheet])
              and {c.role for c in s.columns} & {"model", "processor"}]
    checks = [s for s in usable if s.kind == "inspection_report"]
    sheets, joined, used = list(layout.sheets), {}, set()
    for lst in (s for s in usable if s.kind != "inspection_report"):
        ids = _ids(lst, raw[lst.sheet])
        qs = next((s for s in checks if (found := _ids(s, raw[s.sheet])) and ids and len(found & ids) >= len(found) / 2),
                  None)
        if qs is None:
            continue
        used.add(qs.sheet)
        q_ids = [c.column - 1 for c in qs.columns if c.role == "unit_id"]
        by_serial: dict[str, Line] = {}
        for line in raw[qs.sheet]:
            if line.row > qs.header_row:
                for j in q_ids:
                    if j < len(line.cells) and len(line.cells[j].strip()) >= 6:
                        by_serial.setdefault(line.cells[j].strip().upper(), line)
        q_head = next(line for line in raw[qs.sheet] if line.row == qs.header_row)
        own = {c.role: c.column - 1 for c in lst.columns if c.role in JOINED_ROLES}
        width = max(len(line.cells) for line in raw[lst.sheet])
        columns, carried = list(lst.columns), []  # carried: (list column, inspection column, header of an added one)
        for c in sorted(qs.columns, key=lambda c: c.column):
            if c.role not in CARRIED_ROLES:
                continue
            if c.role in own:
                carried.append((own[c.role], c.column - 1, ""))
            else:
                label = (q_head.cells[c.column - 1] if c.column - 1 < len(q_head.cells) else "") or c.role
                carried.append((width, c.column - 1, f"{label} ({qs.sheet})"))
                columns.append(ColumnOf(column=width + 1, role=c.role))
                width += 1
        columns.append(ColumnOf(column=width + 1, role="detail"))  # inspected or not
        l_ids = [c.column - 1 for c in lst.columns if c.role == "unit_id"]
        lines = []
        for line in raw[lst.sheet]:
            cells = list(line.cells) + [""] * (width + 1 - len(line.cells))
            if line.row == lst.header_row:
                for at, _, label in carried:
                    cells[at] = label or cells[at]
                cells[width] = "Inspection"
            elif line.row > lst.header_row:
                # every id column is tried: a list numbers its rows ("Sl No") beside the serial, both read as ids
                hit = next((by_serial[v] for j in l_ids if j < len(line.cells)
                            and (v := line.cells[j].strip().upper()) in by_serial), None)
                for at, q, _ in carried:
                    if hit and q < len(hit.cells) and hit.cells[q].strip():
                        cells[at] = hit.cells[q].strip()
                cells[width] = f"inspected ({qs.sheet})" if hit else "not inspected"
            lines.append(Line(line.row, cells, line.count, list(line.members)))
        joined[lst.sheet] = lines
        sheets[sheets.index(lst)] = SheetLayout(sheet=lst.sheet, kind=lst.kind, header_row=lst.header_row, columns=columns)
    return FileLayout(sheets=sheets), joined, used


def grouping(layout: FileLayout, raw: dict[str, list[Line]]) -> dict[str, Grouping]:
    """Each readable sheet's Grouping; {} when none is usable (the reader then merges as before)."""
    out = {}
    for sheet in _read(layout, raw):
        width = max(len(line.cells) for line in raw[sheet.sheet])
        cols = {c.column - 1: c.role for c in sheet.columns if 1 <= c.column <= width}
        key = sorted(j for j, role in cols.items() if role in KEY_ROLES)
        quantity = next((j for j, role in sorted(cols.items()) if role == "quantity"), None)
        out[sheet.sheet] = Grouping(sheet.header_row, key, sorted(j for j, role in cols.items() if role in SENT_ROLES),
                                    quantity)
    return out


def detail_columns(layout: FileLayout | None, sheet: str) -> list[tuple[int, str]]:
    """A read sheet's columns about one unit (serial, grade, working, condition notes): (0-based column, role)."""
    found = next((s for s in (layout.sheets if layout else []) if s.sheet == sheet), None)
    if not found:
        return []
    return [(c.column - 1, c.role) for c in sorted(found.columns, key=lambda c: c.column) if c.role in DETAIL_ROLES]


@dataclass
class QuoteLine:
    """One line of a lot's quotation: every unit of one config, as one price."""
    brand: str
    model: str
    labels: dict  # the template's inputs (pricing.RowLabels): type, processor, ram, storage, display, touch, series...
    seller_grade: str = ""  # as the list wrote it; a mix with each grade's units ("A 40, B 30") when they differ
    qty: int = 0
    quote_as_is: float | None = None  # the template's quote per unit, GST included
    quote_grade_a: float | None = None
    fits: int = 0  # units fitting a To Purchase row
    assumed: str = ""
    note: str = ""  # why it has no price, in words
    as_listed: str = ""
    units: list[tuple[str, int]] = field(default_factory=list)  # (sheet, row) of each unit, when known
    grades: Counter = field(default_factory=Counter)  # the seller's grades and their units
    their: list[tuple[float, int]] = field(default_factory=list)  # the seller's own price per unit, and its units
    spec: dict | None = None  # DEC-095: the web spec check of its rows (a mismatch wins over ok)
    source: str = ""  # DEC-197: whose price it is: the ERP's, the engine's (and why), or DEC-201's fixed value

    @property
    def their_price(self) -> str:
        """The seller's price per unit as written (a range when the line's rows differ); "" when none was given."""
        if not self.their:
            return ""
        low, high = min(p for p, _ in self.their), max(p for p, _ in self.their)
        return f"{low:,.0f}" if low == high else f"{low:,.0f}-{high:,.0f}"

    @property
    def priced(self) -> bool:
        return self.quote_as_is is not None or self.quote_grade_a is not None

    @property
    def guessed(self) -> bool:
        """Its processor was guessed from the model (DEC-092): the buyer checks it."""
        return "processor guessed" in self.assumed


def _flags(r: dict) -> list[str]:
    return [f.strip() for f in (r.get("flags") or "").split(",") if f.strip()]


def _note(r: dict) -> str:
    if r.get("quote_as_is_inr") is not None or r.get("quote_grade_a_inr") is not None:
        return ""
    if r["status"] in ("ask_njt", "impossible_config"):
        return f"Ask NJT: {plain.clean(r['reason'])}" if r.get("reason") else "Ask NJT"
    needed = [f for f in (r.get("missing") or "").split(", ") if f and f not in LOT_NEVER_NEEDS]
    if needed:  # what stops this line's price; never the price, grade or GST terms a lot doesn't need (DEC-110)
        return f"missing: {plain.fields(', '.join(needed))}"
    return plain.clean(r.get("reason") or "") or plain.outcome(r.get("outcome") or r["status"])


def quote_lines(records: list[dict]) -> list[QuoteLine]:
    """A lot's rows (records with lot_id) as quotation lines: rows of one brand, model and config together, their
    quantities added, as NJT's own quotations do; the seller's grades stay on the line as a mix. Priced lines first,
    by As Is total, largest first."""
    lines: dict[tuple, QuoteLine] = {}
    for r in records:
        ex = r.get("extracted") or {}
        brand, model = (ex.get("brand") or "").strip(), (ex.get("model_raw") or "").strip()
        labels = r.get("labels") or {}
        grade = (ex.get("condition_raw") or "").strip()
        key = (brand.lower(), model.lower(), json.dumps(labels, sort_keys=True) if labels else f"raw:{r['item']}")
        qty = r.get("qty") or 1
        line = lines.get(key)
        if line is None:
            line = lines[key] = QuoteLine(brand, model, labels, quote_as_is=r.get("quote_as_is_inr"),
                                          quote_grade_a=r.get("quote_grade_a_inr"), note=_note(r),
                                          assumed=plain.flags(", ".join(f for f in _flags(r) if f in ASSUMED)),
                                          as_listed=ex.get("raw_span") or r["item"], source=r.get("price_source") or "")
        line.qty += qty
        line.grades[grade] += qty
        if r.get("their_price_inr"):
            line.their.append((r["their_price_inr"], qty))
        if (s := r.get("spec_check")) and (line.spec is None or s["status"] == "mismatch"):
            line.spec = s
        line.fits += qty if r.get("demand_match") == "match" else 0
        rows = r.get("units") or ([r["row"]] if r.get("row") else [])
        line.units += [(r.get("sheet") or "", row) for row in rows]
    for line in lines.values():
        named = {g: n for g, n in line.grades.items() if g}
        line.seller_grade = (next(iter(named)) if len(named) == 1 and not line.grades.get("")
                             else ", ".join(f"{g or 'not stated'} {n}" for g, n in line.grades.most_common()) if named else "")
    return sorted(lines.values(), key=lambda q: (not q.priced, -(q.quote_as_is or 0) * q.qty))


def summary(lines: list[QuoteLine], cash_factor: float, expected_units: int = 0) -> dict:
    """The lot's totals: units, lines, the quote As Is and Grade A (GST included), the cash equivalent, the average,
    and what couldn't be priced. `expected_units`: the units the file holds, when known, to check none was lost."""
    units = sum(q.qty for q in lines)
    priced = [q for q in lines if q.priced]
    as_is = sum((q.quote_as_is or 0) * q.qty for q in priced)
    grade_a = sum((q.quote_grade_a or 0) * q.qty for q in priced)
    priced_units = sum(q.qty for q in priced)
    their = [(p, n) for q in lines for p, n in q.their]
    guessed = [q for q in priced if q.guessed]
    unmatched = [q for q in lines if (q.spec or {}).get("status") == "mismatch"]
    return {"units": units, "lines": len(lines), "lines_not_priced": len(lines) - len(priced),
            "their_total": round(sum(p * n for p, n in their)), "their_units": sum(n for _, n in their),
            "units_not_priced": units - priced_units, "quote_as_is": round(as_is), "quote_grade_a": round(grade_a),
            "cash_as_is": round(as_is / cash_factor), "avg_as_is": round(as_is / priced_units) if priced_units else None,
            "units_fit": sum(q.fits for q in lines), "expected_units": expected_units,
            "lines_guessed": len(guessed), "units_guessed": sum(q.qty for q in guessed),
            "lines_spec_mismatch": len(unmatched), "units_spec_mismatch": sum(q.qty for q in unmatched),
            "units_match_file": not expected_units or expected_units == units}


def lot_ref(caption: str | None, file_name: str | None) -> str:
    """What the trader called the lot: the caption's first line, else the file's name."""
    text = ((caption or "").strip().splitlines() or [""])[0] or (file_name or "")
    return re.sub(r"\s+", " ", text)[:80]


def lakh(rupees: float | None) -> str:
    return f"{rupees / LAKH:,.2f} lakh" if rupees else ""


# DEC-093: a lot row's device type from its model's words, NJT's lot-quotation skill's lists (nj_lib.classify_type)
_DEVICE_WORDS = (
    ("laptop", ("chromebook", "macbook")),
    ("desktop", ("imac", "mac mini", "mac pro")),
    # DEC-220 (F3): desktop families a list doesn't call desktops, before the laptop lines (Vostro makes both)
    ("desktop", ("prodesk", "elitedesk", "veriton", "ideacentre", "pro 400 g", "pro 600 g", "pro 800 g",
                 "elite 600 g", "elite 800 g", "desktop pro", "280 g", "290 g", "z230", "z240", "precision t",
                 "precision tower", "vostro 32", "vostro 36", "vostro 38")),
    ("laptop", ("laptop", "notebook", "thinkpad", "latitude", "elitebook", "probook", "inspiron", "vostro",
                "ideapad", "zbook", "xps", "yoga", "carbon")),
    ("aio", ("aio", "all in one", "all-in-one")),
    ("desktop", ("desktop", "sff", "tower", "optiplex", "thinkcentre", "prodesk", "elitedesk", "workstation")),
)


_NOT_COMPUTERS = ("server", "switch", "printer", "projector", "access point", "router", "firewall", "scanner",
                  "monitor")
_COMPUTER_WORDS = re.compile(r"(?<![a-z])(laptop|desktop|notebook|aio|all in one|tower|workstation|chromebook|macbook|"
                             r"latitude|thinkpad|elitebook|probook|optiplex|thinkcentre|prodesk|elitedesk|vostro|inspiron)"
                             r"(?![a-z])")


def not_a_computer(*texts: str | None) -> bool:
    """DEC-221 (a list's "Server" rows read as laptops): the row's words name a server, a switch, a printer and the
    like, and no computer: a line a person prices, as a monitor is."""
    blob = " " + re.sub(r"\s+", " ", " ".join(t or "" for t in texts).lower()) + " "
    return (any(re.search(rf"(?<![a-z]){re.escape(w)}(?:s|es)?(?![a-z])", blob) for w in _NOT_COMPUTERS)
            and not _COMPUTER_WORDS.search(blob))


def device_from_words(*texts: str | None) -> str | None:
    """laptop, desktop or aio from a row's words (its brand, model, the sheet's name) as NJT's skill reads them;
    None when they don't tell (a monitor isn't a computer: None too)."""
    blob = " " + re.sub(r"\s+", " ", " ".join(t or "" for t in texts).lower()) + " "
    if "monitor" in blob:
        return None
    for device, words in _DEVICE_WORDS:
        if any(re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", blob) for w in words):
            return device
    return None


# DEC-092: a lot row's processor from its model, as NJT's own lot quotations work it out
FAMILY_BRAND = {"thinkpad": "lenovo", "latitude": "dell", "optiplex": "dell", "probook": "hp", "elitebook": "hp",
                "zbook": "hp"}
OTHER_FAMILIES = {"inspiron", "vostro", "precision", "xps", "ideapad", "thinkbook", "thinkcentre", "yoga", "pavilion",
                  "envy", "spectre", "omen", "victus", "chromebook", "travelmate", "aspire", "expertbook", "vivobook"}
_CPU_VALUE = re.compile(r"(?:(i[3579]|ryzen_[357])\s+)?(\d{1,2})(?:\s*/\s*(\d{1,2}))?")  # "i5 7/8": sold in both


def _model_text(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return re.sub(r"\bgen\s*(\d)", r"gen \1", text).strip()


def model_cpu(table: dict[str, str], brand: str | None, model: str | None) -> tuple[str | None, int] | None:
    """NJT's table (lots.model_cpu): the processor tier (or None) and generation for a model, or None; a model sold
    in two generations ("i5 7/8") takes the lower, as the skill does."""
    found = model_generations(table, brand, model)
    return (found[0], found[1]) if found else None


def model_generations(table: dict[str, str], brand: str | None, model: str | None) -> tuple[str | None, int, int, str] | None:
    """NJT's table: (tier or None, lowest generation, highest generation, the table's key) for a model, or None. A key
    matches as whole words; its family word ("thinkpad l490") may be left out when the brand is the family's and no
    other family is named ("Lenovo L490"), never otherwise ("Inspiron 5490" is not a "Latitude 5490")."""
    text = _model_text(f"{brand or ''} {model or ''}")
    if not text:
        return None
    families = set(FAMILY_BRAND) | OTHER_FAMILIES
    for key, value in (table or {}).items():
        k = _model_text(key)
        family, _, rest = k.partition(" ")
        found = re.search(rf"\b{re.escape(k)}\b", text) or (
            family in FAMILY_BRAND and rest and re.search(rf"\b{re.escape(rest)}\b", text)
            and re.search(rf"\b{FAMILY_BRAND[family]}\b", text)
            and not any(re.search(rf"\b{f}\b", text) for f in families - {family}))
        if found and (cpu := _CPU_VALUE.fullmatch(str(value).strip().lower())):
            low = int(cpu.group(2))
            return cpu.group(1), low, int(cpu.group(3) or low), key
    return None


def _nth(n: int) -> str:
    return f"{n}{'st' if n % 10 == 1 and n != 11 else 'nd' if n % 10 == 2 and n != 12 else 'rd' if n % 10 == 3 and n != 13 else 'th'}"


def generation_check(table: dict[str, str], brand: str | None, model: str | None, tier: str | None,
                     gen: int | None) -> dict | None:
    """DEC-120: a lot row's stated generation against NJT's model table, the "generation conflicts" NJT's skill has
    its user call out (it calls vendors' generation columns unreliable): a spec check result (specs.check's shape),
    a mismatch when the generation is outside the model's; None when the table doesn't know the model, no generation
    is stated, or the processor is an AMD one (the table's generations are Intel's)."""
    if not gen or (tier or "").startswith("ryzen"):
        return None
    if not (found := model_generations(table, brand, model)):
        return None
    _, low, high, key = found
    if low <= gen <= high:
        return {"status": "ok", "fields": [], "model": key, "source": "NJT's model table", "mismatches": []}
    gens = _nth(low) if low == high else f"{_nth(low)} or {_nth(high)}"
    return {"status": "mismatch", "fields": ["cpu_gen"], "model": key, "source": "",
            "mismatches": [f"NJT's model table: {gens} gen; the list says {_nth(gen)}"]}


# Phase 2: the lot's own facts, asked once with the list's holding reply, and what a trader says about the lot later
FACTS = ("gst", "location", "full_lot")  # asked in this order
_GST = re.compile(r"\b(cash|gst|bill|billing|tax\s*paid|taxpaid|tax|invoice)\b", re.I)  # a price "+ tax" (DEC-180)
_CASH = re.compile(r"\b(cash|without\s+gst|no\s+gst|bina\s+gst)\b", re.I)
_FULL = re.compile(r"\b(full\s*lot|whole\s*lot|complete\s*lot|pura\s*lot|poora\s*lot|one\s*shot|all\s+together)\b", re.I)
_PART = re.compile(r"\b(part|partial|partly|some\s+of|few\s+models|selected)\b", re.I)
_PLACE = re.compile(r"\b(location|located|godown|warehouse|material\s+(?:is\s+)?(?:in|at)|maal\s+\w+\s+(?:mein|me|par|pe)|"
                    r"pick\s*up\s+from|ready\s+(?:in|at))\b", re.I)
_AMOUNT = re.compile(r"(\d+(?:\.\d+)?)\s*(crores?|cr|lakhs?|laks?|lacs?|lkhs?|lks?|lk|l)\b", re.I)  # "12.5Lkhs" too (DEC-108)
_LOT_WORD = re.compile(r"\b(lot|lots)\b", re.I)


def stated(text: str) -> set[str]:
    """The lot facts a text already gives: GST terms, where the stock is, full lot or part."""
    found = set()
    if _GST.search(text):
        found.add("gst")
    if _PLACE.search(text):
        found.add("location")
    if _FULL.search(text) or _PART.search(text):
        found.add("full_lot")
    return found


def lot_amount(text: str) -> float | None:
    """A price for a whole lot as traders write it: "49 laks", "26L", "1.2 crore"; rupees, or None."""
    found = _AMOUNT.search(text or "")
    if not found:
        return None
    scale = 10_000_000 if found.group(2).lower().startswith("cr") else LAKH
    return float(found.group(1)) * scale


def buyer_offer(text: str) -> tuple[float, str | None] | None:
    """DEC-116: a buyer's offer for a lot as written on its Lots row: (rupees, terms). "10.5" or "10.5 lakh" is
    lakhs, "10,50,000" or "1050000" rupees, "1.1 cr" crores; "cash" or "GST" with it gives the terms ("cash", "gst"),
    else None (the trader's). None when it holds no amount a lot could have."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    terms = "cash" if _CASH.search(clean) else "gst" if _GST.search(clean) else None
    if (amount := lot_amount(clean)) is not None:
        return amount, terms
    if not (found := re.search(r"\d[\d,]*(?:\.\d+)?", clean)):
        return None
    n = float(found.group().replace(",", ""))
    return (n * LAKH, terms) if 0 < n < 1000 else (n, terms) if n >= LAKH else None


def about_lot(text: str) -> bool:
    """Words that tie a message to a lot when it names no device: a price in lakhs or crores, "lot", or one of the
    lot's facts (GST terms, where it is, full lot or part)."""
    return bool(lot_amount(text) or _LOT_WORD.search(text or "") or stated(text or ""))


def noted(lot: dict, text: str, at: str) -> dict:
    """The lot with what the trader just said: the latest message (short), their price for the lot when it names
    one, GST terms and full lot or part when it says so. Nothing is inferred beyond the words."""
    lot = dict(lot)
    clean = re.sub(r"\s+", " ", text or "").strip()
    lot["latest"] = f"{at[:16].replace('T', ' ')}: {clean[:200]}"
    lot["notes"] = (lot.get("notes") or 0) + 1
    if (amount := lot_amount(clean)) is not None:
        terms = "cash" if _CASH.search(clean) else "with GST" if _GST.search(clean) else ""
        lot["their_lot_price"] = round(amount)
        lot["their_ask_text"] = f"{amount / LAKH:g} lakh" + (f", {terms}" if terms else "")
    if _CASH.search(clean):
        lot["gst_terms"] = "cash"
    elif _GST.search(clean):
        lot["gst_terms"] = "with GST"
    if _FULL.search(clean) and not _PART.search(clean):
        lot["full_lot"] = "full lot only"
    elif _PART.search(clean):
        lot["full_lot"] = "part: see their message"
    return lot
