"""
Assurance reports from suppliers: ISAE 3402, ISAE 3000 and SOC 1 / SOC 2.

The reports come as PDF and are laid out by each audit firm in its own way. `extract` reads one on this
computer (nothing is sent anywhere) and writes what it finds as a draft: the standard and type, the period,
the auditor and the opinion, carve-out or inclusive, the tested controls with their sample and deviations,
and the complementary user entity controls (CUECs). Every field says the page it came from and whether the
reading is sure; what it could not find is left empty with a note, never guessed. The draft is reviewed
and corrected by a person (it is JSON) and then imported with `read_report`, which checks it.

The text of a report stays in the draft and in the archive; the code knows only common wording, in
English and Danish.
"""

from __future__ import annotations

import io
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

FORMAT = "riskmesh-assurance-report"
VERSION = 1
MAX_PDF_BYTES = 20_000_000      # as any upload (domain/files.py)
MAX_PAGES = 600
MAX_CONTROLS = 2_000
MAX_CUECS = 200

STANDARDS = ("ISAE 3402", "ISAE 3000", "SOC 1", "SOC 2", "SOC 3", "OTHER")
TYPES = ("1", "2")
OPINIONS = ("unqualified", "qualified", "adverse", "disclaimer")
SUBSERVICE_METHODS = ("carve-out", "inclusive")
REPORT_STATUSES = ("draft", "final", "issued")
CRITERIA = ("security", "availability", "processing integrity", "confidentiality", "privacy")

