"""
Anonymise real data before it is shared (docs/ANONYMISE.md): a RiskMesh data export (JSON) or an
organisation's own assessment sheet (.xlsx).

Names, descriptions, e-mails, codes and other free text become pseudonyms (Risk 3, Person 2, Text 14).
The same text gets the same pseudonym everywhere in the file, so links by name keep working. Amounts are
multiplied by one random factor, so their level is hidden but their ratios and every calculation's
shape stay. What carries no identity is kept: ids, dates, levels, frequencies, shares, enumerations,
ATT&CK and ISO references, CVE numbers and currency codes.

A sheet is written as a new workbook with values only: no formulas, comments, hidden sheets, names of
authors or other metadata of the original. The header row stays, so the sheet can still be imported.

What is kept is decided by the value's form, and some lower-case words (such as categories) are kept
too: `kept_words` lists them, so the person sharing the file can check them first. A key file, kept
by that person only, says which pseudonym was which.
"""

import io
import random
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from ..domain import sheet_import
from .spreadsheet import csv_value, set_value

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DATE = re.compile(r"^\d{4}-\d{2}(-\d{2}([T ][\d:.]+(Z|[+-]\d{2}:?\d{2})?)?)?$|^\d{4}(-Q[1-4])?$")
ENUM = re.compile(r"^[A-Z][A-Z_]{1,40}$")                 # CRITICAL, IN_PROGRESS (no digits: not a code)
REFERENCE = re.compile(r"^(T\d{4}(\.\d{3})?|M\d{4}|G\d{4}|S\d{4}|TA\d{4}|A\.\d{1,2}(\.\d{1,2})?|CVE-\d{4}-\d{4,})$")
CURRENCY = re.compile(r"^[A-Z]{3}$")
WORD = re.compile(r"^[a-z][a-z0-9_:.\-]{0,30}$")         # pert, iso27005, operational
NUMBER_TEXT = re.compile(r"^[\s\d.,%+\-]*$")

# keys whose text is always replaced, whatever its form (codes and identifiers of people and entities)
ALWAYS = {"lei", "code", "number", "email", "external_id", "cvr", "vat", "iban", "phone", "website", "url",
          "address", "host", "hostname", "ip", "filename", "username", "display_name", "content_b64",
          "source", "actor", "contact", "registration_number", "insurer", "policy_number", "auditor",
          "auditor_contact", "owner_name", "accepted_by", "tester", "acceptance_reason", "evidence",
          "subservice_organisations", "report_name", "decided_by", "by", "not_assessed_in"}
# keys whose values are a fixed list of the data model with spaces or digits in them: kept as they are
FIXED = {"standard": ("ISAE 3402", "ISAE 3000", "SOC 1", "SOC 2", "SOC 3", "OTHER")}
# keys whose numbers are amounts of money (anywhere above in the path), unless a key says otherwise
MONEY = ("loss", "impact", "cost", "amount", "budget", "eal", "exposure", "penalty", "revenue", "value", "limit",
         "fine", "price", "per_hour", "financial", "benefit", "turnover", "salary", "premium", "deductible")
NOT_MONEY = ("frequency", "likelihood", "level", "share", "reduction", "rate", "prob", "year", "days", "hours",
             "count", "ratio", "score", "weight", "sigma", "correlation", "coefficient", "confidence",
             "tolerance", "trials", "seed", "capability", "rating", "duration", "percent", "pct", "version",
             "seq", "row", "column", "events", "outage", "lifetime", "decimals", "threshold_level", "sensitivity",
             "factor", "hour")
