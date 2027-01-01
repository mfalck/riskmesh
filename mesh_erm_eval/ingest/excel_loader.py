"""
Reads workbooks and CSV files into a Dataset. Each row with something in it is accepted or put in quarantine; a sheet
that is not recognised goes there whole. What was understood (which column is what, merged cells, rows above the
heading, columns nothing was read from) is kept in the sheet's report.
"""

import csv
import hashlib
import io
import re
import zipfile
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

from riskmesh.domain import xlsx
from riskmesh.domain.errors import ValidationError

from ..contracts import KINDS, Dataset, Quarantined, Scope, ScopeError, SheetReport, Source, key
from . import values
from .schema import SCHEMAS, TENANT, Mapping, bare, kind_of, match

MAX_BYTES = 50_000_000
MAX_MERGED = 200_000          # cells in merged ranges: openpyxl makes an object of each
TEXTS = ("name", "text")      # what a merged cell may be repeated for; an amount would be counted again


class Options(NamedTuple):
    """How a file is to be read where the file itself does not say."""
    currency: str = "DKK"                     # the reporting currency
    assume_currency: bool = False             # an amount without a currency is in the reporting currency
    rates: Optional[Dict[str, float]] = None  # currency -> its price in the reporting currency
    decimal: Optional[str] = None
    day_first: Optional[bool] = None
    mapping: Optional[Mapping] = None

    def as_dict(self) -> Dict[str, Any]:
        return {**self._asdict(), "rates": dict(self.rates or {}), "mapping": dict(self.mapping or {})}


class Cell(NamedTuple):
    value: Any
    format: Optional[str] = None
    merged: bool = False


class Sheet(NamedTuple):
    name: str
    rows: List[List[Cell]]
    notes: List[str]


def _merged_area(content: bytes) -> None:
    """Refuses a workbook whose merged cells would fill the memory when it is opened."""
    area = 0
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        for part in z.infolist():
            if not part.filename.lower().lstrip("/").startswith(xlsx.SHEETS):
                continue
            text = z.read(part)
            refs = re.findall(rb"mergeCell\s[^>]*?ref\s*=\s*[\"']\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?(\d+))?[\"']", text)
            if len(refs) != len(re.findall(rb"<(?:[\w.-]+:)?mergeCell[\s/>]", text)):
                raise ValidationError("the merged cells of the workbook cannot be read")
            for c1, r1, c2, r2 in refs:
                a, b = (_column(c) for c in (c1, c2 or c1))
                area += (abs(b - a) + 1) * (abs(int(r2 or r1) - int(r1)) + 1)
    if area > MAX_MERGED:
        raise ValidationError(f"the workbook merges {area:,} cells (at most {MAX_MERGED:,})")


def _column(letters: bytes) -> int:
    n = 0
    for c in letters:
        n = n * 26 + c - 64
    return n


def _workbook(content: bytes) -> List[Sheet]:
    from openpyxl import load_workbook
    try:
        xlsx.open_workbook(content).close()       # its size and parts, before all of it is read into memory
        _merged_area(content)
        wb = load_workbook(io.BytesIO(content), data_only=True)
    except ValidationError:
        raise
    except Exception as e:
        raise ValidationError(str(e)) from e
    out = []
    for ws in wb.worksheets:
        if ws.max_row > xlsx.MAX_ROWS or ws.max_column > xlsx.MAX_COLUMNS:
            raise ValidationError(f"the sheet '{ws.title}' is larger than {xlsx.MAX_ROWS:,} rows and "
                                  f"{xlsx.MAX_COLUMNS} columns (delete empty rows and columns with formatting)")
        grid = [[Cell(c.value, getattr(c, "number_format", None)) for c in row] for row in ws.iter_rows()]
        notes = []
        for m in ws.merged_cells.ranges:
            top = grid[m.min_row - 1][m.min_col - 1]
            for r in range(m.min_row - 1, m.max_row):
                for c in range(m.min_col - 1, m.max_col):
                    # sideways it stays in its first column; downwards it holds for every row
                    if c == m.min_col - 1:
                        grid[r][c] = Cell(top.value, top.format, m.max_row > m.min_row)
        if ws.merged_cells.ranges:
            notes.append(f"{len(ws.merged_cells.ranges)} merged ranges: a name or text holds for every row it covers")
        hidden = sum(1 for d in ws.row_dimensions.values() if d.hidden)
        if hidden or ws.sheet_state != "visible":
            notes.append("hidden rows or a hidden sheet are read like the others")
        out.append(Sheet(ws.title, grid, notes))
    wb.close()
    return out


