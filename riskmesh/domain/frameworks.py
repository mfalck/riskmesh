"""
Control frameworks: a catalogue of requirements or controls that your own controls refer to, such as
ISO/IEC 27001:2022 Annex A, the 2013 edition, CIS Controls, NIST CSF or an internal catalogue.

A catalogue is reference data of the type control_framework (domain/reference.py), so it is checked
and shown before it is stored, archived, and kept in versions:

    {"framework": {"name": "ISO/IEC 27001:2022", "version": "2022"},
     "controls": [{"id": "A.8.8", "title": "...", "theme": "Technological"}, ...]}

from_sheet() makes that from a CSV or Excel sheet with an id column and, optionally, title, theme
and description. The titles are yours to write: standards such as ISO/IEC 27001 are copyrighted,
so RiskMesh carries only their numbers.

A control's references (Control.iso_refs) are compared with a catalogue's ids by key(): case,
spaces and a leading "A." do not matter, so "a 8.8", "A.8.8" and "8.8" are the same reference.
A catalogue control can also list equivalents: the numbers it had in an older edition (a 2022
catalogue with the 2013 numbers), so controls that still refer to those count towards it.
"""

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .kri import find_columns, iso_control, read_table

MAX_CONTROLS = 5_000
MAX_ID = 40
COLUMNS: Dict[str, Sequence[str]] = {
    "id": ("id", "control id", "control", "reference", "ref", "number", "no", "nr", "clause", "requirement id",
           "kontrol", "kontrol id", "kontrolnummer", "nummer", "reference nr", "krav id", "kravnummer"),
    "title": ("title", "name", "control name", "requirement", "titel", "navn", "kontrolnavn", "krav"),
    "theme": ("theme", "category", "domain", "group", "section", "chapter", "function", "tema", "kategori",
              "gruppe", "afsnit", "kapitel", "omr de"),   # headers are compared without accents: område
    "description": ("description", "guidance", "text", "beskrivelse", "vejledning", "tekst"),
    # numbers in an older edition or another framework that this control replaces or matches, e.g. the
    # 2013 Annex A numbers in a 2022 catalogue: a control of yours that refers to one of them counts here too
    "equivalents": ("equivalents", "equivalent", "2013", "iso 2013", "iso 27001 2013", "27001 2013", "annex a 2013",
                    "mapping", "maps to", "previous reference", "old reference", "svarer til", "tidligere reference",
                    "tidligere nummer", "gammel reference"),
}

# ISO/IEC 27001:2022 Annex A: the number of controls in each theme (5 Organisational, 6 People,
# 7 Physical, 8 Technological). The numbers only; the titles are the standard's.
ISO_27001_2022 = {"5": ("Organisational", 37), "6": ("People", 8), "7": ("Physical", 14),
                  "8": ("Technological", 34)}


def key(ref: Any) -> str:
    """What a reference is compared by: no case, no spaces, no leading 'A.', and 'Article', 'Art.' and
    'Art' the same ('GDPR Art. 32' is 'GDPR Article 32')."""
    text = re.sub(r"(?i)\bart(?:icle\b|\.|\b)\s*", "ART ", str(ref or ""))
    text = re.sub(r"\s+", "", text).upper()
    return re.sub(r"^A\.?(?=\d)", "", text)


# How the names another application may give a framework are written before its numbers (docs/FRAMEWORKS.md)
_PREFIXES = (
    (r"ISO(?:\s*/\s*IEC)?\s*27001(?:\s*:\s*20\d\d)?", ""),
    (r"NIST\s+(?:CSF|Cybersecurity\s+Framework)(?:\s*v?[\d.]+)?", ""),
    (r"CIS(?:\s+(?:CSC|(?:Critical\s+Security\s+)?Controls?))?(?:\s*v?[\d.]+)?", "CIS"),
    (r"(?:EU\s+)?GDPR", "GDPR"), (r"(?:EU\s+)?NIS\s?2", "NIS2"), (r"(?:EU\s+)?DORA", "DORA"))