PREFIX = {"persons": "Person", "business_units": "Unit", "risks": "Risk", "controls": "Control",
          "suppliers": "Supplier", "services": "Service", "customers": "Customer", "objectives": "Objective",
          "assets": "Asset", "threat_actors": "Actor", "threats": "Threat", "weaknesses": "Weakness",
          "drivers": "Driver", "scenarios": "Scenario", "appetites": "Appetite", "incidents": "Incident",
          "risk_events": "Event", "findings": "Finding", "kris": "KRI", "org_dimensions": "Dimension",
          "org_nodes": "Value", "consequence_scales": "Scale", "observations": "Observation",
          "benchmarks": "Benchmark", "control_events": "Test", "import_files": "File",
          "insurance_policies": "Policy", "decisions": "Decision",
          "shared_weaknesses": "Shared weakness"}
NAME_KEYS = {"name", "title"}
# keys of free text: always replaced, even a single word
FREE_TEXT = ("description", "note", "statement", "rationale", "comment", "summary", "text", "reason", "label",
             "message", "body", "kpi", "remark", "justification", "scope", "chosen", "assumption", "premortem")
# keys of free text that only an exact match finds (the words are parts of other keys: control_type ...)
FREE_KEYS = {"objective", "result", "test", "management_response", "control"}


class Pseudonyms:
    """The same text gets the same pseudonym, numbered per kind in the order first met."""

    def __init__(self) -> None:
        self.by_text: Dict[str, str] = {}
        self.counts: Dict[str, int] = {}
        self.kept: Set[str] = set()          # texts kept by their form alone: to check before sharing

    def get(self, text: str, kind: str) -> str:
        known = self.by_text.get(text)
        if known is not None:
            return known
        n = self.counts[kind] = self.counts.get(kind, 0) + 1
        if kind == "email":
            value = f"person{n}@example.org"
        elif kind == "code":
            value = f"C{n:03d}"
        elif kind == "lei":
            value = invented_lei(n)
        elif kind == "digits":
            # the same form, other digits: BU-0012 stays BU-dddd, 4711 stays four digits
            digits = re.findall(r"\d+", text)
            width = max((len(d) for d in digits), default=4)
            value = re.sub(r"\d+", f"{n:0{width}d}", text, count=1) if digits else str(1000 + n)
            value = re.sub(r"[A-Za-z]{3,}", "X", value) if not re.fullmatch(r"[A-Z]{1,3}-\d+|\d+", value) else value
        else:
            value = f"{kind} {n}"
        self.by_text[text] = value
        return value

    def key_rows(self) -> List[Tuple[str, str]]:
        """(pseudonym, original) for the key file."""
        return sorted(((v, k) for k, v in self.by_text.items()), key=lambda r: _natural(r[0]))


def invented_lei(n: int) -> str:
    """A well-formed LEI (ISO 17442 check digits) that belongs to nobody: the prefix 0000 is not issued."""
    base = f"0000ANON{n:010d}"
    check = 98 - int("".join(str(int(ch, 36)) for ch in base + "00")) % 97
    return f"{base}{check:02d}"


def _natural(text: str) -> Tuple[Any, ...]:
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text))


def known_values() -> Set[str]:
    """The fixed values the data model allows (statuses, types, regulations ...): they are kept."""
    global _KNOWN
    if _KNOWN is None:
        from ..domain import models
        found: Set[str] = set()
        for value in vars(models).values():
            items = value.keys() if isinstance(value, dict) else value
            if isinstance(value, (tuple, frozenset, set, dict)) and all(isinstance(v, str) for v in items):
                found.update(v for v in items if v and v.upper() == v and " " not in v)
        _KNOWN = found
    return _KNOWN


_KNOWN: Optional[Set[str]] = None


def plain(text: str) -> bool:
    """Whether a text cannot identify anyone by its form: empty, an id, a date, a number or a public
    reference (ATT&CK, ISO 27001 Annex A, CVE)."""
    t = text.strip()
    return (not t or bool(UUID.match(t)) or bool(DATE.match(t)) or bool(REFERENCE.match(t))
            or bool(NUMBER_TEXT.match(t)))


def code_like(text: str) -> bool:
    """An enumeration, a currency or a lower-case word (CRITICAL, DKK, pert, operational). Kept, but
    listed for a check: a short name in capitals looks the same."""
    t = text.strip()
    return bool(ENUM.match(t)) or bool(CURRENCY.match(t)) or bool(WORD.match(t))