def _csv(content: bytes, name: str) -> List[Sheet]:
    notes = []
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")
        notes.append("not UTF-8: read as Windows-1252")
    if "\x00" in text:
        raise ValidationError("not a CSV file")
    first = next((line for line in text.splitlines() if line.strip()), "")
    sign = max(";\t,", key=lambda s: (first.count(s), s == ";"))
    try:
        grid = [[Cell(v if v.strip() else None) for v in row]
                for row in csv.reader(io.StringIO(text), delimiter=sign, strict=True)]
    except csv.Error as e:
        raise ValidationError(f"the CSV file cannot be read: {e}") from e
    if len(grid) > xlsx.MAX_ROWS:
        raise ValidationError(f"more than {xlsx.MAX_ROWS:,} rows")
    return [Sheet(Path(name).stem, grid, notes)]


def _money(cell: Cell, stated: Optional[str], heading: str, o: Options) -> Tuple[Optional[Tuple[float, float, str]], Optional[str]]:
    """((reporting amount, amount as written, its currency), why not)."""
    kroner = stated if stated in values.KRONER else o.currency if o.currency in values.KRONER else None
    n, written, why = values.amount(cell.value, o.decimal, kroner)
    if n is None:
        return None, why
    inside = " ".join(re.findall(r"\(([^)]*)\)|\[([^\]]*)\]", heading)[0]) if re.search(r"[(\[]", heading) else ""
    times, in_heading, why = values.unit(inside, kroner)
    if why:
        return None, f"the heading '{heading}': {why}"
    said = {c for c in (stated, written, in_heading, values.format_currency(cell.format, kroner)) if c}
    if len(said) > 1:
        return None, "two currencies for one amount: " + ", ".join(sorted(said))
    if not said and not o.assume_currency:
        return None, f"no currency (add a column, or say --assume-currency if all such amounts are {o.currency})"
    currency = next(iter(said), o.currency)
    n *= times
    rate = 1.0 if currency == o.currency else (o.rates or {}).get(currency)
    if rate is None:
        return None, f"no rate from {currency} to {o.currency} (--rate {currency}=...)"
    return (n * rate, n, currency), None