def reference(framework: str, ref: str) -> Optional[str]:
    """
    A reference that names its framework, as Control.iso_refs has it: 'A.8.13' for ISO/IEC 27001, 'CIS 7.1',
    'GDPR Art. 32', and with the framework's own name for any other ('Access policy 4.2'), so that the
    numbers of two frameworks never look the same. The edition is not part of it.
    """
    name, number = " ".join(str(framework or "").split()), " ".join(str(ref or "").split())
    if not name or not number:
        return None
    prefix = next((p for pattern, p in _PREFIXES if re.fullmatch(pattern, name, re.I)), name)
    if not prefix or number.casefold().startswith(f"{prefix} ".casefold()):
        return iso_control(number)
    return f"{prefix} {number}"


def iso_27001_2022() -> List[Dict[str, str]]:
    """The Annex A numbers of ISO/IEC 27001:2022 with their themes, without titles."""
    return [{"id": f"A.{theme}.{n}", "theme": name}
            for theme, (name, count) in ISO_27001_2022.items() for n in range(1, count + 1)]


def _text(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    t = " ".join(str(v).split())
    return t or None


def from_sheet(content: bytes, filename: str, name: Optional[str] = None,
               version: Optional[str] = None) -> Tuple[bytes, List[str]]:
    """
    (the catalogue as control_framework JSON, rows that were skipped) from a CSV or an .xlsx whose
    first sheet has an id column. ValueError when there is none, or no rows.
    """
    rows = read_table(content, filename)
    try:
        header, cols = find_columns(rows, COLUMNS, ("id",))
    except ValueError as e:
        raise ValueError(f"No column with the control's number was found ({e}). Name it 'Id' or 'Kontrol-id'.") \
            from e
    controls: List[Dict[str, Any]] = []
    skipped: List[str] = []
    seen: Dict[str, int] = {}

    def cell(row: Sequence[Any], field: str) -> Optional[str]:
        i = cols.get(field)
        return _text(row[i]) if i is not None and i < len(row) else None

    for n, row in enumerate(rows[header + 1:], start=header + 2):
        control_id = cell(row, "id")
        if not control_id:
            if any(_text(c) for c in row):
                skipped.append(f"row {n}: no number")
            continue
        if len(control_id) > MAX_ID:
            skipped.append(f"row {n}: the number is longer than {MAX_ID} characters")
            continue
        if key(control_id) in seen:
            skipped.append(f"row {n}: {control_id} is also in row {seen[key(control_id)]}")
            continue
        seen[key(control_id)] = n
        entry: Dict[str, Any] = {"id": control_id}
        for field in ("title", "theme", "description"):
            value = cell(row, field)
            if value:
                entry[field] = value
        equivalents = [e.strip() for e in re.split(r"[,;\n]+", cell(row, "equivalents") or "") if e.strip()]
        if equivalents:
            entry["equivalents"] = list(dict.fromkeys(equivalents))
        controls.append(entry)
    if not controls:
        raise ValueError("The sheet has no controls under its header row.")
    if len(controls) > MAX_CONTROLS:
        raise ValueError(f"The sheet has more than {MAX_CONTROLS:,} controls.")
    stem = (filename or "").rsplit(".", 1)[0].replace("\\", "/").rsplit("/", 1)[-1]
    framework = {"name": " ".join((name or stem or "Control framework").split())[:100]}
    if version:
        framework["version"] = version.strip()[:100]
    data = {"framework": framework, "controls": controls}
    return json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"), skipped


# -- catalogues published by others ------------------------------------------------------------------

MAX_SOURCE_BYTES = 100_000_000   # the full SCF or an OSCAL catalogue, before RiskMesh keeps its extract

# The Secure Controls Framework (SCF) maps each of its controls to the requirements of many frameworks.
# These become the equivalents of an SCF control by default, each written with a prefix so that the
# numbers of two frameworks never look the same: ISO/IEC 27002:2022 is Annex A of ISO/IEC 27001:2022.
SCF_DEFAULT = {"ISO 27002 2022": "A.", "CIS CSC 8.1": "CIS ", "EMEA EU GDPR 2016": "GDPR ",
               "EMEA EU NIS2 2022": "NIS2 ", "EMEA EU DORA 2023": "DORA ", "NIST CSF 2.0": ""}


def is_scf(data: Any) -> bool:
    """The full Secure Controls Framework as JSON (scf-full-*.json)."""
    meta = data.get("metadata") if isinstance(data, dict) else None
    return isinstance(meta, dict) and "Secure Controls Framework" in str(meta.get("source") or "") \
        and isinstance(data.get("controls"), list)


def is_oscal_catalog(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("catalog"), dict)


def scf_frameworks(data: Dict[str, Any]) -> List[Tuple[str, int]]:
    """The frameworks the SCF maps to, with how many of its controls map to each, by name."""
    counts: Dict[str, int] = {}
    for c in data.get("controls") or []:
        for m in c.get("mappings") or [] if isinstance(c, dict) else []:
            if isinstance(m, dict) and isinstance(m.get("framework"), str):
                counts[m["framework"]] = counts.get(m["framework"], 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[0].casefold())


def _parent(ref: str) -> Optional[str]:
    """'Article 21.2(a)' -> 'Article 21.2': a control of yours that refers to the whole point counts."""
    m = re.fullmatch(r"(.*?\d)(?:\([^()]*\))+", ref)
    return m[1] if m else None


def from_scf(data: Dict[str, Any], mappings: Optional[Dict[str, str]] = None,
             name: Optional[str] = None) -> Tuple[bytes, List[str]]:
    """
    (the SCF as control_framework JSON, notes). Each SCF control keeps its number, name, domain (the
    theme) and description; the requirements it maps to in the chosen frameworks become its
    equivalents, with the framework's prefix. mappings: framework -> prefix (default SCF_DEFAULT).
    """
    chosen = dict(SCF_DEFAULT if mappings is None else mappings)
    known = dict(scf_frameworks(data))
    notes = [f"{f} is not mapped in this SCF file." for f in chosen if f not in known]
    controls: List[Dict[str, Any]] = []
    for c in data.get("controls") or []:
        if not isinstance(c, dict) or not isinstance(c.get("scf_id"), str):
            continue
        entry: Dict[str, Any] = {"id": c["scf_id"].strip()}
        for field, source in (("title", "scf_control_name"), ("theme", "scf_domain"), ("description", "description")):
            value = _text(c.get(source))
            if value:
                entry[field] = value
        equivalents: List[str] = []
        for m in c.get("mappings") or []:
            prefix = chosen.get(str(m.get("framework"))) if isinstance(m, dict) else None
            if prefix is None:
                continue
            for ref in m.get("ids") or []:
                if not isinstance(ref, str) or not ref.strip():
                    continue
                ref = " ".join(ref.split())
                if prefix == "A." and not re.fullmatch(r"[5-8]\.\d{1,2}", ref):
                    continue   # ISO 27002's clauses before its controls are not Annex A
                equivalents.append(prefix + ref)
                parent = _parent(ref)
                if parent:
                    equivalents.append(prefix + parent)
        if equivalents:
            entry["equivalents"] = list(dict.fromkeys(equivalents))
        controls.append(entry)
    meta = data.get("metadata") or {}
    version = _text(meta.get("version"))
    framework: Dict[str, Any] = {"name": (name or f"SCF {version or ''}").strip()[:100]}
    if version:
        framework["version"] = version
    framework["mapped"] = sorted(chosen)
    notes.append(f"Equivalents from {len([f for f in chosen if f in known])} of the {len(known)} frameworks the SCF "
                 f"maps to: {', '.join(sorted(f for f in chosen if f in known)) or 'none'}.")
    return json.dumps({"framework": framework, "controls": controls}, ensure_ascii=False).encode("utf-8"), notes


def _prose(parts: Any, wanted: str) -> Optional[str]:
    out: List[str] = []
    for p in parts or []:
        if isinstance(p, dict) and p.get("name") == wanted:
            if isinstance(p.get("prose"), str):
                out.append(p["prose"])
            out += [s for s in (_prose(p.get("parts"), str(sub.get("name"))) for sub in p.get("parts") or []
                                if isinstance(sub, dict)) if s]
    return _text(" ".join(out)) if out else None


def from_oscal(data: Dict[str, Any], name: Optional[str] = None) -> Tuple[bytes, List[str]]:
    """
    (an OSCAL catalogue as control_framework JSON, notes): every control and control enhancement,
    by its label (or id), with its title, its group as the theme, and its statement as the description.
    """
    cat = data["catalog"]
    controls: List[Dict[str, Any]] = []

    def label(c: Dict[str, Any]) -> str:
        for p in c.get("props") or []:
            if isinstance(p, dict) and p.get("name") == "label" and isinstance(p.get("value"), str) and p["value"].strip():
                return p["value"].strip()
        return str(c.get("id") or "").strip()

    def walk(items: Any, theme: Optional[str]) -> None:
        for c in items or []:
            if not isinstance(c, dict):
                continue
            control_id = label(c)
            if control_id:
                entry: Dict[str, Any] = {"id": control_id}
                if _text(c.get("title")):
                    entry["title"] = _text(c.get("title"))
                if theme:
                    entry["theme"] = theme
                statement = _prose(c.get("parts"), "statement")
                if statement:
                    entry["description"] = statement[:4000]
                controls.append(entry)
            walk(c.get("controls"), theme)

    def groups(items: Any, theme: Optional[str]) -> None:
        for g in items or []:
            if isinstance(g, dict):
                title = _text(g.get("title")) or theme
                walk(g.get("controls"), title)
                groups(g.get("groups"), title)

    groups(cat.get("groups"), None)
    walk(cat.get("controls"), None)
    meta = cat.get("metadata") if isinstance(cat.get("metadata"), dict) else {}
    framework: Dict[str, Any] = {"name": (name or _text(meta.get("title")) or "OSCAL catalogue")[:100]}
    if _text(meta.get("version")):
        framework["version"] = str(_text(meta.get("version")))[:100]
    seen: Dict[str, int] = {}
    unique = []
    for c in controls:
        if key(c["id"]) not in seen:
            seen[key(c["id"])] = 1
            unique.append(c)
    notes = [f"{len(controls) - len(unique)} controls had a number that was already there and were left out."] \
        if len(unique) < len(controls) else []
    return json.dumps({"framework": framework, "controls": unique}, ensure_ascii=False).encode("utf-8"), notes


def from_source(content: bytes, filename: str, name: Optional[str] = None,
                mappings: Optional[Dict[str, str]] = None) -> Optional[Tuple[bytes, List[str]]]:
    """A catalogue published as a sheet, as the full SCF or as an OSCAL catalogue, made into
    control_framework JSON with notes; None when the file is none of these (it is read as it is)."""
    if is_sheet(filename, content):
        return from_sheet(content, filename, name)
    head = content[:4000]
    if not (b"Secure Controls Framework" in head or b'"catalog"' in head):
        return None   # other reference data, read as it is
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None
    if is_scf(data):
        return from_scf(data, mappings, name)
    if is_oscal_catalog(data):
        return from_oscal(data, name)
    return None


def is_sheet(filename: str, content: bytes) -> bool:
    """A CSV or Excel file rather than JSON."""
    return filename.lower().endswith((".csv", ".xlsx", ".xlsm", ".txt")) or content[:2] == b"PK"
