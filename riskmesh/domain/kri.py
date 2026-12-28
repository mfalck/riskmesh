"""
Key risk indicators, vulnerability scans and findings: the pure parts.

- Reading files: a vulnerability scan (Qualys, Nessus, OpenVAS, Defender or
  any CSV with a host, a title and a severity) and a findings list (CSV or
  Excel: audit, ISAE 3402, penetration test). Columns are found by their
  usual names, so exports can be used as they are.
- Metrics: what a KRI measures on a given date, from the vulnerabilities and
  findings as they stood then (so a trend can be drawn back in time).
- Thresholds: green / amber / red, and the driver level a value suggests.
- Control failure rates: failed tests and findings against a control give a
  Beta-Binomial estimate of the share of the time it does not work, with a
  prior from its effectiveness rating.
"""

import csv
import io
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from . import exploit, xlsx
from .models import SEVERITIES

SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}  # 0 = most severe
MAX_CSV_ROWS = 200_000
MAX_CSV_COLUMNS = xlsx.MAX_COLUMNS   # the same as a sheet
MAX_CSV_CELLS = 5_000_000            # all rows together (a 20 MB file of ordinary cells has far fewer)
MAX_ROW_SEPARATORS = 10_000          # delimiters met while one row is read: stops a wide row before it is built
MAX_HEADER_SCAN = 60  # Qualys puts a report header above the column names
SAMPLE_CHARS = 65_536  # of the start of the file, to find the delimiter

# -- severities and dates -------------------------------------------------------------------

_SEVERITY_WORDS = {
    "critical": "CRITICAL", "urgent": "CRITICAL", "kritisk": "CRITICAL",
    "high": "HIGH", "serious": "HIGH", "important": "HIGH", "høj": "HIGH", "hoej": "HIGH",
    "medium": "MEDIUM", "moderate": "MEDIUM", "middel": "MEDIUM", "mellem": "MEDIUM",
    "low": "LOW", "minimal": "LOW", "lav": "LOW",
    "info": "INFO", "informational": "INFO", "information": "INFO", "none": "INFO", "log": "INFO",
}
# Qualys severities 1-5 (5 = urgent); a CVSS score 0-10 is told by its decimals or its column (see is_cvss)
_QUALYS = {5: "CRITICAL", 4: "HIGH", 3: "MEDIUM", 2: "LOW", 1: "INFO", 0: "INFO"}


def _number(raw: Any) -> Optional[float]:
    try:
        return float(str(raw).strip().replace(",", "."))
    except ValueError:
        return None


def is_cvss(values: Iterable[Any], heading: Any = "") -> bool:
    """
    Whether a severity column holds CVSS scores and not Qualys levels: its heading says so, or one of its
    numbers has decimals or is above 5. Then a whole number in it, such as 5 or 7, is a score too.
    """
    if "cvss" in str(heading or "").lower():
        return True
    return any(n is not None and (n > 5 or re.search(r"[.,]", str(v))) for v in values for n in [_number(v)])