# amounts whose names also hold a word of NOT_MONEY, and collections whose numbers are never amounts
MONEY_KEYS = {"outage_cost_per_hour", "penalty_per_hour", "penalty_cap", "tolerance_loss", "loss_p10", "loss_p90",
              "financial_impact", "contract_value"}
NEVER_MONEY = ("kris", "kri_readings", "correlations", "drivers", "org_events", "threat_actors")


def is_money(path: Sequence[str], collection: str = "") -> bool:
    """Whether the number at `path` (the keys below the entity) is an amount of money."""
    if collection in NEVER_MONEY:
        return False
    keys = [p.lower() for p in path]
    if keys and keys[-1] in MONEY_KEYS:
        return True
    return any(m in k for k in keys for m in MONEY) and not any(n in k for k in keys for n in NOT_MONEY)


# -- a RiskMesh data export ---------------------------------------------------------------------------

def anonymise_export(data: Dict[str, Any], factor: float, names: Optional[Pseudonyms] = None) -> Dict[str, Any]:
    """A copy of an export (RiskService.export_data) with the identifying text replaced and the amounts
    multiplied by `factor`. The archived files (scans, findings lists and sheets as received) are left
    out, and what pointed to them no longer does: their content cannot be made anonymous."""
    names = names or Pseudonyms()
    out: Dict[str, Any] = {}
    for collection, value in data.items():
        if collection == "import_files":
            continue                                     # archived scans and sheets: left out, see below
        if not isinstance(value, list):
            out[collection] = value                      # version, currency
            continue
        prefix = PREFIX.get(collection, collection.rstrip("s").replace("_", " ").capitalize() or "Item")
        out[collection] = [_entity(collection, prefix, item, factor, names) for item in value]
    return out


def _entity(collection: str, prefix: str, item: Any, factor: float, names: Pseudonyms) -> Any:
    if not isinstance(item, dict):
        return _value(item, (collection,), prefix, factor, names)
    return {key: _value(v, (collection, key), prefix, factor, names) for key, v in item.items()}


