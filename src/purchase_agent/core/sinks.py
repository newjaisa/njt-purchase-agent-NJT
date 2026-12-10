"""Record writers: CSV and Google Sheets. Client-agnostic: the caller names the tabs and columns.

Google Sheets writes are idempotent. Rows are keyed by the first column (hidden), so a re-run updates
the same rows instead of adding new ones. Columns people edit (buyer_columns) come last; they are
written once, when the row is added, and never touched again.
"""

from __future__ import annotations

import csv
import functools
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

import gspread
from gspread.utils import rowcol_to_a1

from purchase_agent.core import capture


class SheetLayoutChanged(RuntimeError):
    """A tab's header row isn't the one this code writes; fix or clear the tab by hand."""


class Upserted(NamedTuple):
    updated: int
    added: int
    existing: set[str]  # the row keys the tab held before this write


def write_csv(path: Path, rows: list[dict], columns: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _cell(value):
    return "" if value is None else value


def _filled(row: Sequence[str]) -> bool:
    """A row someone or something wrote: an unticked checkbox reads as FALSE in every empty row of its column."""
    return any(v and v != "FALSE" for v in row)


def _plain(sheet_id: int, header_row: int, start: int, end: int) -> dict:
    """Columns start..end (0-based, end excluded) made plain below the header: Sheets copies the last column's values,
    format and checkboxes into columns added at a tab's end (26 Nov: the Traders tab's memory columns came out as
    unticked checkboxes, read as notes saying FALSE)."""
    return {"updateCells": {"range": {"sheetId": sheet_id, "startRowIndex": header_row, "startColumnIndex": start,
                                      "endColumnIndex": end},
                            "fields": "userEnteredValue,userEnteredFormat,dataValidation"}}


def _next_row(values: list[list[str]]) -> int:
    """The row after the last filled one (checkbox-only rows below it don't count)."""
    return max((n for n, row in enumerate(values, start=1) if _filled(row)), default=1) + 1


def _as_rows(values: list[list[str]], header_row: int = 1) -> list[dict]:
    """A tab's values as {header: value}, below its header row; rows nobody filled left out."""
    if len(values) < header_row:
        return []
    header = values[header_row - 1]
    return [dict(zip(header, row)) for row in values[header_row:] if _filled(row)]


def _sheet_call(fn):
    """A Google Sheets call in the data capture: which call and tab, how many rows, how long, whether it failed."""
    @functools.wraps(fn)
    def wrapped(self, *args, **kwargs):
        started = time.monotonic()
        tab = args[0] if args else kwargs.get("tab") or kwargs.get("tabs")
        try:
            out = fn(self, *args, **kwargs)
        except Exception as e:
            capture.api_call("sheets", fn.__name__, str(tab), started, error=f"{type(e).__name__}: {str(e)[:300]}")
            raise
        rows = len(args[1]) if len(args) > 1 and isinstance(args[1], list) else None
        capture.api_call("sheets", fn.__name__, str(tab), started, status="ok", request={"rows": rows})
        return out
    return wrapped


class GoogleSheet:
    """One spreadsheet. Each tab is looked up once and remembered (every lookup is a read against Sheets' quota); a
    caller that keeps this object between runs drops it after a failed read or write, so a tab someone renamed or
    deleted is looked up afresh. header_row: the row holding each tab's column names; rows above it hold a note
    saying what the tab is for (prepare writes it); rows below it hold the data."""

    def __init__(self, sheet_id: str, key_path: Path, header_row: int = 1, timeout: float | None = 15,
                 newest_first: Mapping[str, str] | None = None) -> None:
        client = gspread.service_account(filename=str(key_path))
        client.set_timeout(timeout)  # a call that stalls fails instead of holding the pass (26 Oct: one held it ~26 s)
        self.book = client.open_by_key(sheet_id)
        self.h = header_row
        # tabs whose new rows go on top, under the header, newest first; each with the column that dates a row
        self.newest = dict(newest_first or {})
        self._tabs: dict[str, gspread.Worksheet] = {}
        self._ensured: set[str] = set()
        self._locked: set[tuple[str, str]] = set()
        # the account this writes as (a service account's address): the one editor of a locked column
        self.email = getattr(getattr(client.http_client, "auth", None), "service_account_email", None)

    def _ws(self, tab: str) -> gspread.Worksheet:
        """The tab, looked up once; raises gspread.WorksheetNotFound."""
        if tab not in self._tabs:
            self._tabs[tab] = self.book.worksheet(tab)
        return self._tabs[tab]

    def _add(self, tab: str, rows: int, cols: int) -> gspread.Worksheet:
        self._tabs[tab] = self.book.add_worksheet(tab, rows=rows, cols=cols)
        return self._tabs[tab]

    @_sheet_call
    def rows(self, tab: str) -> list[dict]:
        """A tab's rows as {header: value} (values as the sheet shows them); [] when the tab doesn't exist."""
        try:
            return _as_rows(self._ws(tab).get_all_values(), self.h)
        except gspread.WorksheetNotFound:
            return []

    @_sheet_call
    def rows_of(self, tabs: Sequence[str]) -> dict[str, list[dict]]:
        """Several tabs' rows in one read. A tab that doesn't exist fails the whole read (gspread.exceptions.APIError):
        then each is read on its own, a missing one as []."""
        try:
            got = self.book.values_batch_get([f"'{t}'" for t in tabs]).get("valueRanges", [])
        except gspread.exceptions.APIError:
            return {t: self.rows(t) for t in tabs}
        return {t: _as_rows(r.get("values", []), self.h) for t, r in zip(tabs, got)}

    def ensure(self, tab: str, header: Sequence[str]) -> None:
        """A tab people maintain (no hidden key): created with its header if missing; columns it lacks are added
        at the end of its header. Nothing else in it is touched. Checked once per GoogleSheet."""
        if tab in self._ensured:
            return
        try:
            ws = self._ws(tab)
        except gspread.WorksheetNotFound:
            ws = self._add(tab, rows=100, cols=len(header))
        current = [c for c in ws.row_values(self.h)]
        if not any(current):
            ws.update([list(header)], f"A{self.h}")
        elif lacking := [c for c in header if c not in current]:
            if (grow := len(current) + len(lacking) - ws.col_count) > 0:
                old = ws.col_count
                ws.add_cols(grow)
                self.book.batch_update({"requests": [_plain(ws.id, self.h, old, old + grow)]})
            ws.update([lacking], rowcol_to_a1(self.h, len(current) + 1))
        self._ensured.add(tab)

    @_sheet_call
    def set_where(self, tab: str, column: str, match, values: dict) -> int:
        """In a tab people keep, set some cells of every row whose `column` value satisfies `match`. A value that is
        a function gets the cell's current value and returns the new one (to add to a note, not replace it).
        Returns how many rows matched."""
        ws = self._ws(tab)
        rows = ws.get_all_values()
        header = rows[self.h - 1]
        at = header.index(column)
        hits = [(n, row) for n, row in enumerate(rows[self.h:], start=self.h + 1) if len(row) > at and match(row[at])]
        updates = [{"range": rowcol_to_a1(n, header.index(k) + 1),
                    "values": [[v(row[header.index(k)] if header.index(k) < len(row) else "") if callable(v) else v]]}
                   for n, row in hits for k, v in values.items() if k in header]
        if updates:
            ws.batch_update(updates)
        return len(hits)

    @_sheet_call
    def set_each(self, tab: str, column: str, values: dict[str, dict], key=lambda v: v,
                 changed_only: bool = False) -> set[str]:
        """set_where for many rows in one read and one write: values maps a row's key (key of its `column` cell) to
        the cells to set on it. changed_only: only cells that don't already show the value. Returns the keys found."""
        ws = self._ws(tab)
        rows = ws.get_all_values()
        header = rows[self.h - 1]
        at = header.index(column)
        updates, found = [], set()
        for n, row in enumerate(rows[self.h:], start=self.h + 1):
            k = key(row[at]) if len(row) > at else None
            if k in values:
                found.add(k)
                updates += [{"range": rowcol_to_a1(n, header.index(c) + 1), "values": [[v]]}
                            for c, v in values[k].items() if c in header and not (
                                changed_only and (row[header.index(c)] if header.index(c) < len(row) else "") == _cell(v))]
        if updates:
            ws.batch_update(updates)
        return found

    @_sheet_call
    def append(self, tab: str, row: dict) -> None:
        """Add a row at the bottom of a tab people keep, under its header."""
        ws = self._ws(tab)
        values = ws.get_all_values()
        header, at = values[self.h - 1], max(_next_row(values), self.h + 1)  # not the API's append: checkbox-only rows would push it down
        if at > ws.row_count:
            ws.add_rows(at - ws.row_count)
        ws.update([[_cell(row.get(c)) for c in header]], f"A{at}", value_input_option="USER_ENTERED")

    def rename(self, old: str, new: str) -> bool:
        """A tab given a new name, its rows and people's ticks kept. False when there is no such tab, or the new
        name is taken."""
        try:
            ws = self.book.worksheet(old)
        except gspread.WorksheetNotFound:
            return False
        try:
            self.book.worksheet(new)
            return False
        except gspread.WorksheetNotFound:
            pass
        ws.update_title(new)
        self._tabs.pop(old, None)
        self._tabs[new] = ws
        return True

    def prepare(self, tabs: Sequence[tuple]) -> list[str]:
        """Set a spreadsheet up before anything is written: each (tab, header, keyed, checkbox columns, note[,
        dropdowns, column notes]) in this order, the note on the first row (merged across, italic) and the header on
        header_row, bold and frozen, the row key hidden on keyed tabs, checkboxes where people tick, dropdowns
        ({column: choices}) where they pick one, and a note on each header cell saying what the column holds ({column:
        text}). A tab whose header is still on row 1 (made before notes) gets rows inserted above it; columns a tab
        lacks are added at the end of its header. Tabs and rows already there are kept; an empty default tab
        ("Sheet1") is removed. Each tab's formatting goes in a batch of its own: one Google refuses is said in what it
        returns, and the other tabs still get theirs (9 Dec: a tab with frozen columns stopped every tab's since
        28 Nov). Returns what it did."""
        done, h = [], self.h
        for tab, header, keyed, ticks, note, *more in tabs:
            dropdowns, column_notes = (more + [{}, {}])[:2]
            requests = []
            try:
                ws = self._ws(tab)
            except gspread.WorksheetNotFound:
                ws = self._add(tab, rows=1000, cols=max(len(header), 1))
                done.append(f"added {tab}")
            values = ws.get_all_values()
            if h > 1 and values and values[0][: len(header)] == list(header):  # the header on row 1: notes above it
                self.book.batch_update({"requests": [{"insertDimension": {"range": {
                    "sheetId": ws.id, "dimension": "ROWS", "startIndex": 0, "endIndex": h - 1}, "inheritFromBefore": False}}]})
                done.append(f"{tab}: note row added above the header")
                values = ws.get_all_values()
            if len(values) < h or not any(values[h - 1]):
                ws.update([list(header)], f"A{h}")
                current = list(header)
            else:  # columns added since the tab was made go at the end of its header
                current = [c for c in values[h - 1]]
                while current and not current[-1]:
                    current.pop()
                if lacking := [c for c in header if c not in current]:
                    if (grow := len(current) + len(lacking) - ws.col_count) > 0:
                        old = ws.col_count
                        ws.add_cols(grow)
                        requests.append(_plain(ws.id, h, old, old + grow))  # before this tab's checkboxes are set
                    ws.update([lacking], rowcol_to_a1(h, len(current) + 1))
                    current += lacking
                    done.append(f"{tab}: added {', '.join(lacking)}")
            if keyed:
                ws.hide_columns(0, 1)
            if note and h > 1:  # in the first visible column: a keyed tab's column A is hidden
                first = 1 if keyed else 0
                ws.update([[note]], rowcol_to_a1(1, first + 1))
                end = max(len(header), first + 1)
                width = {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": first,
                         "endColumnIndex": end}
                # Google merges no cells across a frozen column's edge (a buyer froze the tab's first columns): then
                # the note stays in its cell and runs over the empty ones beside it
                across = first < ws.frozen_col_count < end
                requests += [*([] if across else [{"unmergeCells": {"range": width}},
                                                  {"mergeCells": {"range": width, "mergeType": "MERGE_ALL"}}]),
                             {"repeatCell": {"range": width, "cell": {"userEnteredFormat": {
                                 "textFormat": {"italic": True}, "wrapStrategy": "OVERFLOW_CELL" if across else "WRAP",
                                 "backgroundColor": {"red": 0.93, "green": 0.95, "blue": 0.97}}},
                                 "fields": "userEnteredFormat(textFormat,wrapStrategy,backgroundColor)"}}]
            requests += [
                {"updateSheetProperties": {"properties": {"sheetId": ws.id, "gridProperties": {"frozenRowCount": h}},
                                           "fields": "gridProperties.frozenRowCount"}},
                {"repeatCell": {"range": {"sheetId": ws.id, "startRowIndex": h - 1, "endRowIndex": h},
                                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                "fields": "userEnteredFormat.textFormat.bold"}},
                *({"setDataValidation": {
                    "range": {"sheetId": ws.id, "startRowIndex": h, "startColumnIndex": current.index(c),
                              "endColumnIndex": current.index(c) + 1},
                    "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}} for c in ticks if c in current),
                *({"setDataValidation": {
                    "range": {"sheetId": ws.id, "startRowIndex": h, "startColumnIndex": current.index(c),
                              "endColumnIndex": current.index(c) + 1},
                    "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": v} for v in choices]},
                             "showCustomUi": True, "strict": True}}} for c, choices in dropdowns.items() if c in current),
                *({"updateCells": {
                    "range": {"sheetId": ws.id, "startRowIndex": h - 1, "endRowIndex": h,
                              "startColumnIndex": current.index(c), "endColumnIndex": current.index(c) + 1},
                    "rows": [{"values": [{"note": text}]}], "fields": "note"}} for c, text in column_notes.items()
                  if c in current)]
            try:
                self.book.batch_update({"requests": requests})
            except gspread.exceptions.APIError as e:  # this tab only; the others go on
                done.append(f"{tab}: Google refused its formatting ({str(e)[:200]})")
        order, requests = {tab: n for n, (tab, *_) in enumerate(tabs)}, []
        for ws in self.book.worksheets():
            if ws.title in order:
                requests.append({"updateSheetProperties": {"properties": {"sheetId": ws.id, "index": order[ws.title]},
                                                           "fields": "index"}})
            elif ws.title == "Sheet1" and not any(ws.get_all_values()):
                requests.append({"deleteSheet": {"sheetId": ws.id}})
                done.append("removed the empty Sheet1")
        self.book.batch_update({"requests": requests})
        return done

    @_sheet_call
    def lock_column(self, tab: str, column: str, description: str) -> bool:
        """A column only this account (and the spreadsheet's owner, always) may edit: one protected range over the
        whole column, added once and found again by its description. False when the tab, the column or this
        account's address isn't there (nothing locked: this account must stay an editor)."""
        if (tab, column) in self._locked:
            return True
        if not self.email:
            return False
        try:
            ws = self._ws(tab)
        except gspread.WorksheetNotFound:
            return False
        header = ws.row_values(self.h)
        if column not in header:
            return False
        if not any(p.get("description") == description for p in self.book.list_protected_ranges(ws.id)):
            letter = rowcol_to_a1(1, header.index(column) + 1).rstrip("0123456789")
            ws.add_protected_range(f"{letter}:{letter}", editor_users_emails=[self.email], description=description)
        self._locked.add((tab, column))
        return True

    def checkbox(self, tab: str, column: str) -> None:
        """Make a column (below the header) a checkbox, so buyers tick rather than type."""
        ws = self._ws(tab)
        c = ws.row_values(self.h).index(column)
        self.book.batch_update({"requests": [{"setDataValidation": {
            "range": {"sheetId": ws.id, "startRowIndex": self.h, "startColumnIndex": c, "endColumnIndex": c + 1},
            "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}}]})

    @_sheet_call
    def move_rows(self, source: str, dest: str, keys: Sequence[str], columns: Sequence[str],
                  buyer_columns: Sequence[str] = ()) -> int:
        """Rows of one tab, found by their key (the first column), to another tab with the same columns (made if
        missing), buyers' columns as they are; then deleted from the first. How many moved."""
        try:
            ws = self._ws(source)
        except gspread.WorksheetNotFound:
            return 0
        values, h, wanted = ws.get_all_values(), self.h, {str(k) for k in keys}
        if len(values) < h:
            return 0
        header = values[h - 1]
        found = [dict(zip(header, row)) for row in values[h:] if row and row[0] in wanted]
        if not found:
            return 0
        self.upsert(dest, found, columns, buyer_columns)
        first = ws.col_values(1)  # read again just before deleting: a row added meanwhile shifts the others
        doomed = sorted((n for n, key in enumerate(first, start=1) if n > h and key in wanted), reverse=True)
        self.book.batch_update({"requests": [{"deleteDimension": {"range": {
            "sheetId": ws.id, "dimension": "ROWS", "startIndex": n - 1, "endIndex": n}}} for n in doomed]})
        return len(doomed)

    @_sheet_call
    def upsert(self, tab: str, rows: list[dict], columns: Sequence[str],
               buyer_columns: Sequence[str] = ()) -> Upserted:
        """Creates the tab and its header if missing. Two rows with one key would overwrite each other,
        so that stops the write."""
        header = [*columns, *buyer_columns]
        try:
            ws = self._ws(tab)
        except gspread.WorksheetNotFound:
            ws = self._add(tab, rows=max(100, len(rows) + 1), cols=len(header))
        values, h = ws.get_all_values(), self.h
        if len(values) < h or not any(values[h - 1]):
            ws.update([header], f"A{h}")
            ws.hide_columns(0, 1)  # the row key
            values = [*(values + [[]] * h)[: h - 1], header]  # a note above stays where it is
        elif values[h - 1][: len(header)] != header:
            current = [c for c in values[h - 1] if c]
            if current != header[: len(current)]:
                raise SheetLayoutChanged(f"tab {tab!r}: the header row differs from the expected columns")
            if len(header) > ws.col_count:  # columns added since the tab was made: extend its header
                ws.add_cols(len(header) - ws.col_count)
            ws.update([header[len(current):]], rowcol_to_a1(h, len(current) + 1))
            values[h - 1] = header

        at = {}
        for n, existing in enumerate(values[h:], start=h + 1):
            if existing and existing[0]:
                at.setdefault(existing[0], n)
        keys = [str(_cell(row.get(columns[0]))) for row in rows]
        if len(set(keys)) != len(keys):
            raise ValueError(f"tab {tab!r}: duplicate row keys in one write")
        updates, new = [], []
        for row in rows:
            cells = [_cell(row.get(c)) for c in columns]
            if (n := at.get(str(cells[0]))) is not None:  # agent columns only: buyer edits survive
                updates.append({"range": f"A{n}:{rowcol_to_a1(n, len(columns))}", "values": [cells]})
            else:
                new.append(cells + [_cell(row.get(c)) for c in buyer_columns])
        if updates:
            ws.batch_update(updates)
        when = self.newest.get(tab)
        if new and when in header and any(row and row[0] for row in values[h:]):
            self._on_top(ws, sorted(new, key=lambda cells: str(cells[header.index(when)]))[::-1])
        elif new:  # written below the last row; the API's own append can overwrite the header
            if when in header:  # a tab with no rows yet: newest first all the same
                new = sorted(new, key=lambda cells: str(cells[header.index(when)]))[::-1]
            start = _next_row(values)
            if (end := start + len(new) - 1) > ws.row_count:
                ws.add_rows(end - ws.row_count)
            ws.update(new, f"A{start}")
        return Upserted(len(updates), len(new), set(at))

    def _on_top(self, ws: gspread.Worksheet, rows: list[list]) -> None:
        """Rows put right under the header (10 Dec: buyers read newest first): as many empty rows inserted there,
        their look plain (Sheets would copy the row below's: a colour a buyer gave it), then written. Tick boxes stay:
        a column's rule covers rows inserted inside it."""
        span = {"sheetId": ws.id, "startIndex": self.h, "endIndex": self.h + len(rows)}
        self.book.batch_update({"requests": [
            {"insertDimension": {"range": {**span, "dimension": "ROWS"}, "inheritFromBefore": False}},
            {"repeatCell": {"range": {"sheetId": ws.id, "startRowIndex": self.h, "endRowIndex": self.h + len(rows)},
                            "cell": {}, "fields": "userEnteredFormat"}}]})
        ws._properties["gridProperties"]["rowCount"] += len(rows)  # kept true: add_rows resizes from it
        ws.update(rows, f"A{self.h + 1}")

    @_sheet_call
    def newest_on_top(self, tab: str) -> bool:
        """A tab of self.newest whose rows run oldest first, turned round once, in one request: a numbered column added
        at its end, its rows sorted on it from the highest, the column removed. Whole rows move, buyers' ticks and
        notes with them; rows keep their order of arrival, the last on top. False when already newest first (its first
        row's date after its last's), or the tab is missing or short. Nothing may write to the tab meanwhile."""
        try:
            ws = self._ws(tab)
        except gspread.WorksheetNotFound:
            return False
        values, h = ws.get_all_values(), self.h
        if len(values) <= h + 1 or self.newest.get(tab) not in values[h - 1]:
            return False
        at = values[h - 1].index(self.newest[tab])
        keyed = [n for n, row in enumerate(values[h:], start=h) if row and row[0]]  # 0-based rows with a row key
        if len(keyed) < 2 or not (values[keyed[0]][at] < values[keyed[-1]][at]):
            return False
        end, cols = keyed[-1] + 1, ws.col_count  # empty rows below the last keyed one stay below
        number = {"sheetId": ws.id, "startRowIndex": h, "endRowIndex": end, "startColumnIndex": cols,
                  "endColumnIndex": cols + 1}
        self.book.batch_update({"requests": [
            {"appendDimension": {"sheetId": ws.id, "dimension": "COLUMNS", "length": 1}},
            {"updateCells": {"range": number, "fields": "userEnteredValue", "rows": [
                {"values": [{"userEnteredValue": {"numberValue": n}}]} for n in range(1, end - h + 1)]}},
            {"sortRange": {"range": {"sheetId": ws.id, "startRowIndex": h, "endRowIndex": end, "startColumnIndex": 0,
                                     "endColumnIndex": cols + 1},
                           "sortSpecs": [{"dimensionIndex": cols, "sortOrder": "DESCENDING"}]}},
            {"deleteDimension": {"range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": cols,
                                           "endIndex": cols + 1}}}]})
        return True