class _Reader:
    """One sheet's rows into records."""

    def __init__(self, kind: str, headings: List[str], columns: Dict[str, int], source: Tuple[str, str, str],
                 o: Options, as_of: date) -> None:
        self.kind, self.headings, self.columns, self.o, self.as_of = kind, headings, columns, o, as_of
        self.file, self.sha, self.sheet = source

    def read(self, row: List[Cell], number: int) -> Tuple[Optional[Any], List[Quarantined]]:
        bad: List[Quarantined] = []
        got: Dict[str, Any] = {}

        def refuse(name: str, value: Any, reason: str) -> None:
            at = self.columns.get(name)
            bad.append(Quarantined(self.file, self.sheet, number, self.headings[at] if at is not None else name,
                                   "" if value is None else values.shown(value), reason))

        cells = {f: row[i] if i < len(row) else Cell(None) for f, i in self.columns.items()}
        stated: Optional[str] = None
        if (c := cells.get("currency")) and c.value is not None:
            _, stated, why = values.unit(str(c.value), self.o.currency if self.o.currency in values.KRONER else None)
            if why or not stated:
                refuse("currency", c.value, why or "not a currency")
                return None, bad
        # what a rating's figures are depends on what is rated, so that is read first
        for name, column in sorted(SCHEMAS[self.kind].items(), key=lambda x: x[1].kind != "choice"):
            if name == "currency":
                continue
            cell = cells.get(name, Cell(None))
            v = cell.value
            if v is None or (isinstance(v, str) and not v.strip()):
                if column.required:
                    refuse(name, None, "missing" if name in self.columns else "the column is missing")
                continue
            if isinstance(v, str) and re.fullmatch(r"#[A-Z/0!?]+[!?A]?", v.strip()):
                refuse(name, v, "an error in the spreadsheet")
                continue
            if cell.merged and column.kind not in (*TEXTS, "choice", "date", "yes_no", "list"):
                refuse(name, v, "one figure merged over several rows: it is not known how it is divided")
                continue
            value, why = self._value(name, column.kind, column.choices, cell, stated, got)
            if why:
                refuse(name, v, why)
            else:
                got[name] = value
        if not bad:
            for name, reason in self._rules(got):
                refuse(name, cells[name].value if name in cells else None, reason)
        if bad:
            return None, bad
        return KINDS[self.kind](**got, source=Source(self.file, self.sha, self.sheet, number)), []

    def _value(self, name: str, kind: str, choices: Optional[Dict[str, str]], cell: Cell, stated: Optional[str],
               got: Dict[str, Any]) -> Tuple[Any, Optional[str]]:
        v, o = cell.value, self.o
        if kind in TEXTS:
            return " ".join(str(values.key_word(v) if isinstance(v, float) else v).split()) if kind == "name" else str(v).strip(), None
        if kind == "date":
            return values.day(v, o.day_first)
        if kind == "yes_no":
            return values.yes_no(v)
        if kind == "chance":
            return values.chance(v, o.decimal)
        if kind == "list":
            return values.listed(v), None
        if kind == "choice":
            return values.choice(v, choices or {})
        if kind == "number" or (self.kind == "ratings" and got.get("measure") != "loss"):
            return values.number(v, o.decimal)
        money, why = _money(cell, stated, self.headings[self.columns[name]], o)
        if money is None:
            return None, why
        if self.kind == "losses":
            got["original_amount"], got["original_currency"] = money[1], money[2]
        return money[0], None

    def _rules(self, r: Dict[str, Any]) -> Iterable[Tuple[str, str]]:
        """What the row must keep as a whole."""
        if self.kind == "losses":
            if r["amount"] < 0:
                yield "amount", "negative: a recovery is not a loss, and must not be netted here"
            if r["occurred_on"] > self.as_of:
                yield "occurred_on", f"after the day the data are seen from ({self.as_of})"
        if self.kind == "ratings":
            low, likely, high = r.get("low"), r["likely"], r.get("high")
            if r["measure"] == "score":
                if any(x is not None and not 1 <= x <= 5 for x in (low, likely, high)):
                    yield "likely", "a score must be from 1 to 5"
                elif (low is not None and low > likely) or (high is not None and high < likely):
                    yield "likely", "must be low <= likely <= high"
            elif low is None or high is None:
                yield "low" if low is None else "high", "an estimate needs a low and a high value, not only one figure"
            elif not 0 < low <= likely < high:
                yield "likely", "must be 0 < low <= likely < high"
            if r.get("rated_on") and r["rated_on"] > self.as_of:
                yield "rated_on", f"after the day the data are seen from ({self.as_of})"
        if self.kind == "calibration" and not r["low"] < r["likely"] < r["high"]:
            yield "likely", "must be low < likely < high"
        if self.kind == "coverage" and r["start"] > r["end"]:
            yield "end", "before the start"
        if self.kind == "links" and key(r["from_id"]) == key(r["to_id"]):
            yield "to_id", "linked to itself"
        if self.kind == "correlations":
            if not -1 < r["coefficient"] < 1:
                yield "coefficient", "must be between -1 and 1"
            if key(r["risk_a"]) == key(r["risk_b"]):
                yield "risk_b", "the same risk twice"


# what makes two rows of a kind the same thing said twice
ONCE: Dict[str, Sequence[str]] = {
    "losses": ("id",), "ratings": ("risk", "expert", "measure"), "calibration": ("expert", "question"),
    "findings": ("id",), "risks": ("id",), "links": ("from_id", "to_id"), "correlations": ("risk_a", "risk_b"),
    "overrides": ("rule", "subject"),
}


def _same(kind: str, record: Any) -> Optional[Tuple[str, ...]]:
    parts = [getattr(record, f) for f in ONCE.get(kind, ())]
    if not parts or parts[0] is None:
        return None
    names = [key(p) for p in parts]
    return (kind, *(sorted(names) if kind == "correlations" else names))