def severity(raw: Any, cvss: bool = False) -> str:
    """CRITICAL .. INFO from a word, a CVSS score (cvss, decimals or above 5), or else a Qualys level 1-5."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        raise ValueError("no severity")
    word = _SEVERITY_WORDS.get(text.lower())
    if word:
        return word
    if text.upper() in SEVERITY_RANK:
        return text.upper()
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        raise ValueError(f"unknown severity {text!r} (use critical, high, medium, low or info)") from None
    if not 0 <= value <= 10:
        raise ValueError(f"unknown severity {text!r} (a number is a Qualys level 1-5 or a CVSS score 0-10)")
    if cvss or value > 5 or "." in text or "," in text:
        return ("CRITICAL" if value >= 9 else "HIGH" if value >= 7 else "MEDIUM" if value >= 4
                else "LOW" if value > 0 else "INFO")
    return _QUALYS[int(value)]


def at_least(sev: str, threshold: str) -> bool:
    """True when `sev` is as severe as `threshold` or more."""
    return SEVERITY_RANK.get(sev, 99) <= SEVERITY_RANK.get(threshold, 0)


def day_comes_first(values: Iterable[Any]) -> Optional[bool]:
    """
    Whether the dates with a slash in a file are day/month: one that can only be read one way decides for them all.
    None when none does. A file where some can only be day/month and others only month/day is refused.
    """
    first = second = None
    for v in values:
        m = re.match(r"^(\d{1,2})/(\d{1,2})/\d{2,4}", str(v or "").strip())
        if m and int(m[1]) > 12:
            first = m[0]
        elif m and int(m[2]) > 12:
            second = m[0]
    if first and second:
        raise ValueError(f"the dates are written in two ways: {first} and {second}. Use YYYY-MM-DD")
    return True if first else False if second else None


def parse_date(raw: Any, day_first: Optional[bool] = None) -> Optional[str]:
    """
    ISO date from a date, an ISO string, M/D/Y (Qualys, US), D.M.Y or D-M-Y; None if empty. day_first: what the other
    dates of the file say of those with a slash (day_comes_first).
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    text = str(raw).strip()
    if not text or text in ("-", "N/A", "n/a"):
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    m = re.match(r"^(\d{1,2})([/.\-])(\d{1,2})\2(\d{2,4})", text)
    if m:
        a, sep, b, y = int(m[1]), m[2], int(m[3]), int(m[4])
        y = y + 2000 if y < 100 else y
        if sep == "/" and a <= 12 and not day_first:  # month first (US exports), unless that cannot be
            month, day = a, b
        else:
            day, month = a, b
        return date(y, month, day).isoformat()
    raise ValueError(f"unknown date {text!r} (use YYYY-MM-DD)")


def days_between(a: str, b: str) -> int:
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


# -- reading tables ---------------------------------------------------------------------------

def _norm(h: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(h or "").lower()).strip()


def read_table(content: bytes, filename: str = "") -> List[List[Any]]:
    """All rows of a CSV (any common delimiter and encoding) or the first sheet of an .xlsx."""
    try:
        return _read_table(content, filename)
    except csv.Error as e:
        raise ValueError(f"not a readable CSV file: {e}") from e


def _read_table(content: bytes, filename: str) -> List[List[Any]]:
    if filename.lower().endswith((".xlsx", ".xlsm")) or content[:2] == b"PK":
        wb = xlsx.open_workbook(content)
        if not wb.worksheets:
            raise ValueError("the workbook has no sheets")
        return [list(r) for r in xlsx.rows(wb.worksheets[0])]
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")  # older Windows exports
    # the delimiter that splits the first lines into the most columns (the sniffer is easily fooled)
    sample = "\n".join(text[:SAMPLE_CHARS].splitlines()[:MAX_HEADER_SCAN])
    delimiter = max(",;\t|", key=lambda c: max((len(r) for r in csv.reader(io.StringIO(sample), delimiter=c)),
                                               default=0))
    too_wide = f"a row has more than {MAX_CSV_COLUMNS} columns"
    separators = 0  # since the last row: the csv module reads exactly the lines of one row, then returns it

    def lines() -> Iterator[str]:
        nonlocal separators
        for line in io.StringIO(text):
            separators += line.count(delimiter)
            if separators > MAX_ROW_SEPARATORS:  # a row this wide is never built (quoted text can count too)
                raise ValueError(too_wide)
            yield line

    rows: List[List[Any]] = []
    cells = 0
    for row in csv.reader(lines(), delimiter=delimiter):
        separators = 0
        if len(rows) >= MAX_CSV_ROWS:
            raise ValueError(f"the file has more than {MAX_CSV_ROWS:,} rows; split it")
        if len(row) > MAX_CSV_COLUMNS:
            raise ValueError(f"row {len(rows) + 1}: {too_wide}")
        cells += len(row)
        if cells > MAX_CSV_CELLS:
            raise ValueError(f"the file has more than {MAX_CSV_CELLS:,} cells; split it")
        rows.append(row)
    return rows


def find_columns(rows: Sequence[Sequence[Any]], aliases: Dict[str, Sequence[str]],
                 required: Iterable[str]) -> Tuple[int, Dict[str, int]]:
    """The header row (the first that has every required column) and where each known column is."""
    required = list(required)
    for i, row in enumerate(rows[:MAX_HEADER_SCAN]):
        names = [_norm(c) for c in row]
        found: Dict[str, int] = {}
        for key, options in aliases.items():
            for option in options:
                if option in names:
                    found[key] = names.index(option)
                    break
        if all(k in found for k in required):
            return i, found
    labels = ", ".join(aliases[k][0] for k in required)
    raise ValueError(f"no header row with the columns {labels} in the first {MAX_HEADER_SCAN} rows")


