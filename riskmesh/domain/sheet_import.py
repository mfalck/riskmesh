"""
Reading an organisation's own risk assessment sheet as it is (docs/SHEET_IMPORT.md).

Most organisations keep their risks in a workbook of their own: a row per risk, with a department, an
owner and either 1-5 levels for likelihood and consequence or three-point estimates. This finds the
header row and the columns (English and Danish headers are recognised, and any column can be named
by hand), reads every row and says what each one is:

- "score": likelihood and consequence levels 1-5, assessed with the ISO 27005 method on the
  organisation's scoring scale, which the person importing must confirm;
- "three_point": min, likely and max for the events per year and the loss of one event, assessed
  with the FAIR method (the events per year as the loss event frequency);
- "draft": only a combined score (e.g. "12") or a colour. It does not say what the likelihood and the
  consequence were, so it is never converted; such rows are listed to be assessed and not imported;
- "error": a row that cannot be used, with every reason.

Nothing here touches the stored data; services/sheet_import.py matches the rows with units, owners
and existing risks and stores them.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import xlsx
from .errors import ValidationError

FIELDS = ("key", "name", "unit", "owner", "description", "category", "likelihood", "consequence",
          "residual_likelihood", "residual_consequence", "freq_min", "freq_likely", "freq_max",
          "impact_min", "impact_likely", "impact_max", "score", "colour", "rationale")
LEVELS = ("likelihood", "consequence", "residual_likelihood", "residual_consequence")
THREE_POINT = ("freq_min", "freq_likely", "freq_max", "impact_min", "impact_likely", "impact_max")
LABELS = {
    "key": "ID in the sheet", "name": "Risk", "unit": "Department (number or name)", "owner": "Owner",
    "description": "Description", "category": "Category", "likelihood": "Likelihood (1-5)",
    "consequence": "Consequence (1-5)", "residual_likelihood": "Likelihood after controls (1-5)",
    "residual_consequence": "Consequence after controls (1-5)", "freq_min": "Events per year, min",
    "freq_likely": "Events per year, likely", "freq_max": "Events per year, max",
    "impact_min": "Loss of one event, min", "impact_likely": "Loss of one event, likely",
    "impact_max": "Loss of one event, max", "score": "Combined score (not converted)",
    "colour": "Colour (not converted)", "rationale": "Rationale",
}
# headers that are recognised, compared without case, spaces and punctuation; the first match wins
HEADERS: Dict[str, Tuple[str, ...]] = {
    "key": ("risk id", "id", "ref", "reference", "risk no", "risk number", "risiko id", "risikonr", "risiko nr",
            "nr", "nummer", "lobenummer", "løbenummer"),
    "name": ("risk", "risk name", "name", "title", "scenario", "risiko", "risikonavn", "navn", "titel",
             "risikobeskrivelse kort"),
    "unit": ("department", "unit", "business unit", "organisation", "organization", "afdeling", "enhed",
             "organisationsenhed", "område", "omrade", "kontor"),
    "owner": ("owner", "risk owner", "responsible", "ejer", "risikoejer", "ansvarlig"),
    "description": ("description", "beskrivelse", "risikobeskrivelse"),
    "category": ("category", "risk category", "risk type", "type", "kategori", "risikotype", "risikokategori"),
    "likelihood": ("likelihood", "probability", "likelihood 1 5", "probability 1 5", "sandsynlighed",
                   "sandsynlighed 1 5", "inherent likelihood", "brutto sandsynlighed"),
    "consequence": ("consequence", "impact", "consequence 1 5", "impact 1 5", "konsekvens", "konsekvens 1 5",
                    "inherent consequence", "inherent impact", "brutto konsekvens"),
    "residual_likelihood": ("residual likelihood", "likelihood after controls", "residual probability",
                            "restsandsynlighed", "rest sandsynlighed", "netto sandsynlighed",
                            "sandsynlighed efter kontroller", "sandsynlighed efter tiltag"),
    "residual_consequence": ("residual consequence", "residual impact", "consequence after controls",
                             "impact after controls", "restkonsekvens", "rest konsekvens", "netto konsekvens",
                             "konsekvens efter kontroller", "konsekvens efter tiltag"),
    "freq_min": ("frequency min", "events per year min", "occ min", "freq min", "lef min", "hyppighed min"),
    "freq_likely": ("frequency likely", "frequency most likely", "events per year likely", "occ likely",
                    "freq likely", "lef likely", "lef most likely", "hyppighed sandsynlig", "hyppighed mest sandsynlig"),
    "freq_max": ("frequency max", "events per year max", "occ max", "freq max", "lef max", "hyppighed max", "hyppighed maks"),
    "impact_min": ("impact min", "loss min", "consequence min", "tab min"),
    "impact_likely": ("impact likely", "impact most likely", "loss likely", "loss most likely",
                      "consequence likely", "tab sandsynligt", "tab mest sandsynligt"),
    "impact_max": ("impact max", "loss max", "consequence max", "tab max", "tab maks"),
    "score": ("score", "risk score", "risk level", "total score", "risikoscore", "samlet score", "risikoniveau",
              "risikotal"),
    "colour": ("colour", "color", "rag", "rag status", "farve", "status farve", "trafiklys"),
    "rationale": ("rationale", "comment", "comments", "assumptions", "begrundelse", "kommentar", "kommentarer",
                  "bemærkninger", "bemaerkninger", "forudsætninger"),
}
MAX_HEADER_ROW = 30
MAX_ROWS = 5_000
TEXT_LIMITS = {"key": 100, "name": 200, "unit": 200, "owner": 200, "description": 4_000, "category": 100,
               "rationale": 2_000}


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9æøå]+", " ", str(text or "").lower()).strip()


@dataclass
class SheetRow:
    number: int                       # the row's number in the sheet, as Excel shows it
    values: Dict[str, Any]
    kind: str = "error"               # score | three_point | draft | error
    problems: List[str] = field(default_factory=list)


@dataclass
class ReadSheet:
    sheet: str
    header_row: int
    columns: Dict[str, str]           # field -> the header it was read from
    headers: List[str]                # every header in the row, for choosing columns by hand
    rows: List[SheetRow] = field(default_factory=list)


def find_columns(header: Sequence[Any], mapping: Optional[Dict[str, str]] = None) -> Dict[str, int]:
    """{field: column index}. A mapping names the header of a field and replaces the recognised ones;
    an empty header in it leaves the field out."""
    index: Dict[str, int] = {}
    for i, h in enumerate(header):
        k = _key(h)
        if k and k not in index:
            index[k] = i
    found: Dict[str, int] = {}
    taken: set = set()
    for f in FIELDS:
        if mapping is not None and f in mapping:
            wanted = [_key(mapping[f])] if mapping[f] else []
        else:
            wanted = [_key(h) for h in HEADERS[f]]
        for w in wanted:
            if w in index and (index[w] not in taken or (mapping and f in mapping)):
                found[f] = index[w]
                taken.add(index[w])
                break
    return found


def check_mapping(mapping: Optional[Dict[str, str]]) -> Dict[str, str]:
    mapping = dict(mapping or {})
    unknown = set(mapping) - set(FIELDS)
    if unknown:
        raise ValidationError(f"Unknown field(s) {', '.join(sorted(unknown))}; use {', '.join(FIELDS)}.")
    for f, h in mapping.items():
        if h is not None and not isinstance(h, str):
            raise ValidationError(f"The header for {f} must be text.")
    return {f: (h or "").strip() for f, h in mapping.items()}


def _usable(cols: Dict[str, int]) -> bool:
    estimate = (("likelihood" in cols and "consequence" in cols) or all(f in cols for f in THREE_POINT)
                or "score" in cols or "colour" in cols)
    return "name" in cols and estimate


def read(content: bytes, sheet: Optional[str] = None, mapping: Optional[Dict[str, str]] = None) -> ReadSheet:
    """Finds the header row (in the named sheet, or the sheet with the most rows) and reads every row."""
    mapping = check_mapping(mapping)
    try:
        wb = xlsx.open_workbook(content)
    except ValueError as e:
        raise ValidationError(f"The workbook could not be used: {e}") from e
    if sheet and sheet not in wb.sheetnames:
        raise ValidationError(f"There is no sheet called {sheet!r}; the workbook has {', '.join(wb.sheetnames)}.")
    found: List[ReadSheet] = []
    try:
        for name in [sheet] if sheet else list(wb.sheetnames):
            rows = xlsx.rows(wb[name])
            for number, header in enumerate(rows, start=1):
                if number > MAX_HEADER_ROW:
                    break
                cols = find_columns(header, mapping)
                if _usable(cols):
                    found.append(_read_rows(name, number, header, cols, rows))
                    break
    except ValueError as e:
        raise ValidationError(f"The workbook could not be used: {e}") from e
    if not found:
        raise ValidationError(
            "No sheet has a header row with the risk's name and an estimate: likelihood and consequence 1-5, "
            "min, likely and max for the events per year and the loss of one event, or a score or colour. "
            "Choose the columns by hand" + ("" if sheet else ", or name the sheet") + ".")
    return max(found, key=lambda s: len(s.rows))


def _text(value: Any, f: str) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text[:TEXT_LIMITS.get(f, 200)] or None


def level(value: Any) -> Optional[int]:
    """1-5 from 3, 3.0, "3" or "3 - Moderate"; None if empty; ValueError otherwise."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, (int, float)):
        if float(value).is_integer() and 1 <= value <= 5:
            return int(value)
        raise ValueError
    m = re.match(r"^\s*([1-5])(?:[.,]0+)?(?:\s*[-–:.)]\s*.*|\s+\D.*)?\s*$", str(value))
    if not m:
        raise ValueError
    return int(m.group(1))