MONTHS = {
    "january": 1, "januar": 1, "jan": 1, "february": 2, "februar": 2, "feb": 2, "march": 3, "marts": 3,
    "mar": 3, "april": 4, "apr": 4, "may": 5, "maj": 5, "june": 6, "juni": 6, "jun": 6, "july": 7, "juli": 7,
    "jul": 7, "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oktober": 10,
    "oct": 10, "okt": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE = (rf"(?:\d{{1,2}}\.?\s+(?:{_MONTH})\.?\s+\d{{4}}|(?:{_MONTH})\.?\s+\d{{1,2}},?\s+\d{{4}}"
        r"|\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-]\d{4})")
PERIOD = re.compile(rf"(?:period|perioden)\s+(?:from\s+|fra\s+og\s+med\s+|fra\s+)?({DATE})\s*"
                    rf"(?:to|through|until|til\s+og\s+med|til|-|–)\s*({DATE})", re.I)

NO_DEVIATION = re.compile(
    r"\bno (?:exceptions?|deviations?)(?: (?:or|and) (?:exceptions?|deviations?))?\b(?: (?:were |was )?noted\b)?"
    r"|\bingen (?:væsentlige )?(?:afvigelser?|bemærkninger)(?: (?:eller|og) (?:afvigelser?|bemærkninger))?\b", re.I)
# what takes back some of "no deviations noted" when it stands beside it
RESERVATION = re.compile(
    r"\b(?:except|however|but|although|though|other than|apart from|with the exception of"
    r"|bortset|undtagen|undtagelse|dog|men|imidlertid|på nær|ud over)\b", re.I)
COUNT = re.compile(r"(\d+)\s+(?:out of|of|ud af|af)\s+(?:the\s+|de\s+)?(\d+)", re.I)
DEVIATION_WORDS = ("exception", "deviation", "afvigelse", "afvigelser", "not operating", "ikke fungeret")
AUDIT_FIRMS = ("PricewaterhouseCoopers", "PwC", "Deloitte", "Ernst & Young", "EY", "KPMG", "BDO",
               "Grant Thornton", "Beierholm", "Baker Tilly", "Crowe", "RSM", "Forvis Mazars", "Mazars",
               "Christensen Kjærulff", "Revi-Partner", "Redmark", "Schneider Downs", "A-LIGN", "Coalfire")

CUEC_HEADING = re.compile(r"complementary user[\s-]+entity controls|user[\s-]+entity controls|"
                          r"komplementerende kontroller|kontroller hos (?:brugervirksomhed|kunden)", re.I)
# "except for" is a reservation in the opinion only in the sentence that gives it: a test's result may say it too.
# A full stop before a small letter or a digit ("1. januar") does not end the sentence.
_SENTENCE = r"(?:[^.]|\.(?=\s*(?-i:[a-zæøå0-9]))){0,300}?"
_EXCEPT = r"\b(?:except for|with the exception of|bortset fra|med undtagelse af)\b"
_OUR_OPINION = r"\b(?:in our opinion|vores opfattelse)\b"
RESERVED_OPINIONS = {
    "adverse": r"adverse opinion|afkræftende konklusion",
    "disclaimer": r"disclaimer of opinion|manglende konklusion",
    "qualified": (r"(?<!un)(?<!un-)(?<!un- )qualified opinion|konklusion med forbehold"
                  rf"|{_OUR_OPINION}{_SENTENCE}{_EXCEPT}|{_EXCEPT}{_SENTENCE}{_OUR_OPINION}")}
CLEAN_OPINION = {"unqualified": (r"un(?:- ?)?qualified opinion|konklusion uden forbehold|in our opinion"
                                 r"|efter vores opfattelse|det er vores opfattelse")}
# also said in a clean report, of a part that was not examined: a disclaimer only when no opinion is given
NO_OPINION = {"disclaimer": (r"do(?:es)? not express an opinion|afstår fra at (?:give|udtrykke) en konklusion"
                             r"|udtrykker (?:derfor |således )?ingen konklusion")}
OBJECTIVE = re.compile(r"^\s*(?:control objective|kontrolmål)\b[\s:.-]*(.*)$", re.I)
BULLET = re.compile(r"^\s*(?:[•·▪◦*–-]|\d{1,2}[.)]|[a-z][.)])\s+")


class NotReadable(ValueError):
    """The PDF cannot be read: not a PDF, too large, encrypted, or a scan without text."""


def parse_date_text(text: str) -> Optional[str]:
    """'1 January 2025', 'January 1, 2025', '1. januar 2025', '2025-01-01' and '01.01.2025' (day first)."""
    t = " ".join(str(text or "").split()).strip().rstrip(".,").lower()
    m = re.fullmatch(rf"(\d{{1,2}})\.?\s+({_MONTH})\.?\s+(\d{{4}})", t)
    if m:
        d, mo, y = int(m[1]), MONTHS[m[2]], int(m[3])
    elif (m := re.fullmatch(rf"({_MONTH})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})", t)):
        d, mo, y = int(m[2]), MONTHS[m[1]], int(m[3])
    elif (m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", t)):
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    elif (m := re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", t)):
        d, mo, y = int(m[1]), int(m[2]), int(m[3])
    else:
        return None
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def deviations_of(result: Optional[str], test: Optional[str] = None) -> Tuple[Optional[int], Optional[int], str]:
    """
    From a tested control's result (and the test, for the sample): (deviations, sample, kind), kind being
    "none" (no deviations noted), "deviation" or "unknown". A count is read from "2 of 25" / "2 ud af 25".
    "No deviations noted" with a reservation is a deviation when the reservation gives one count, else unknown.
    """
    text = " ".join(str(result or "").split()).lower()
    sample = None
    m = re.search(r"(?:sample of|sample size of|stikprøve på|stikprøve af|stikprøven på)\s+(\d+)",
                  " ".join(str(test or "").split()).lower())
    if m:
        sample = int(m[1])
    if not text:
        return None, sample, "unknown"
    if NO_DEVIATION.search(text):
        rest = NO_DEVIATION.sub(" ", text)
        but = RESERVATION.search(rest)
        counts = [(int(c[1]), int(c[2])) for c in COUNT.finditer(rest, but.end() if but else 0)
                  if 0 < int(c[1]) <= int(c[2])]
        if but and len(counts) == 1:
            return counts[0][0], counts[0][1], "deviation"
        if but or counts or any(w in rest for w in DEVIATION_WORDS):
            return None, sample, "unknown"
        return 0, sample, "none"
    m = COUNT.search(text)
    if m and int(m[1]) <= int(m[2]):
        return int(m[1]), int(m[2]), "deviation"
    if any(w in text for w in DEVIATION_WORDS):
        return None, sample, "deviation"
    return None, sample, "unknown"


# -- reading the PDF ----------------------------------------------------------------------------------------------

def _pages(content: bytes) -> List[Dict[str, Any]]:
    try:
        import pdfplumber
    except ImportError as e:
        raise NotReadable("Reading PDF files needs pdfplumber: pip install riskmesh[pdf]") from e
    if len(content) > MAX_PDF_BYTES:
        raise NotReadable(f"The PDF is larger than {MAX_PDF_BYTES // 1_000_000} MB.")
    if not content.lstrip()[:5] == b"%PDF-":
        raise NotReadable("This is not a PDF file.")
    pages: List[Dict[str, Any]] = []
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise NotReadable(f"The PDF has more than {MAX_PAGES} pages.")
            for number, page in enumerate(pdf.pages, start=1):
                lines = [{"text": ln["text"], "top": ln["top"]} for ln in page.extract_text_lines()]
                tables = [{"top": t.bbox[1], "rows": t.extract()} for t in page.find_tables()]
                pages.append({"page": number, "lines": lines, "tables": tables})
    except NotReadable:
        raise
    except Exception as e:   # encrypted, damaged ...
        raise NotReadable(f"The PDF cannot be read: {e}") from e
    if not any(p["lines"] for p in pages):
        raise NotReadable("The PDF has no text: it is probably scanned. Run it through OCR first.")
    return pages


def _first(pages: List[Dict[str, Any]], pattern: re.Pattern) -> Optional[Tuple[re.Match, int]]:
    for p in pages:
        text = " ".join(ln["text"] for ln in p["lines"])
        m = pattern.search(text)
        if m:
            return m, p["page"]
    return None


def _count(pages: List[Dict[str, Any]], patterns: Dict[str, str]) -> Tuple[Optional[str], Optional[int], bool]:
    """The key whose pattern is found most often, the first page it is on, and whether it alone was found."""
    counts: Dict[str, int] = {}
    first: Dict[str, int] = {}
    for p in pages:
        text = " ".join(ln["text"] for ln in p["lines"])
        for key, pattern in patterns.items():
            n = len(re.findall(pattern, text, re.I))
            if n:
                counts[key] = counts.get(key, 0) + n
                first.setdefault(key, p["page"])
    if not counts:
        return None, None, False
    best = max(counts, key=lambda k: counts[k])
    return best, first[best], len(counts) == 1


def _column(names: List[str]) -> Dict[str, int]:
    """Which column of a table of tested controls holds what, from its header row."""
    cols: Dict[str, int] = {}
    for i, n in enumerate(names):
        if ("result" in n or "resultat" in n) and "result" not in cols:
            cols["result"] = i
        elif ("management" in n or "ledelse" in n) and "response" not in cols:
            cols["response"] = i
        elif ("test" in n or "revisor" in n) and "test" not in cols:
            cols["test"] = i
        elif ("control" in n or "kontrol" in n) and "control" not in cols and not re.fullmatch(
                r"(control|kontrol)\s*(no|nr|id|ref|number|nummer)\.?", n):
            cols["control"] = i
        elif re.fullmatch(r"(#|no\.?|nr\.?|id|ref\.?|reference|(control|kontrol)\s*(no|nr|id|ref|number|nummer)\.?)",
                          n) and "reference" not in cols:
            cols["reference"] = i
    return cols if "result" in cols and ("control" in cols or "test" in cols) else {}


def _clean(cell: Any) -> Optional[str]:
    text = " ".join(str(cell or "").split())
    return text or None


def _controls(pages: List[Dict[str, Any]], notes: List[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cols: Dict[str, int] = {}
    width = 0
    objective: Optional[str] = None
    for p in pages:
        objectives: List[Tuple[float, str]] = [(ln["top"], ln["text"].strip()) for ln in p["lines"]
                                                if OBJECTIVE.match(ln["text"])]
        for table in p["tables"]:
            above = [text for top, text in objectives if top < table["top"]]
            if above:
                objective = above[-1]
            rows = [[_clean(c) for c in r] for r in table["rows"] if r]
            start = 0
            for i, r in enumerate(rows[:3]):
                found = _column([(c or "").lower() for c in r])
                if found:
                    cols, width, start = found, len(r), i + 1
                    break
            else:
                if not cols or not rows or len(rows[0]) != width:
                    continue      # not a table of tested controls, nor one continuing from the page before
            for r in rows[start:]:
                if _column([(c or "").lower() for c in r]):
                    continue      # the header repeated
                cell = {k: (r[i] if i < len(r) else None) for k, i in cols.items()}
                if not cell.get("result") and not cell.get("control"):
                    continue
                deviations, sample, kind = deviations_of(cell.get("result"), cell.get("test"))
                out.append({"objective": objective, "reference": cell.get("reference"),
                            "control": cell.get("control"), "test": cell.get("test"), "result": cell.get("result"),
                            "deviations": deviations, "sample": sample,
                            "management_response": cell.get("response"), "page": p["page"],
                            "sure": kind == "none" or (kind == "deviation" and deviations is not None)})
                if len(out) >= MAX_CONTROLS:
                    notes.append(f"Only the first {MAX_CONTROLS} tested controls were read.")
                    return out
    if not out:
        notes.append("No table of tested controls was found (a table whose header has a result column). "
                     "Add the controls with deviations by hand.")
    unknown = [c for c in out if not c["sure"]]
    if unknown:
        notes.append(f"{len(unknown)} tested controls have a result that could not be read as 'no deviations' "
                     "or a count of deviations: check their deviations and sample.")
    return out


def _cuecs(pages: List[Dict[str, Any]], notes: List[str]) -> List[Dict[str, Any]]:
    lines = [(p["page"], ln["text"]) for p in pages for ln in p["lines"]]
    start = next((i for i, (_, t) in enumerate(lines) if CUEC_HEADING.search(t) and len(t) < 160), None)
    if start is None:
        notes.append("No section on complementary user entity controls (CUECs) was found.")
        return []
    out: List[Dict[str, Any]] = []
    for page, text in lines[start + 1:]:
        t = text.strip()
        if not t:
            continue
        if BULLET.match(t):
            out.append({"text": BULLET.sub("", t, count=1).strip(), "page": page, "controls": []})
        elif not out:
            continue                          # the text that introduces the list
        elif (len(t) < 80 and t[:1].isupper() and not t.endswith((".", ",", ";", ":"))
              and out[-1]["text"].endswith((".", ";", ":"))):
            break                             # a heading after a finished item: the section has ended
        else:
            out[-1]["text"] += " " + t        # the item continues on the next line
        if len(out) >= MAX_CUECS:
            break
    if not out:
        notes.append("The section on CUECs was found, but no list in it: add them by hand.")
    return out


def extract(content: bytes, filename: str = "report.pdf") -> Dict[str, Any]:
    """A draft of what an assurance report says, to review before it is imported (see the module)."""
    import hashlib
    pages = _pages(content)
    notes: List[str] = []
    found: Dict[str, Dict[str, Any]] = {}

    def keep(field: str, page: Optional[int], sure: bool) -> None:
        if page is not None:
            found[field] = {"page": page, "sure": sure}

    standard, page, sure = _count(pages, {"ISAE 3402": r"ISAE\s*3402", "ISAE 3000": r"ISAE\s*3000",
                                          "SOC 1": r"SOC\s*1\b", "SOC 2": r"SOC\s*2\b", "SOC 3": r"SOC\s*3\b"})
    keep("standard", page, sure)
    kind, page, sure = _count(pages, {"1": r"type\s*(?:1|I)\b(?!I)", "2": r"type\s*(?:2|II)\b"})
    keep("type", page, sure)
    period = _first(pages, PERIOD)
    start = end = None
    if period:
        start, end = parse_date_text(period[0][1]), parse_date_text(period[0][2])
        keep("period_start", period[1], start is not None)
        keep("period_end", period[1], end is not None)
    if not end:
        notes.append("The period was not found: fill in period_start and period_end.")
    # "in our opinion" is in every opinion; any qualifying wording wins over it
    opinion, page, sure = _count(pages, RESERVED_OPINIONS)
    clean, clean_page, clean_sure = _count(pages, CLEAN_OPINION)
    withheld, withheld_page, _ = _count(pages, NO_OPINION)
    if opinion is None and clean:
        opinion, page, sure = clean, clean_page, clean_sure and not withheld
        if withheld:
            notes.append(f"The auditor gives an opinion, but expresses none on something (page {withheld_page}): "
                         "check that it is only a part that was not examined.")
    elif opinion is None:
        opinion, page, sure = withheld, withheld_page, False
    elif clean:
        sure = False
    keep("opinion", page, sure)
    if opinion is None:
        notes.append("The opinion was not found: fill in unqualified, qualified, adverse or disclaimer.")
    auditor, page, sure = _count(pages, {f: r"(?<![A-Za-z])" + re.escape(f) + r"(?![A-Za-z])" for f in AUDIT_FIRMS})
    if auditor == "PwC":
        auditor = "PricewaterhouseCoopers"
    keep("auditor", page, sure)
    method, page, sure = _count(pages, {"carve-out": r"carve[\s-]?out|carved out|partielle? metode",
                                        "inclusive": r"inclusive method|inklusiv[e]? metode"})
    keep("subservice_method", page, sure)
    criteria: List[str] = []
    if standard == "SOC 2":
        for p in pages:
            text = " ".join(ln["text"] for ln in p["lines"]).lower()
            for m in re.finditer(r"trust services criteria", text):
                window = text[m.start(): m.start() + 600]
                criteria += [c for c in CRITERIA if c in window and c not in criteria]
        if not criteria:
            notes.append("The trust services criteria the report covers were not found.")
        else:
            keep("criteria", next(p["page"] for p in pages if "trust services criteria"
                                  in " ".join(ln["text"] for ln in p["lines"]).lower()), False)
    title = next((ln["text"].strip() for ln in pages[0]["lines"] if ln["text"].strip()), None)
    controls = _controls(pages, notes)
    cuecs = _cuecs(pages, notes)
    notes.append("Fill in the supplier (its name in RiskMesh) and, if you want, the services the report covers.")
    return {
        "format": FORMAT, "version": VERSION,
        "source": {"filename": filename, "sha256": hashlib.sha256(content).hexdigest(), "pages": len(pages)},
        "name": title[:200] if title else None, "supplier": None, "services": [],
        "standard": standard, "type": kind, "criteria": criteria,
        "period_start": start, "period_end": end, "issued_on": None,
        "auditor": auditor, "opinion": opinion, "subservice_method": method, "subservice_organisations": [],
        "bridge_letter_until": None, "status": "final",
        "controls": controls, "cuecs": cuecs,
        "found": found, "notes": notes,
    }


# -- reading a reviewed draft ------------------------------------------------------------------------------------

def _text(v: Any, field: str, errors: List[str], limit: int = 2000) -> Optional[str]:
    if v is None:
        return None
    if not isinstance(v, str):
        errors.append(f"{field} must be text.")
        return None
    t = " ".join(v.split())
    if len(t) > limit:
        errors.append(f"{field} can be at most {limit} characters.")
    return t or None


def _count_field(v: Any, field: str, errors: List[str]) -> Optional[int]:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        errors.append(f"{field} must be a whole number of 0 or more.")
        return None
    return v


def _iso(v: Any, field: str, errors: List[str]) -> Optional[str]:
    if v in (None, ""):
        return None
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError:
        errors.append(f"{field} must be a date, YYYY-MM-DD.")
        return None


def read_report(data: Any) -> Tuple[Dict[str, Any], List[str]]:
    """A reviewed draft as a clean dict, and what is wrong with it (nothing is stored when anything is)."""
    errors: List[str] = []
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return {}, [f"This is not an assurance report draft (format must be '{FORMAT}')."]
    if data.get("version") != VERSION:
        errors.append(f"version must be {VERSION}.")
    out: Dict[str, Any] = {"name": _text(data.get("name"), "name", errors, 300),
                           "supplier": _text(data.get("supplier"), "supplier", errors, 300),
                           "auditor": _text(data.get("auditor"), "auditor", errors, 300)}
    if not out["name"]:
        errors.append("name: give the report a name.")
    if not out["supplier"]:
        errors.append("supplier: give the name of the supplier the report is about.")
    for field, allowed in (("standard", STANDARDS), ("type", TYPES), ("opinion", OPINIONS),
                           ("subservice_method", SUBSERVICE_METHODS), ("status", REPORT_STATUSES)):
        v = data.get(field)
        v = str(v).strip() if v is not None else None
        if field != "type" and v:
            v = v.lower() if field != "standard" else v.upper()
        if v and v not in allowed:
            errors.append(f"{field} must be one of {', '.join(allowed)} (got {v!r}).")
        out[field] = v or None
    out["status"] = out["status"] or "final"
    if out["standard"] in ("ISAE 3402", "ISAE 3000", "SOC 1", "SOC 2") and not out["type"]:
        errors.append("type: say whether the report is of type 1 or type 2.")
    for field in ("period_start", "period_end", "issued_on", "bridge_letter_until"):
        out[field] = _iso(data.get(field), field, errors)
    if out["type"] == "2" and not (out["period_start"] and out["period_end"]):
        errors.append("A type 2 report covers a period: fill in period_start and period_end.")
    if out["period_start"] and out["period_end"] and out["period_start"] > out["period_end"]:
        errors.append("period_start is after period_end.")
    lists = {}
    for field in ("services", "subservice_organisations", "criteria"):
        v = data.get(field) or []
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            errors.append(f"{field} must be a list of names.")
            v = []
        lists[field] = [" ".join(x.split()) for x in v if x.strip()]
    out.update(lists)
    bad = [c for c in out["criteria"] if c.lower() not in CRITERIA]
    if bad:
        errors.append(f"criteria: unknown {', '.join(bad)} (use {', '.join(CRITERIA)}).")
    out["criteria"] = [c.lower() for c in out["criteria"]]
    controls = data.get("controls") or []
    if not isinstance(controls, list) or len(controls) > MAX_CONTROLS:
        errors.append(f"controls must be a list of at most {MAX_CONTROLS}.")
        controls = []
    out["controls"] = []
    for n, c in enumerate(controls, start=1):
        if not isinstance(c, dict):
            errors.append(f"control {n} must be an object.")
            continue
        row: Dict[str, Any] = {k: _text(c.get(k), f"control {n} {k}", errors) for k in
                               ("objective", "reference", "control", "test", "result", "management_response")}
        row["deviations"] = _count_field(c.get("deviations"), f"control {n} deviations", errors)
        row["sample"] = _count_field(c.get("sample"), f"control {n} sample", errors)
        if row["deviations"] is not None and row["sample"] is not None and row["deviations"] > row["sample"]:
            errors.append(f"control {n}: more deviations than the sample.")
        row["page"] = c.get("page") if isinstance(c.get("page"), int) else None
        if not (row["control"] or row["reference"]):
            errors.append(f"control {n}: give the control or its reference.")
        out["controls"].append(row)
    cuecs = data.get("cuecs") or []
    if not isinstance(cuecs, list) or len(cuecs) > MAX_CUECS:
        errors.append(f"cuecs must be a list of at most {MAX_CUECS}.")
        cuecs = []
    out["cuecs"] = []
    for n, c in enumerate(cuecs, start=1):
        if not isinstance(c, dict) or not _text(c.get("text"), f"cuec {n} text", errors):
            errors.append(f"cuec {n}: give its text.")
            continue
        names = c.get("controls") or []
        if not isinstance(names, list) or not all(isinstance(x, str) for x in names):
            errors.append(f"cuec {n} controls must be a list of the names of your controls.")
            names = []
        out["cuecs"].append({"text": _text(c.get("text"), f"cuec {n} text", errors),
                             "controls": [" ".join(x.split()) for x in names if x.strip()],
                             "page": c.get("page") if isinstance(c.get("page"), int) else None})
    source: Dict[str, Any] = data["source"] if isinstance(data.get("source"), dict) else {}
    out["source_sha256"] = source.get("sha256") if isinstance(source.get("sha256"), str) else None
    out["source_filename"] = _text(source.get("filename"), "source filename", errors, 300)
    return out, errors


def deviation_rate(controls: List[Dict[str, Any]]) -> Optional[float]:
    """Deviations per item tested, over the tested controls whose sample is known."""
    known = [c for c in controls if c.get("sample") and c.get("deviations") is not None]
    sample = sum(c["sample"] for c in known)
    return sum(c["deviations"] for c in known) / sample if sample else None