SCAN_COLUMNS: Dict[str, Sequence[str]] = {
    "host": ("dns", "host", "hostname", "host name", "fqdn", "netbios", "asset", "asset name", "device name",
             "computer name", "ip", "ip address", "host ip"),
    "ip": ("ip", "ip address", "host ip"),
    "plugin_id": ("qid", "plugin id", "plugin", "nvt oid", "oid", "vulnerability id", "vuln id", "check id"),
    "title": ("title", "vulnerability", "vulnerability name", "plugin name", "name", "nvt name", "summary"),
    "severity": ("severity", "risk", "severity level", "risk rating", "cvss severity", "threat", "cvss",
                 "cvss base score", "cvss3 base score"),
    "cve": ("cve id", "cve", "cves", "cve ids"),
    "first_found": ("first detected", "first found", "first seen", "first discovered", "discovered", "found"),
    "last_found": ("last detected", "last found", "last seen", "last scanned", "timestamp"),
    "status": ("vuln status", "status", "state", "vulnerability state"),
    "fixed_at": ("date last fixed", "last fixed", "fixed", "fixed date", "remediated", "remediation date",
                 "date fixed", "resolved"),
}
_FIXED_WORDS = {"fixed", "closed", "resolved", "remediated", "mitigated"}


def parse_scan(content: bytes, filename: str = "", scan_date: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    The rows of a vulnerability scan as dicts (host, plugin_id, title, severity,
    cve, first_found, last_found, status, fixed_at). Status is OPEN or FIXED, or
    None when the export does not say. Missing dates default to the scan date.
    """
    rows = read_table(content, filename)
    header, cols = find_columns(rows, SCAN_COLUMNS, ("host", "title", "severity"))
    day = scan_date or date.today().isoformat()
    out: List[Dict[str, Any]] = []
    errors: List[str] = []

    def cell(row: Sequence[Any], key: str) -> Any:
        i = cols.get(key)
        return row[i] if i is not None and i < len(row) else None

    cvss = is_cvss((cell(r, "severity") for r in rows[header + 1:]), cell(rows[header], "severity"))
    day_first = day_comes_first(cell(r, c) for r in rows[header + 1:] for c in ("fixed_at", "first_found", "last_found"))
    for n, row in enumerate(rows[header + 1:], start=header + 2):
        if not any(str(c or "").strip() for c in row):
            continue
        host = str(cell(row, "host") or cell(row, "ip") or "").strip()
        title = str(cell(row, "title") or "").strip()
        if not host or not title:
            continue  # summary or footer lines
        try:
            sev = severity(cell(row, "severity"), cvss)
            raw_status = str(cell(row, "status") or "").strip().lower()
            status = ("FIXED" if raw_status in _FIXED_WORDS else "OPEN") if raw_status else None
            fixed = parse_date(cell(row, "fixed_at"), day_first)
            first = parse_date(cell(row, "first_found"), day_first) or day
            last = parse_date(cell(row, "last_found"), day_first) or day
        except ValueError as e:
            errors.append(f"row {n}: {e}")
            continue
        plugin = str(cell(row, "plugin_id") or "").strip() or None
        out.append({"host": host, "plugin_id": plugin, "title": title, "severity": sev,
                    "cve": str(cell(row, "cve") or "").strip() or None,
                    "first_found": first, "last_found": max(first, last),
                    "status": "FIXED" if status is None and fixed else status,
                    "fixed_at": fixed if (status == "FIXED" or (status is None and fixed)) else None})
    if errors:
        more = f" (and {len(errors) - 10} more)" if len(errors) > 10 else ""
        raise ValueError("; ".join(errors[:10]) + more)
    return out


def merge_rows(rows: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """
    The rows of one scan by vulnerability. An export has a row for each port or each CVE of the same weakness on a
    host: it is open while one of them is, as severe as the worst of those, and has all their CVEs.
    """
    by_key: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_key.setdefault(vulnerability_key(r["host"], r["plugin_id"], r["title"]), []).append(r)
    out = {}
    for key, same in by_key.items():
        still = [r for r in same if r["status"] != "FIXED"]
        own = still or same
        closed = [r["fixed_at"] for r in own if r["fixed_at"]]
        out[key] = {**own[0], "severity": min((r["severity"] for r in own), key=lambda s: SEVERITY_RANK.get(s, 99)),
                    "first_found": min(r["first_found"] for r in own), "last_found": max(r["last_found"] for r in own),
                    "cve": join_cves(*(r["cve"] for r in own)),
                    "fixed_at": max(closed) if closed and not still else None}
    return out


def join_cves(*texts: Optional[str]) -> Optional[str]:
    """All the CVE numbers in the texts, each once; a text without any is kept as it is when none has one."""
    ids = exploit.cves(" ".join(t for t in texts if t))
    return ", ".join(ids) or next((t for t in texts if t), None)


def vulnerability_key(host: str, plugin_id: Optional[str], title: str) -> str:
    return f"{host.strip().lower()}|{(plugin_id or title).strip().lower()}"


FINDING_COLUMNS: Dict[str, Sequence[str]] = {
    "title": ("title", "finding", "observation", "issue", "name", "description of finding", "headline"),
    "reference": ("reference", "ref", "id", "finding id", "no", "number", "nr", "issue id"),
    "severity": ("severity", "rating", "risk", "risk rating", "priority", "criticality", "level"),
    "found_at": ("found", "found at", "date", "date found", "identified", "reported", "report date", "raised"),
    "status": ("status", "state"),
    "due_at": ("due", "due date", "deadline", "target date", "remediation date"),
    "closed_at": ("closed", "closed at", "date closed", "resolved", "closed date"),
    "iso_control": ("iso control", "iso 27001", "annex a", "iso27001", "iso 27001 control", "control reference",
                    "control ref", "report reference", "report ref", "kontrolreference", "kontrol reference"),
    "control": ("control", "our control", "control name"),
    "source_type": ("source", "type", "source type", "finding type"),
    "business_unit": ("business unit", "unit", "department", "area"),
    "supplier": ("supplier", "vendor", "provider"),
    "owner": ("owner", "responsible", "assignee", "ansvarlig"),
    "description": ("description", "details", "beskrivelse"),
    "recommendation": ("recommendation", "recommendations", "anbefaling", "anbefalinger"),
    "comment": ("comment", "comments", "management comment", "management response", "kommentar",
                "ledelsens kommentar"),
    "auditor_contact": ("auditor contact", "auditor", "revisor", "kontaktperson revisor"),
}
# columns named by who they belong to ("<company> Responsible", "<audit firm> Contact"): found by how they end
_ENDS = {"owner": ("responsible", "ansvarlig"), "auditor_contact": ("contact", "kontakt", "kontaktperson")}
_FINDING_SOURCE_WORDS = {"audit": "AUDIT", "internal audit": "AUDIT", "external audit": "AUDIT",
                         "isae": "ISAE3402", "isae 3402": "ISAE3402", "isae3402": "ISAE3402", "soc 2": "ISAE3402",
                         "soc2": "ISAE3402", "pentest": "PENTEST", "penetration test": "PENTEST",
                         "pen test": "PENTEST", "internal": "INTERNAL", "self assessment": "INTERNAL",
                         "supplier": "SUPPLIER", "vendor": "SUPPLIER", "other": "OTHER"}
_FINDING_STATUS_WORDS = {"open": "OPEN", "new": "OPEN", "in progress": "IN_PROGRESS", "ongoing": "IN_PROGRESS",
                         "in_progress": "IN_PROGRESS", "closed": "CLOSED", "resolved": "CLOSED", "done": "CLOSED",
                         "fixed": "CLOSED", "accepted": "ACCEPTED", "risk accepted": "ACCEPTED"}


def finding_source(raw: Any, default: str) -> str:
    text = _norm(raw)
    return _FINDING_SOURCE_WORDS.get(text, text.upper() if text.upper() in _FINDING_SOURCE_WORDS.values()
                                     else default)


def finding_status(raw: Any) -> str:
    text = _norm(raw)
    if not text:
        return "OPEN"
    status = _FINDING_STATUS_WORDS.get(text) or _FINDING_STATUS_WORDS.get(text.replace("_", " "))
    if status is None:
        raise ValueError(f"unknown status {raw!r} (use open, in progress, closed or accepted)")
    return status


def iso_control(raw: Any) -> Optional[str]:
    """
    'A.8.8', 'a 8.8', '8.8' and 'ISO 27001 A.8.8' all become 'A.8.8'. Any other reference is kept as
    written (without extra spaces), so a reference to the 2013 edition (A.12.6.1) or to another
    framework (CIS 7.1, PR.AA-01) stays whole (domain/frameworks.py).
    """
    text = " ".join(str(raw or "").split())
    if not text:
        return None
    m = re.fullmatch(r"(?:ISO(?:\s*/\s*IEC)?\s*27001(?::\s*20\d\d)?\s*)?(?:A\s*\.?\s*)?(\d{1,2})\s*\.\s*(\d{1,2})",
                     text, re.I)
    return f"A.{int(m[1])}.{int(m[2])}" if m else text


def report_year(text: Optional[str]) -> Optional[int]:
    """The year a report's title names ("ISAE 3402 Solution X 2025" gives 2025), the last if several."""
    years = re.findall(r"(?<!\d)(19\d\d|20\d\d)(?!\d)", text or "")
    return int(years[-1]) if years else None


def parse_findings(content: bytes, filename: str = "", default_source: str = "AUDIT",
                   report_date: Optional[str] = None, closed_fill: Optional[str] = None,
                   info: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """
    The rows of a findings list as dicts; names of controls, units etc. are left for the
    service to match. Severity and status are None when the list does not give them.
    info, if given, gets the title above the column headers ("title"), warnings ("warnings") and
    the rows read as closed because of their grey background. In a workbook a row with a grey
    background (or the colour closed_fill) is closed; a status it does not know is a warning.
    """
    rows = read_table(content, filename)
    header, cols = find_columns(rows, FINDING_COLUMNS, ("title",))
    names = [_norm(c) for c in rows[header]]
    for key, endings in _ENDS.items():
        if key not in cols:
            hit = next((i for i, n in enumerate(names) if i not in cols.values()
                        and any(n == e or n.endswith(" " + e) for e in endings)), None)
            if hit is not None:
                cols[key] = hit
    above = [" ".join(str(c).split()) for r in rows[:header] for c in r if c is not None and str(c).strip()]
    grey: List[bool] = []
    if filename.lower().endswith((".xlsx", ".xlsm")) or content[:2] == b"PK":
        wb = xlsx.open_workbook(content)
        grey = xlsx.grey_rows(wb.worksheets[0], closed_fill)
    warnings: List[str] = []
    if info is not None:
        info.update({"title": above[0] if above else None, "warnings": warnings, "closed_by_colour": 0})
    out: List[Dict[str, Any]] = []
    errors: List[str] = []

    def cell(row: Sequence[Any], key: str) -> Any:
        i = cols.get(key)
        return row[i] if i is not None and i < len(row) else None

    def text(row: Sequence[Any], key: str) -> Optional[str]:
        v = cell(row, key)
        return str(v).strip() if v is not None and str(v).strip() else None

    cvss = is_cvss((cell(r, "severity") for r in rows[header + 1:]), cell(rows[header], "severity"))
    day_first = day_comes_first(cell(r, c) for r in rows[header + 1:] for c in ("found_at", "closed_at", "due_at"))
    for n, row in enumerate(rows[header + 1:], start=header + 2):
        title = text(row, "title")
        if not title:
            continue
        try:
            found = parse_date(cell(row, "found_at"), day_first) or report_date
            if not found:
                raise ValueError("no date found (add a 'Found' column or give the report date)")
            sev = severity(cell(row, "severity"), cvss) if text(row, "severity") else None
            try:
                status = finding_status(cell(row, "status")) if text(row, "status") else None
            except ValueError:
                warnings.append(f"row {n} ('{title[:40]}'): the status '{text(row, 'status')}' is not known; "
                                "it was read as open")
                status = "OPEN"
            closed = parse_date(cell(row, "closed_at"), day_first)
            marked = n - 1 < len(grey) and grey[n - 1]
            if marked and status != "CLOSED":
                if status is not None:
                    warnings.append(f"row {n} ('{title[:40]}'): grey (closed) but its status says {status.lower()}; "
                                    "it was read as closed")
                status = "CLOSED"
                closed = closed or report_date or found
                if info is not None:
                    info["closed_by_colour"] += 1
            elif status == "CLOSED" and grey and not marked:
                warnings.append(f"row {n} ('{title[:40]}'): its status says closed, but it is not grey")
            extra = [f"{label}: {v}" for label, v in (("Recommendation", text(row, "recommendation")),
                                                      ("Comment", text(row, "comment"))) if v]
            desc = text(row, "description")
            described = "\n\n".join(([desc] if desc else []) + extra) or None
            out.append({"title": title, "reference": text(row, "reference"), "severity": sev,
                        "found_at": found, "status": status, "due_at": parse_date(cell(row, "due_at"), day_first),
                        "closed_at": closed, "iso_control": iso_control(cell(row, "iso_control")),
                        "control": text(row, "control"),
                        "source_type": finding_source(cell(row, "source_type"), default_source),
                        "business_unit": text(row, "business_unit"), "supplier": text(row, "supplier"),
                        "owner": text(row, "owner"), "description": described,
                        "auditor_contact": text(row, "auditor_contact")})
        except ValueError as e:
            errors.append(f"row {n}: {e}")
    if errors:
        more = f" (and {len(errors) - 10} more)" if len(errors) > 10 else ""
        raise ValueError("; ".join(errors[:10]) + more)
    return out


# -- metrics ----------------------------------------------------------------------------------

METRIC_INFO: Dict[str, Dict[str, Any]] = {
    "patched_within_days": {"label": "% of vulnerabilities fixed within N days", "unit": "%",
                            "higher_is_better": True, "params": {"days": 14, "severity": "CRITICAL", "window": 90,
                                                                    "max_scan_age": 45}},
    "open_vulnerability_age": {"label": "Average age of open vulnerabilities (days)", "unit": "days",
                               "higher_is_better": False, "params": {"severity": "CRITICAL", "max_scan_age": 45}},
    "open_vulnerabilities": {"label": "Open vulnerabilities", "unit": "count", "higher_is_better": False,
                             "params": {"severity": "CRITICAL", "max_scan_age": 45}},
    "open_findings": {"label": "Open findings", "unit": "count", "higher_is_better": False,
                      "params": {"severity": "HIGH"}},
    "overdue_findings": {"label": "Findings past their due date", "unit": "count", "higher_is_better": False,
                         "params": {"severity": "LOW"}},
    "finding_recurrence": {"label": "% of findings on a control that had a finding before", "unit": "%",
                           "higher_is_better": False, "params": {"window": 365}},
    "manual": {"label": "Measured by hand (readings)", "unit": None, "higher_is_better": False, "params": {}},
    # CISA KEV and FIRST EPSS (domain/exploit.py): whether a weakness is being exploited, not only how bad it is
    "known_exploited_open": {"label": "Open vulnerabilities known to be exploited (CISA KEV)", "unit": "count",
                             "higher_is_better": False, "params": {"severity": "INFO", "max_scan_age": 45}},
    # EPSS is the chance that a CVE is seen exploited somewhere in the world, not at you: a threat level, and one
    # per CVE however many hosts have it
    "expected_exploited": {"label": "Open CVEs expected to be exploited somewhere in 30 days (EPSS)",
                           "unit": "count", "higher_is_better": False,
                           "params": {"severity": "INFO", "max_scan_age": 45}},
}


def expected_exploited(vulnerabilities: Iterable[Dict[str, Any]]) -> float:
    """How many of the distinct CVEs EPSS expects to be seen exploited somewhere in 30 days (each CVE once)."""
    scores: Dict[str, float] = {}
    for v in vulnerabilities:
        if v.get("epss") is not None:
            cve = str(v.get("cve") or v.get("id")).upper()
            scores[cve] = max(scores.get(cve, 0.0), float(v["epss"]))
    return float(sum(scores.values()))


def _open_vuln_at(v: Dict[str, Any], day: str) -> bool:
    if v["first_found"] > day:
        return False
    if v.get("fixed_at"):
        return v["fixed_at"] > day
    return v["status"] != "FIXED"


def _open_finding_at(f: Dict[str, Any], day: str) -> bool:
    if f["found_at"] > day:
        return False
    if f["status"] == "ACCEPTED":     # open until the day it was accepted (not known for the older ones)
        return bool(f.get("accepted_on")) and f["accepted_on"] > day
    if f.get("closed_at"):
        return f["closed_at"] > day
    return f["status"] not in ("CLOSED",)


def metric_value(metric: str, params: Dict[str, Any], day: str, vulnerabilities: Sequence[Dict[str, Any]],
                 findings: Sequence[Dict[str, Any]], readings: Sequence[Dict[str, Any]] = ()) -> Optional[float]:
    """The metric on `day` (ISO date), from the data as it stood then; None when there is nothing to measure."""
    p = {**METRIC_INFO[metric]["params"], **(params or {})}
    # one that no scan had shown by that day was not known: those closed before the first scan are not known either
    vulnerabilities = [v for v in vulnerabilities if (v.get("entered_at") or v["first_found"]) <= day]
    sev = str(p.get("severity", "INFO")).upper()
    if metric == "manual":
        past = [r for r in readings if r["date"] <= day]
        return float(max(past, key=lambda r: r["date"])["value"]) if past else None
    if metric == "known_exploited_open":
        # in the catalogue by that day: the history is not rewritten by a later listing
        return float(sum(1 for v in vulnerabilities if at_least(v["severity"], sev) and _open_vuln_at(v, day)
                         and v.get("kev_added") and v["kev_added"] <= day))
    if metric == "expected_exploited":
        # today's scores: EPSS gives no history here, so earlier months use them too
        return expected_exploited(v for v in vulnerabilities if at_least(v["severity"], sev) and _open_vuln_at(v, day))
    if metric in ("patched_within_days", "open_vulnerability_age", "open_vulnerabilities"):
        vulns = [v for v in vulnerabilities if at_least(v["severity"], sev)]
        if metric == "open_vulnerabilities":
            return float(sum(1 for v in vulns if _open_vuln_at(v, day)))
        if metric == "open_vulnerability_age":
            ages = [days_between(v["first_found"], day) for v in vulns if _open_vuln_at(v, day)]
            return float(sum(ages) / len(ages)) if ages else 0.0
        days, window = int(p["days"]), int(p["window"])
        start = (date.fromisoformat(day) - timedelta(days=window)).isoformat()
        on_time = due = 0
        for v in vulns:
            if v["first_found"] > day:
                continue
            fixed = v.get("fixed_at") if v.get("fixed_at") and v["fixed_at"] <= day else None
            if v["first_found"] <= start and fixed and fixed <= start:
                continue  # found and fixed before the window; one still open in it counts however old it is
            if fixed is None and days_between(v["first_found"], day) < days:
                continue  # still within its deadline: not decided yet
            due += 1
            on_time += bool(fixed and days_between(v["first_found"], fixed) <= days)
        return 100.0 * on_time / due if due else None
    items = [f for f in findings if at_least(f["severity"], sev)]
    if metric == "open_findings":
        return float(sum(1 for f in items if _open_finding_at(f, day)))
    if metric == "overdue_findings":
        return float(sum(1 for f in items if _open_finding_at(f, day) and f.get("due_at") and f["due_at"] < day))
    if metric == "finding_recurrence":
        start = (date.fromisoformat(day) - timedelta(days=int(p["window"]))).isoformat()
        keyed = [f for f in findings if control_key(f)]
        recent = [f for f in keyed if start < f["found_at"] <= day]
        if not recent:
            return None
        again = sum(1 for f in recent if any(control_key(g) == control_key(f) and g["found_at"] < f["found_at"]
                                             for g in keyed))
        return 100.0 * again / len(recent)
    raise ValueError(f"unknown metric {metric!r}")


def why_unknown(metric: str, params: Dict[str, Any], day: str, vulnerabilities: Sequence[Dict[str, Any]],
                scans: Sequence[str], kev: bool = True, epss: bool = True) -> Optional[str]:
    """
    Why what was found cannot say how it was on `day`: nothing found is not the same as nothing there. `scans` is the
    days of the scans, `kev` and `epss` whether there is a catalogue and scores at all. None when it can be said, also
    for a day before the first scan that a scan had the history of.
    """
    p = {**METRIC_INFO[metric]["params"], **(params or {})}
    if "max_scan_age" not in METRIC_INFO[metric]["params"]:
        return None
    if metric == "known_exploited_open" and not kev:
        return "There is no catalogue of exploited vulnerabilities (CISA KEV)."
    if metric == "expected_exploited" and not epss:
        return "There are no scores of what will be exploited (EPSS)."
    past = [s for s in scans if s <= day]
    if not past:
        known = scans and any((v.get("entered_at") or v["first_found"]) <= day for v in vulnerabilities)
        return None if known else "There is no vulnerability scan."
    age = days_between(max(past), day)
    return f"The newest vulnerability scan is {age} days old." if age > int(p["max_scan_age"]) else None


def control_key(f: Dict[str, Any]) -> Optional[str]:
    return f.get("control_id") or (f.get("iso_control") or "").upper() or None


def month_ends(day: str, months: int) -> List[str]:
    """The last day of each of the `months` months before `day`'s month, then `day` itself."""
    d = date.fromisoformat(day)
    out: List[str] = []
    first = d.replace(day=1)
    for _ in range(months):
        end = first - timedelta(days=1)
        out.append(end.isoformat())
        first = end.replace(day=1)
    return sorted(out) + [day]


def status(value: Optional[float], green: Optional[float], red: Optional[float], higher_is_better: bool) -> str:
    """green / amber / red against the thresholds; 'none' without thresholds, 'no data' without a value."""
    if value is None:
        return "no data"
    if green is None and red is None:
        return "none"
    sign = -1.0 if higher_is_better else 1.0  # compare as "lower is better"
    v = sign * value
    if green is not None and v <= sign * green:
        return "green"
    if red is not None and v >= sign * red:
        return "red"
    return "amber"


def suggested_level(value: Optional[float], green: Optional[float], red: Optional[float],
                    at_green: Optional[float], at_red: Optional[float]) -> Optional[float]:
    """The driver level the value points to: on the line through (green, at_green) and (red, at_red), clamped."""
    if value is None or None in (green, red, at_green, at_red) or green == red:
        return None
    assert green is not None and red is not None and at_green is not None and at_red is not None
    t = min(max((value - green) / (red - green), 0.0), 1.0)
    return round(at_green + t * (at_red - at_green), 3)


# -- control failure rates --------------------------------------------------------------------

# the prior share of the time a control fails, by its effectiveness rating (1 weak .. 5 strong)
PRIOR_FAILURE = {1: 0.5, 2: 0.3, 3: 0.15, 4: 0.08, 5: 0.03}
PRIOR_WEIGHT = 4.0  # the prior counts as this many checks


def test_counts(status: str, sample_size: Optional[int] = None, exceptions: Optional[int] = None,
                dimension: Optional[str] = None) -> Tuple[float, float]:
    """
    (failures, checks) of one control test. A test of operation with a sample counts by its items: 3 exceptions in
    40 are 3 failures in 40 checks. Without a sample, for a test of design, or when the result contradicts the
    count (failed without an exception), it is one check: failed, half failed (partial) or passed.
    """
    if sample_size and exceptions is not None and (dimension or "OPERATING_EFFECTIVENESS") == "OPERATING_EFFECTIVENESS" \
            and (exceptions > 0 or status == "PASSED"):
        return float(min(exceptions, sample_size)), float(sample_size)
    return {"FAILED": 1.0, "PARTIAL": 0.5}.get(status, 0.0), 1.0


def failure_rate(failures: float, checks: float, rating: Optional[int]) -> Tuple[float, float]:
    """(estimate, prior): Beta-Binomial posterior mean of the failure share."""
    prior = PRIOR_FAILURE.get(rating or 3, 0.15)
    return (failures + prior * PRIOR_WEIGHT) / (checks + PRIOR_WEIGHT), prior