def _value(value: Any, path: Tuple[str, ...], prefix: str, factor: float, names: Pseudonyms) -> Any:
    key = path[-1] if path else ""
    if key in ("import_file_id", "file_id"):
        return None                                      # the archived files are not in the result
    if isinstance(value, dict):
        return {k: _value(v, path + (k,), prefix, factor, names) for k, v in value.items()}
    if isinstance(value, list):
        return [_value(v, path, prefix, factor, names) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return _scale(value, factor) if is_money(path[1:], path[0]) else value
    if isinstance(value, str):
        return _text(value, key, prefix, names)
    return value


def _scale(value: float, factor: float) -> float:
    scaled = value * factor
    return round(scaled) if abs(scaled) >= 10 else round(scaled, 4)


def _text(value: str, key: str, prefix: str, names: Pseudonyms) -> str:
    k = key.lower()
    if k.endswith("_id") or k.endswith("_ids") or k == "id":
        # references between entities: random in RiskMesh's own files; any other id may say something,
        # so it gets a pseudonym, the same wherever it is referred to
        t = value.strip()
        keep = not t or UUID.match(t) or REFERENCE.match(t) or t in known_values()
        return value if keep else names.get(value, "id")
    if value.strip() in FIXED.get(k, ()):
        return value
    free = k in NAME_KEYS or k in FREE_KEYS or any(w in k for w in FREE_TEXT)
    if k not in ALWAYS and (plain(value) or (not free and value.strip() in known_values())):
        return value
    if k not in ALWAYS and not free and code_like(value):
        names.kept.add(value.strip())
        return value
    if not value.strip():
        return value
    if "email" in k or "@" in value:
        return names.get(value, "email")
    if k == "lei":
        return names.get(value, "lei")
    if k in ("code", "cvr", "vat", "iban", "registration_number"):
        return names.get(value, "code")
    if k == "number" or value.strip().isdigit() or re.fullmatch(r"[A-Z]{1,3}-\d+", value.strip()):
        return names.get(value, "digits")
    if k in NAME_KEYS:
        return names.get(value, prefix)
    if k in ("username", "display_name", "actor", "contact"):
        return names.get(value, "Person")
    return names.get(value, "Text")


# -- an assessment sheet --------------------------------------------------------------------------------

SHEET_KINDS = {"key": "Ref", "name": "Risk", "unit": "Unit", "owner": "Person", "description": "Text",
               "category": "Category", "rationale": "Text"}
KEEP_FIELDS = {"likelihood", "consequence", "residual_likelihood", "residual_consequence", "score", "colour",
               "freq_min", "freq_likely", "freq_max"}
MONEY_FIELDS = {"impact_min", "impact_likely", "impact_max"}
AMOUNT_FROM = 1000


def anonymise_workbook(content: bytes, factor: float, names: Optional[Pseudonyms] = None) -> bytes:
    """A new workbook with the values of every sheet: the header row kept, the text replaced, the amounts
    of the loss columns multiplied by `factor`. Formulas become their last calculated values."""
    from openpyxl import Workbook, load_workbook

    names = names or Pseudonyms()
    source = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    target = Workbook()
    target.remove(target.active)
    for n, ws in enumerate(source.worksheets, start=1):
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        header_row, cols = _header(rows)
        field_of = {i: f for f, i in cols.items()}
        out = target.create_sheet(f"Sheet {n}")
        for r, row in enumerate(rows, start=1):
            for c, value in enumerate(row):
                if value is None:
                    continue
                if r == header_row:
                    new = value
                else:
                    below = header_row is not None and r > header_row
                    new = _cell(value, field_of.get(c) if below else None, factor, names)
                set_value(out.cell(r, c + 1), new)
    buf = io.BytesIO()
    target.save(buf)
    return buf.getvalue()


def _header(rows: List[List[Any]]) -> Tuple[Optional[int], Dict[str, int]]:
    for r, row in enumerate(rows[:30], start=1):
        cols = sheet_import.find_columns(row)
        if len(cols) >= 2:
            return r, cols
    return None, {}


def _cell(value: Any, field: Optional[str], factor: float, names: Pseudonyms) -> Any:
    if isinstance(value, bool):
        return value
    if field in MONEY_FIELDS:
        amount = value if isinstance(value, (int, float)) else sheet_import.number(value)
        return _scale(amount, factor) if amount is not None else names.get(str(value), "Text")
    if field in KEEP_FIELDS:
        return value
    if isinstance(value, (int, float)):
        # a column it does not know: a number of 1,000 or more may be an amount, so it is scaled
        return _scale(value, factor) if field is None and abs(value) >= AMOUNT_FROM else value
    if hasattr(value, "isoformat"):                        # dates and times
        return value
    text = str(value)
    if plain(text):
        return value
    if "@" in text:
        return names.get(text, "email")
    return names.get(text, SHEET_KINDS.get(field or "", "Text"))


# -- shared -------------------------------------------------------------------------------------------------

def random_factor(rng: Optional[random.Random] = None) -> float:
    """One factor for all amounts of a file, between 0.3 and 3, never close to 1."""
    rng = rng or random.SystemRandom()
    while True:
        f = rng.uniform(0.3, 3.0)
        if abs(f - 1) > 0.15:
            return round(f, 3)


def key_file(names: Pseudonyms) -> str:
    """The pseudonyms and what they were, as CSV text (for the person sharing only)."""
    import csv

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["pseudonym", "original"])
    for pseudonym, original in names.key_rows():
        w.writerow([csv_value(pseudonym), csv_value(original)])
    return buf.getvalue()


def kept(names: Pseudonyms) -> List[str]:
    """The texts kept by their form alone (enumerations, codes and lower-case words), to check."""
    return sorted(names.kept)