def number(value: Any) -> Optional[float]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[\s ]|kr\.?|dkk|eur|usd", "", str(value).lower())
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", text):       # 1.000.000,50 (Danish)
        text = text.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):     # 1,000,000.50
        text = text.replace(",", "")
    elif re.fullmatch(r"-?\d+,\d+", text):                       # 0,5
        text = text.replace(",", ".")
    if text.endswith("%"):
        return float(text[:-1]) / 100
    return float(text)


def _read_rows(name: str, header_row: int, header: Sequence[Any], cols: Dict[str, int], rows: Any) -> ReadSheet:
    out = ReadSheet(sheet=name, header_row=header_row,
                    columns={f: str(header[i]).strip() for f, i in cols.items()},
                    headers=[str(h).strip() for h in header if h is not None and str(h).strip()])
    for number_, raw in enumerate(rows, start=header_row + 1):
        if all(c is None or (isinstance(c, str) and not c.strip()) for c in raw):
            continue
        if len(out.rows) >= MAX_ROWS:
            raise ValidationError(f"The sheet has more than {MAX_ROWS:,} rows.")
        out.rows.append(classify(number_, {f: raw[i] if i < len(raw) else None for f, i in cols.items()}))
    return out


def classify(number_: int, cells: Dict[str, Any]) -> SheetRow:
    """What the row is, with its values read and every problem."""
    row = SheetRow(number=number_, values={})
    v = row.values
    for f in ("key", "name", "unit", "owner", "description", "category", "rationale", "colour"):
        if f in cells:
            v[f] = _text(cells[f], f)
    for f in LEVELS:
        try:
            v[f] = level(cells.get(f))
        except ValueError:
            row.problems.append(f"{LABELS[f]} must be a whole level 1-5, not {cells[f]!r}.")
            v[f] = None
    for f in THREE_POINT:
        try:
            v[f] = number(cells.get(f))
        except ValueError:
            row.problems.append(f"{LABELS[f]} must be a number, not {cells[f]!r}.")
            v[f] = None
    if cells.get("score") is not None and str(cells["score"]).strip():
        v["score"] = _text(cells["score"], "score")
    if not v.get("name"):
        row.problems.append("The risk has no name.")
    scored = [f for f in ("likelihood", "consequence") if v.get(f) is not None]
    after = [f for f in ("residual_likelihood", "residual_consequence") if v.get(f) is not None]
    points = [f for f in THREE_POINT if v.get(f) is not None]
    if len(after) == 1:
        row.problems.append("Give both levels after controls, or neither.")
    if len(scored) == 2:
        row.kind = "score"
    elif len(scored) == 1:
        row.problems.append("Give both likelihood and consequence, or neither.")
    elif len(points) == len(THREE_POINT):
        row.kind = "three_point"
        for kind, label in (("freq", "events per year"), ("impact", "loss of one event")):
            lo, mode, hi = (v[f"{kind}_{p}"] for p in ("min", "likely", "max"))
            if lo is None or mode is None or hi is None:
                continue
            if lo < 0:
                row.problems.append(f"The {label} cannot be negative.")
            elif not lo <= mode <= hi:
                row.problems.append(f"The {label} must be min <= likely <= max.")
            elif kind == "impact" and hi <= 0:
                row.problems.append("The loss of one event must be above 0.")
            elif kind == "freq" and hi <= 0:
                row.problems.append("The events per year must be above 0 at max.")
    elif points:
        row.problems.append("Give min, likely and max for both the events per year and the loss of one event.")
    elif v.get("score") or v.get("colour"):
        row.kind = "draft"
    else:
        row.problems.append("The row has no estimate.")
    if row.problems:
        row.kind = "error"
    return row