def load(files: Sequence[Tuple[str, bytes]], scope: Scope, as_of: date, options: Optional[Options] = None) -> Dataset:
    """Reads (name, content) of each file. Raises ScopeError if a row names another tenant."""
    o = options or Options()
    if o.currency not in values.CURRENCIES:
        raise ValidationError(f"{o.currency!r} is not a known currency: {', '.join(sorted(values.CURRENCIES))}.")
    data = Dataset(scope, as_of, o.currency, {"options": o.as_dict()})
    seen: Dict[Tuple[str, ...], str] = {}
    shas: Set[str] = set()
    names: Set[str] = set()
    for name, content in files:
        sha = hashlib.sha256(content).hexdigest()
        if sha in shas:
            raise ValidationError(f"{name} is the same file as one already given: it would count twice.")
        if key(name) in names:
            raise ValidationError(f"Two files are called {name}: rename one, so that a row can be found again.")
        shas.add(sha)
        names.add(key(name))
        if len(content) > MAX_BYTES:
            raise ValidationError(f"{name}: larger than {MAX_BYTES // 1_000_000} MB.")
        data.files.append({"file": name, "sha256": sha, "bytes": len(content)})
        try:
            sheets = _workbook(content) if name.lower().endswith((".xlsx", ".xlsm")) else _csv(content, name)
        except ValidationError as e:
            raise ValidationError(f"{name}: {e}") from e
        for sheet in sheets:
            _read_sheet(data, name, sha, sheet, o, seen)
    data.check()
    return data


def _read_sheet(data: Dataset, file: str, sha: str, sheet: Sheet, o: Options, seen: Dict[Tuple[str, ...], str]) -> None:
    grid = sheet.rows
    filled = [i for i, row in enumerate(grid) if any(c.value is not None and str(c.value).strip() for c in row)]
    report = SheetReport(file, sheet.name, None, notes=list(sheet.notes))
    data.sheets.append(report)
    if not filled:
        report.notes.append("empty")
        return
    kind, at, problems = kind_of(sheet.name, [[c.value for c in row] for row in grid[:20]], o.mapping or {})
    headings = ["" if c.value is None else str(c.value).strip() for c in grid[at]]
    columns: Dict[str, int] = {}
    if kind and not problems:
        columns, problems = match(headings, kind, o.mapping or {})
    if problems or not kind:
        report.read = report.quarantined = len(filled)
        for i in filled:
            text = " | ".join(values.shown(c.value) for c in grid[i] if c.value is not None)
            data.quarantine.append(Quarantined(file, sheet.name, i + 1, "", values.shown(text), "; ".join(problems)))
        report.notes.append("the whole sheet is in quarantine: " + "; ".join(problems))
        return
    report.kind = kind
    report.columns = {f: headings[i] for f, i in columns.items()}
    used = set(columns.values())
    tenant = next((i for i, h in enumerate(headings) if bare(h) in TENANT), None)
    report.unused = [h for i, h in enumerate(headings) if h and i not in used and i != tenant]
    above = [i + 1 for i in filled if i < at]
    if above:
        report.notes.append(f"above the heading, not data: row {', '.join(map(str, above))}")
    reader = _Reader(kind, headings, columns, (file, sha, sheet.name), o, data.as_of)
    for i in (i for i in filled if i > at):
        report.read += 1
        if tenant is not None:
            stated = grid[i][tenant].value if tenant < len(grid[i]) else None
            if stated is None:
                report.quarantined += 1
                data.quarantine.append(Quarantined(file, sheet.name, i + 1, headings[tenant], "", "no tenant stated"))
                continue
            if values.key_word(stated) != data.scope.tenant_id:
                raise ScopeError(f"{file}, {sheet.name}, row {i + 1} belongs to the tenant {values.shown(stated)!r}, not "
                                 f"{data.scope.tenant_id!r}. Nothing was stored.")
        record, bad = reader.read(grid[i], i + 1)
        same = _same(kind, record) if record is not None else None
        if same and same in seen:
            name = ONCE[kind][0]
            bad = [Quarantined(file, sheet.name, i + 1, report.columns.get(name, name), values.shown(getattr(record, name)),
                               f"already said in {seen[same]}: it is not known which one holds")]
            record = None
        if record is None:
            report.quarantined += 1
            data.quarantine.extend(bad)
            continue
        if same:
            seen[same] = f"{file}, {sheet.name}, row {i + 1}"
        report.accepted += 1
        data.records[kind].append(record)
