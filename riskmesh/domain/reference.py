"""
Reference data: JSON files with public figures, catalogues and structures to
compare the analysis with. Nothing here changes a risk or a calculation.

The type of a file follows from its content, not its name:

  external_reference  sources, figures per event (reference classes) and which scenarios they fit
  exploited_vulns     the CISA catalogue of known exploited vulnerabilities (KEV)
  exploit_scores      FIRST's EPSS scores of the CVEs in our scans (domain/exploit.py makes it from
                      FIRST's daily CSV)
  scenarios           a list of scenarios
  control_areas       scenarios grouped by control objective, with their ISO 27001 Annex A references
  scenario_overlap    the type of each scenario, and groups that may describe the same loss
  scoring_scale       a likelihood x consequence scale and its levels
  attack              RiskMesh's extract of a MITRE ATT&CK catalogue (domain/attack.py makes it from
                      MITRE's STIX file): tactics, techniques, mitigations and groups
  control_framework   a catalogue of controls or requirements your controls refer to, such as
                      ISO/IEC 27001 Annex A or an internal one (domain/frameworks.py)

read() is strict about the JSON itself (a repeated name, NaN or text that
cannot be stored is refused). identify() only reads the few facts that are
stored with the file; they must never change, or an old backup could not be
restored. check() finds errors, which stop an upload, and warnings, which do
not; it may become stricter. It never raises for a file that read() and
identify() accept.
"""

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

MAX_BYTES = 5_000_000
MAX_PARTS = 500_000      # commas and brackets: limits the memory the parsed file can take
MAX_DEPTH = 50
MAX_MESSAGES = 50
SHOWN = 50

EXTERNAL, KEV, SCENARIOS = "external_reference", "exploited_vulns", "scenarios"
AREAS, OVERLAP, SCALE = "control_areas", "scenario_overlap", "scoring_scale"
ATTACK = "attack"
FRAMEWORK = "control_framework"
EPSS = "exploit_scores"
# type -> (label, the names a file of this type has, its main list)
TYPES: Dict[str, Tuple[str, Tuple[str, ...], str]] = {
    EXTERNAL: ("External figures", ("sources", "reference_classes"), "reference_classes"),
    KEV: ("Known exploited vulnerabilities (CISA KEV)", ("catalogVersion", "vulnerabilities"), "vulnerabilities"),
    SCENARIOS: ("Scenarios", ("scenarios",), "scenarios"),
    AREAS: ("Control areas", ("areas",), "areas"),
    OVERLAP: ("Scenario overlap", ("types", "groups"), "groups"),
    SCALE: ("Scoring scale", ("likelihood", "consequence", "levels"), "levels"),
    ATTACK: ("MITRE ATT&CK", ("attack", "techniques"), "techniques"),
    FRAMEWORK: ("Control framework", ("framework", "controls"), "controls"),
    EPSS: ("Exploit prediction scores (FIRST EPSS)", ("epss", "scores"), "scores"),
}
KEV_NAME = "CISA KEV"
EPSS_NAME = "FIRST EPSS"
# where the public data is published, to fetch it (riskmesh reference fetch); [reference] in riskmesh.toml changes them
FETCH_URLS = {"epss": "https://epss.empiricalsecurity.com/epss_scores-current.csv.gz",
              "kev": "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"}
WITH_SCENARIOS = (EXTERNAL, SCENARIOS, AREAS, OVERLAP)

ANNEX_A = {"5": 37, "6": 8, "7": 14, "8": 34}  # ISO/IEC 27001:2022: controls per theme
STATS = ("mean", "median", "p10", "p50", "p80", "p90", "p95", "p99")


# -- reading -------------------------------------------------------------------------------------------

def read(content: bytes) -> Dict[str, Any]:
    """The file's JSON object; ValueError says why it cannot be used."""
    if not content:
        raise ValueError("The file is empty.")
    if len(content) > MAX_BYTES:
        raise ValueError(f"The file is larger than {MAX_BYTES // 1_000_000} MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError("The file is not UTF-8 text.") from e
    if text.count(",") + text.count("[") + text.count("{") > MAX_PARTS:
        raise ValueError(f"The file has more than {MAX_PARTS:,} values.")

    def once(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            name = next(k for k, n in Counter(k for k, _ in pairs).items() if n > 1)
            raise ValueError(f"The name {short(name)} is used twice in the same object, so one of the values would be lost.")
        return out

    def not_a_number(name):
        raise ValueError(f"{name} is not a number that can be used.")

    def real(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"The number {short(value)} is too large.")
        return number

    try:
        data = json.loads(text, object_pairs_hook=once, parse_constant=not_a_number, parse_float=real)
    except json.JSONDecodeError as e:
        raise ValueError(f"The file is not valid JSON (line {e.lineno}, column {e.colno}: {e.msg}).") from e
    except RecursionError as e:
        raise ValueError("The file has too many levels inside each other.") from e
    if not isinstance(data, dict):
        raise ValueError("The file must be a JSON object ({ ... }).")
    # An escape can still make characters that cannot be stored.
    waiting: List[Tuple[Any, int]] = [(data, 1)]
    while waiting:
        v, depth = waiting.pop()
        if isinstance(v, (dict, list)):
            if depth > MAX_DEPTH:
                raise ValueError("The file has too many levels inside each other.")
            if isinstance(v, dict):
                waiting.extend((name, depth) for name in v)
            waiting.extend((x, depth + 1) for x in (v.values() if isinstance(v, dict) else v))
        elif isinstance(v, str):
            if any(c == "\0" or "\ud800" <= c <= "\udfff" for c in v):
                raise ValueError("The file has text with characters that cannot be stored.")
        elif isinstance(v, int) and abs(v) > 10 ** 300:
            raise ValueError("The file has a number that is too large.")
    return data


@dataclass
class Identity:
    type: str
    version: Optional[str]   # when the file states it
    date: Optional[str]      # of the data, when the file states it
    rows: int


def identify(data: Dict[str, Any]) -> Identity:
    """What is stored with the file. Only what will always be read in the same way."""
    found = [t for t, (_, names, _) in TYPES.items() if all(n in data for n in names)]
    if SCENARIOS in found and len(found) > 1:
        found.remove(SCENARIOS)
    if len(found) != 1:
        wanted = "; ".join(f"{label}: {', '.join(names)}" for label, names, _ in TYPES.values())
        raise ValueError(f"The file {'fits more than one' if found else 'is not a known'} type of reference data. "
                         f"The type follows from these names at the top level. {wanted}.")
    kind = found[0]
    main = data[TYPES[kind][2]]
    if not isinstance(main, list):
        raise ValueError(f"'{TYPES[kind][2]}' must be a list.")
    version: Any = None
    day: Any = None
    if kind == KEV:
        version, day = data.get("catalogVersion"), data.get("dateReleased")
    elif kind == EXTERNAL and isinstance(data.get("meta"), dict):
        day = data["meta"].get("retrieved")
    elif kind == ATTACK and isinstance(data.get("attack"), dict):
        version, day = data["attack"].get("version"), data["attack"].get("modified")
    elif kind == FRAMEWORK and isinstance(data.get("framework"), dict):
        version = data["framework"].get("version")
    elif kind == EPSS and isinstance(data.get("epss"), dict):
        version, day = data["epss"].get("model_version"), data["epss"].get("score_date")
    return Identity(kind, version[:100] if isinstance(version, str) and version else None,
                    day[:10] if isinstance(day, str) and is_date(day[:10]) else None, len(main))


def scenario_ids(data: Dict[str, Any], kind: str) -> Set[str]:
    """Every scenario id the file uses."""
    found: List[Any] = []
    if kind == EXTERNAL:
        found += _dict(data.get("mapping"))
        for c in _dicts(data.get("context")):
            found += [s for s in _list(c.get("scenarios")) if s != "*"]
    elif kind == SCENARIOS:
        found += [s.get("id") for s in _dicts(data.get("scenarios"))]
    elif kind == AREAS:
        for a in _dicts(data.get("areas")):
            found += _list(a.get("scenarios"))
    elif kind == OVERLAP:
        found += _dict(data.get("types"))
        for g in _dicts(data.get("groups")):
            found += _list(g.get("members"))
    return {s.strip() for s in found if isinstance(s, str) and s.strip()}


def is_date(value: Any) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def short(value: Any) -> str:
    text = value if isinstance(value, str) else type(value).__name__ if isinstance(value, (dict, list)) else str(value)
    return repr(text if len(text) <= 60 else text[:57] + "...")


def _dict(v: Any) -> Dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _list(v: Any) -> List[Any]:
    return v if isinstance(v, list) else []


def _dicts(v: Any) -> List[Dict[str, Any]]:
    return [x for x in _list(v) if isinstance(x, dict)]


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def several(ids: List[str]) -> str:
    return ", ".join(short(i)[1:-1] for i in ids[:10]) + (f" and {len(ids) - 10} more" if len(ids) > 10 else "")


# -- comparing two versions --------------------------------------------------------------------------------

def parts(data: Dict[str, Any]) -> Dict[str, str]:
    """Everything in the file, in parts with a name that stays the same between versions."""
    out: Dict[str, str] = {}
    for key, value in data.items():
        rows: Dict[str, Any] = {}
        if isinstance(value, dict):
            rows = value
        elif isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            for name in ("id", "cveID", "name"):
                ids = [v.get(name) for v in value]
                if all(isinstance(i, str) for i in ids) and len(set(ids)) == len(ids):
                    rows = dict(zip(ids, value))
                    break
        if rows:
            out.update({f"{key}: {name}": json.dumps(v, sort_keys=True) for name, v in rows.items()})
        else:
            out[key] = json.dumps(value, sort_keys=True)
    return out


def compare(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """What is added, removed and changed (how many, and the names of the first ones)."""
    a, b = parts(old), parts(new)
    names = {"added": sorted(b.keys() - a.keys()), "removed": sorted(a.keys() - b.keys()),
             "changed": sorted(k for k in a.keys() & b.keys() if a[k] != b[k])}
    return {k: {"count": len(v), "names": [n[:200] for n in v[:SHOWN]]} for k, v in names.items()}


# -- checking --------------------------------------------------------------------------------------------

@dataclass
class Report:
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    summary: List[Tuple[str, str]] = field(default_factory=list)
    entries: List[Dict[str, str]] = field(default_factory=list)   # the first ones, to show
    more_errors: int = 0
    more_warnings: int = 0

    def error(self, text: str) -> None:
        if len(self.errors) < MAX_MESSAGES:
            self.errors.append(text)
        else:
            self.more_errors += 1

    def warn(self, text: str) -> None:
        if len(self.warnings) < MAX_MESSAGES:
            self.warnings.append(text)
        else:
            self.more_warnings += 1

    def show(self, entry_id: Any, name: Any, detail: str = "") -> None:
        if len(self.entries) < SHOWN:
            self.entries.append({"id": str(entry_id)[:100], "name": str(name or "")[:200], "detail": detail[:200]})

    # -- one value

    def text(self, row: Dict[str, Any], name: str, where: str, required: bool = True) -> Optional[str]:
        v = row.get(name)
        if v is None and not required:
            return None
        if not isinstance(v, str) or (required and not v.strip()):
            self.error(f"{where}: '{name}' {'must be text' if v is not None else 'is missing'}.")
            return None
        return v.strip()

    def rows(self, data: Dict[str, Any], name: str, where: str, key: Optional[str] = "id",
             required: bool = True) -> List[Tuple[str, Dict[str, Any]]]:
        """The objects in a list with their ids (which must be unique)."""
        value = data.get(name)
        if value is None and not required:
            return []
        if not isinstance(value, list) or (required and not value):
            self.error(f"{where}: '{name}' must be a list{' with something in it' if required else ''}.")
            return []
        out, seen = [], set()
        for n, row in enumerate(value, 1):
            at = f"{name} no. {n}"
            if not isinstance(row, dict):
                self.error(f"{at} must be an object.")
                continue
            if key is None:
                out.append((at, row))
                continue
            row_id = self.text(row, key, at)
            if row_id is None:
                continue
            if row_id in seen:
                self.error(f"{name}: {short(row_id)} is there more than once.")
            seen.add(row_id)
            out.append((row_id, row))
        return out

    def texts(self, row: Dict[str, Any], name: str, where: str, required: bool = True) -> List[str]:
        """A list of texts without repeats."""
        value = row.get(name)
        if value is None and not required:
            return []
        if not isinstance(value, list) or (required and not value) \
                or not all(isinstance(v, str) and v.strip() for v in value):
            self.error(f"{where}: '{name}' must be a list of texts.")
            return []
        out = [v.strip() for v in value]
        repeated = [v for v, n in Counter(out).items() if n > 1]
        if repeated:
            self.error(f"{where}: {several(repeated)} is more than once in '{name}'.")
        return list(dict.fromkeys(out))

    def url(self, row: Dict[str, Any], where: str) -> None:
        url = self.text(row, "url", where, required=False)
        if not url:
            return
        try:
            u = urlsplit(url)
            ok = u.scheme in ("http", "https") and bool(u.hostname) and "@" not in u.netloc
        except ValueError:
            ok = False
        if not ok or re.search(r"[\s\x00-\x1f\\]", url):
            self.error(f"{where}: the link {short(url)} must be an ordinary http or https address.")

    def edges(self, row: Dict[str, Any], name: str, where: str, top: Optional[float] = None) -> int:
        """Increasing thresholds; the number of levels they give, or 0."""
        v = row.get(name)
        if not isinstance(v, list) or not v or not all(_number(x) and x > 0 for x in v) \
                or any(a >= b for a, b in zip(v, v[1:])) or (top is not None and v[-1] >= top):
            self.error(f"{where}: '{name}' must be increasing numbers above 0" + (f" and below {top:g}." if top else "."))
            return 0
        return len(v) + 1

    def names(self, row: Dict[str, Any], name: str, where: str, levels: int) -> None:
        """One text for each level."""
        v = row.get(name)
        if v is None or not levels:
            return
        if not isinstance(v, list) or len(v) != levels or not all(isinstance(x, str) for x in v):
            self.error(f"{where}: '{name}' must have one text for each of the {levels} levels.")


def check(data: Dict[str, Any], today: Optional[date] = None) -> Report:
    r = Report()
    kind = identify(data).type
    if kind == KEV:
        _kev(data, r, today or date.today())
    else:
        checks: Dict[str, Callable[[Dict[str, Any], Report], None]] = {
            EXTERNAL: _external, SCENARIOS: _scenarios, AREAS: _areas, OVERLAP: _overlap, SCALE: _scale,
            ATTACK: _attack, FRAMEWORK: _framework, EPSS: _epss}
        checks[kind](data, r)
    return r


def _epss(data: Dict[str, Any], r: Report) -> None:
    if not is_date(data["epss"].get("score_date") if isinstance(data.get("epss"), dict) else None):
        r.error("The scores have no date ('epss': 'score_date').")
    rows = r.rows(data, "scores", "The file", key="cve")
    likely = 0
    for cve, v in rows:
        if _number(v.get("epss")) and float(v["epss"] or 0) >= 0.1:
            likely += 1
        if not re.fullmatch(r"CVE-[0-9]{4}-[0-9]{4,19}", cve):
            r.error(f"{short(cve)} is not a CVE number.")
        score, pct = v.get("epss"), v.get("percentile")
        if not _number(score) or not 0 <= float(score or 0) <= 1:
            r.error(f"{short(cve)}: 'epss' must be a probability from 0 to 1.")
            continue
        if pct is not None and (not _number(pct) or not 0 <= float(pct or 0) <= 1):
            r.error(f"{short(cve)}: 'percentile' must be from 0 to 1.")
        r.show(cve, f"{score:.1%} in 30 days", f"percentile {pct:.1%}" if _number(pct) else "")
    meta = data["epss"] if isinstance(data.get("epss"), dict) else {}
    r.summary = [("CVEs with a score", str(len(rows))), ("10% or more in 30 days", str(likely)),
                 ("CVEs in FIRST's file", str(meta.get("rows_in_file", "–")))]


def _kev(data: Dict[str, Any], r: Report, today: date) -> None:
    rows = r.rows(data, "vulnerabilities", "The file", key="cveID")
    ransomware = 0
    for cve, v in rows:
        if not re.fullmatch(r"CVE-[0-9]{4}-[0-9]{4,19}", cve):
            r.error(f"{short(cve)} is not a CVE number.")
        for name in ("dateAdded", "dueDate"):
            if not (name == "dueDate" and v.get(name) in (None, "")) and not is_date(v.get(name)):
                r.error(f"{short(cve)}: '{name}' must be a date (YYYY-MM-DD).")
        vendor, product = r.text(v, "vendorProject", short(cve)), r.text(v, "product", short(cve))
        title = r.text(v, "vulnerabilityName", short(cve))
        known = v.get("knownRansomwareCampaignUse") == "Known"
        ransomware += known
        r.show(cve, title, f"{vendor or ''} {product or ''}" + (", known ransomware use" if known else ""))
    count = data.get("count")
    if not _number(count) or count != len(_list(data["vulnerabilities"])):
        r.error(f"The file says it has {short(count)[1:-1]} vulnerabilities, but has "
                f"{len(_list(data['vulnerabilities']))}. It may be incomplete.")
    r.text(data, "catalogVersion", "The file")
    released = identify(data).date
    if released is None:
        r.error("'dateReleased' must be a date.")
    elif (today - date.fromisoformat(released)).days > 30:
        r.warn(f"The catalogue is from {released}. It is updated often, so get the newest one before it is used.")
    r.summary = [("Vulnerabilities", str(len(rows))), ("Known ransomware use", str(ransomware))]
    r.notes.append("The catalogue says which vulnerabilities are exploited somewhere, not how often an organisation "
                   "is hit. It cannot be used as a frequency.")


def _external(data: Dict[str, Any], r: Report) -> None:
    sources = r.rows(data, "sources", "The file")
    known_sources = {i for i, _ in sources}
    for source_id, source in sources:
        r.text(source, "name", f"Source {short(source_id)}")
        r.url(source, f"Source {short(source_id)}")
        if not source.get("url"):
            r.warn(f"Source {short(source_id)} has no link, so its figures are harder to check.")
    meta = data.get("meta")
    if meta is not None and not isinstance(meta, dict):
        r.error("'meta' must be an object.")
    meta = _dict(meta)
    if meta.get("retrieved") is None:
        r.warn("The file does not say when the figures were retrieved ('meta': {'retrieved': 'YYYY-MM-DD'}).")
    elif not is_date(meta["retrieved"]):
        r.error("'retrieved' must be a date (YYYY-MM-DD).")
    if meta.get("fx") is not None and not isinstance(meta["fx"], dict):
        r.error("'fx' must be an object with rates, e.g. 'USD_DKK'.")
    rates = _dict(meta.get("fx"))

    def check_sources(row: Dict[str, Any], where: str) -> None:
        unknown = [s for s in r.texts(row, "source_ids", where) if s not in known_sources]
        if unknown:
            r.error(f"{where}: unknown source {several(unknown)}.")

    classes = r.rows(data, "reference_classes", "The file")
    means = []
    for class_id, c in classes:
        where = f"Reference class {short(class_id)}"
        label = r.text(c, "label", where)
        check_sources(c, where)
        stat = r.text(c, "stat", where)
        if stat is not None and stat not in STATS:
            r.error(f"{where}: 'stat' must be one of {', '.join(STATS)}.")
        if stat == "mean":
            means.append(class_id)
        values = {k[6:].upper(): v for k, v in c.items() if re.fullmatch(r"value_[a-z]{3}", k)}
        if not values:
            r.error(f"{where}: an amount with its currency is missing, e.g. 'value_dkk'.")
        bad = [k for k, v in values.items() if not _number(v) or v <= 0]
        if bad:
            r.error(f"{where}: the amount in {', '.join(bad)} must be a number above 0.")
        original = c.get("value_original")
        if original is not None:
            currency = r.text(c, "currency", where)
            if not _number(original) or original <= 0:
                r.error(f"{where}: 'value_original' must be a number above 0.")
            elif currency:
                for to, value in values.items():
                    rate = 1.0 if currency == to else rates.get(f"{currency}_{to}")
                    if to in bad:
                        continue
                    if rate is None:
                        r.warn(f"{where}: there is no rate {short(currency)[1:-1]}_{to}, so the amount was not checked.")
                    elif not _number(rate) or rate <= 0:
                        r.error(f"The rate {short(currency)[1:-1]}_{to} must be a number above 0.")
                    elif not math.isclose(float(original) * rate, value, rel_tol=0.005, abs_tol=1):
                        r.error(f"{where}: {original:g} {short(currency)[1:-1]} at the rate {rate:g} is "
                                f"{float(original) * rate:,.0f} {to}, but the file says {value:,.0f}.")
        r.show(class_id, label, f"{stat or ''}: " + ", ".join(
            f"{v:,.0f} {k}" for k, v in values.items() if k not in bad))
    if means:
        r.notes.append(f"{several(means)}: only a mean. It cannot be used as a prior without a spread (P10 and P90), "
                       "which has to be chosen and explained.")

    mapping = data.get("mapping")
    if mapping is not None and not isinstance(mapping, dict):
        r.error("'mapping' must be an object with an entry for each scenario.")
    strengths: Counter = Counter()
    known_classes = {i for i, _ in classes}
    for scenario, m in _dict(mapping).items():
        where = f"Mapping of {short(scenario)}"
        if not scenario.strip() or not isinstance(m, dict) or ("class" in m) == ("skip" in m):
            r.error(f"{where}: give either a 'class' or a reason to 'skip' it, not both.")
        elif "skip" in m:
            if r.text(m, "skip", where):
                strengths["skipped"] += 1
        else:
            if r.text(m, "class", where) not in known_classes:
                r.error(f"{where}: the class {short(m['class'])} is unknown.")
            if m.get("strength") in ("direct", "proxy"):
                strengths[m["strength"]] += 1
            else:
                r.error(f"{where}: 'strength' must be 'direct' or 'proxy'.")
    for at, c in r.rows(data, "context", "The file", key=None, required=False):
        r.texts(c, "scenarios", at)
        r.text(c, "text", at)
        check_sources(c, at)
    r.summary = [("Sources", str(len(sources))), ("Reference classes", str(len(classes))),
                 ("Scenarios mapped directly", str(strengths["direct"])),
                 ("Scenarios mapped by proxy", str(strengths["proxy"])),
                 ("Scenarios skipped on purpose", str(strengths["skipped"]))]
    r.notes.append("The figures are only checked against the file's own rates, not against the sources.")


def _scenarios(data: Dict[str, Any], r: Report) -> None:
    rows = r.rows(data, "scenarios", "The file")
    for scenario_id, s in rows:
        title = r.text(s, "title", f"Scenario {short(scenario_id)}")
        r.text(s, "description", f"Scenario {short(scenario_id)}", required=False)
        r.show(scenario_id, title)
    r.summary = [("Scenarios", str(len(rows)))]
    r.notes.append("The scenarios are not risks: they are not part of any calculation.")


def _areas(data: Dict[str, Any], r: Report) -> None:
    themes = r.rows(data, "themes", "The file", required=False)
    for theme_id, row in themes:
        r.text(row, "name", f"Theme {short(theme_id)}")
    known_themes = {i for i, _ in themes}
    rows = r.rows(data, "areas", "The file")
    placed: Dict[str, str] = {}
    for area_id, a in rows:
        where = f"Area {short(area_id)}"
        name = r.text(a, "name", where)
        theme = r.text(a, "theme", where, required=False)
        if theme and theme not in known_themes:
            r.error(f"{where}: the theme {short(theme)} is unknown.")
        scenarios = r.texts(a, "scenarios", where)
        for s in scenarios:
            if s in placed and placed[s] != area_id:
                r.error(f"The scenario {short(s)} is in both {short(placed[s])} and {short(area_id)}. "
                        "It would count twice in the totals.")
            placed.setdefault(s, area_id)
        for ref in r.texts(a, "annex_a", where, required=False):
            m = re.fullmatch(r"A\.([5-8])\.([1-9][0-9]?)", ref)
            if not m or int(m[2]) > ANNEX_A[m[1]]:
                r.warn(f"{where}: {short(ref)} is not a control in ISO/IEC 27001:2022 Annex A.")
        r.show(area_id, name, f"{len(scenarios)} scenarios")
    r.summary = [("Areas", str(len(rows))), ("Scenarios", str(len(placed)))]


def _overlap(data: Dict[str, Any], r: Report) -> None:
    types = data["types"]
    if not isinstance(types, dict) or not types or not all(isinstance(t, str) and t.strip() for t in types.values()):
        r.error("'types' must be an object with the type of each scenario.")
    types = _dict(types)
    rows = r.rows(data, "groups", "The file")
    groups: Dict[str, List[str]] = {}
    undecided = []
    for group_id, g in rows:
        where = f"Group {short(group_id)}"
        label = r.text(g, "label", where)
        members = r.texts(g, "members", where)
        if len(members) == 1:
            r.error(f"{where}: an overlap needs at least two scenarios.")
        unknown = [m for m in members if m not in types]
        if unknown:
            r.error(f"{where}: {several(unknown)} is not in 'types'.")
        keep = r.text(g, "keep", where, required=False)
        if keep is None:
            undecided.append(group_id)
        elif keep not in members:
            r.error(f"{where}: {short(keep)} is kept, but is not in the group.")
        for m in members:
            groups.setdefault(m, []).append(group_id)
        r.show(group_id, label, ", ".join(members))
    shared = [s for s, g in groups.items() if len(g) > 1]
    if shared:
        r.warn(f"In more than one group: {several(shared)}.")
    if undecided:
        r.warn(f"{len(undecided)} of {len(rows)} groups do not say which scenario to keep: {several(undecided)}.")
    kinds = Counter(t for t in types.values() if isinstance(t, str))
    r.summary = [("Scenarios", str(len(types))), ("Groups that may overlap", str(len(rows)))]
    r.summary += [(f"Type: {k[:60]}", str(n)) for k, n in kinds.most_common(10)]
    r.notes.append("Overlap is for review: no scenarios or risks are merged or left out.")


def _scale(data: Dict[str, Any], r: Report) -> None:
    likelihood, consequence = data["likelihood"], data["consequence"]
    if not isinstance(likelihood, dict) or not isinstance(consequence, dict):
        r.error("'likelihood' and 'consequence' must be objects.")
        return
    columns = 0
    if "profiles" in likelihood:
        profiles = _dict(likelihood["profiles"])
        active = r.text(likelihood, "active_profile", "likelihood")
        if active is not None and active not in profiles:
            r.error(f"likelihood: the active profile {short(active)} is not in 'profiles'.")
        for name, p in profiles.items():
            where = f"likelihood, profile {short(name)}"
            if not isinstance(p, dict):
                r.error(f"{where} must be an object.")
                continue
            n = r.edges(p, "edges", where, 1)
            r.names(p, "labels", where, n)
            if name == active:
                columns = n
        if len(profiles) > 1:
            r.warn(f"There are {len(profiles)} likelihood profiles, and {short(active or '')} is active. Check that it is "
                   "the one the assessments were made with.")
    else:
        columns = r.edges(likelihood, "edges", "likelihood", 1)
        r.names(likelihood, "labels", "likelihood", columns)
    r.names(likelihood, "descriptions", "likelihood", columns)

    found = [k for k in consequence if re.fullmatch(r"edges_[a-z]{3}", k)]
    lines = 0
    if len(found) == 1:
        lines = r.edges(consequence, found[0], "consequence")
        r.names(consequence, f"{found[0][6:]}_labels", "consequence", lines)
        r.names(consequence, "descriptions", "consequence", lines)
    else:
        r.error("consequence: give the thresholds in one currency, e.g. 'edges_dkk'.")

    placed: Counter = Counter()
    rows = r.rows(data, "levels", "The file", key="name")
    for name, level in rows:
        where = f"Level {short(name)}"
        scores = level.get("scores")
        if not isinstance(scores, list) or not scores or not all(type(s) is int for s in scores):
            r.error(f"{where}: 'scores' must be a list of whole numbers.")
            scores = []
        placed.update(scores)
        for key in ("color", "text"):
            color = r.text(level, key, where, required=False)
            if color is not None and not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
                r.error(f"{where}: {short(color)} must be a colour such as #C00000.")
        r.show(name, "", "scores " + ", ".join(str(s) for s in scores[:30]))
    # The size is limited, so a very long list of thresholds cannot make an enormous table.
    if columns > 20 or lines > 20:
        r.error("A scale can have at most 20 levels each way.")
    elif columns and lines:
        possible = {a * b for a in range(1, columns + 1) for b in range(1, lines + 1)}
        missing = sorted(possible - placed.keys())
        if missing:
            r.error(f"No level has the score {several([str(s) for s in missing])}.")
        impossible = sorted(placed.keys() - possible)
        if impossible:
            r.warn(f"These scores are not possible: {several([str(s) for s in impossible])}.")
        appetite = data.get("risk_appetite_max_score")
        if appetite is not None and (type(appetite) is not int or not 0 <= appetite <= columns * lines):
            r.error(f"'risk_appetite_max_score' must be a whole number from 0 to {columns * lines}.")
        r.summary.append(("Size", f"{columns} x {lines}"))
    twice = sorted(s for s, n in placed.items() if n > 1)
    if twice:
        r.error(f"More than one level has the score {several([str(s) for s in twice])}.")
    r.summary.append(("Levels", str(len(rows))))
    r.notes.append("This does not change RiskMesh's own scale, its risk appetite or any assessment.")


def framework_name(data: Dict[str, Any]) -> Optional[str]:
    """The name a control framework gives itself, or None."""
    meta = data.get("framework")
    name = meta.get("name") if isinstance(meta, dict) else None
    return " ".join(name.split())[:100] if isinstance(name, str) and name.strip() else None


def _framework(data: Dict[str, Any], r: Report) -> None:
    from .frameworks import MAX_CONTROLS, MAX_ID, key
    meta = data.get("framework")
    if not isinstance(meta, dict):
        r.error("'framework' must be an object with the catalogue's name and, optionally, its version.")
    else:
        r.text(meta, "name", "The framework")
        r.text(meta, "version", "The framework", required=False)
    rows = r.rows(data, "controls", "The file")
    if len(rows) > MAX_CONTROLS:
        r.error(f"The catalogue has more than {MAX_CONTROLS:,} controls.")
    keys: Dict[str, str] = {}
    equivalents: Dict[str, List[str]] = {}
    themes: Counter = Counter()
    for control_id, c in rows:
        where = f"Control {short(control_id)}"
        if len(control_id) > MAX_ID:
            r.error(f"{where}: the number is longer than {MAX_ID} characters.")
        k = key(control_id)
        if k in keys and keys[k] != control_id:
            r.error(f"{short(keys[k])} and {short(control_id)} are the same reference (case, spaces and a "
                    "leading 'A.' do not count).")
        keys.setdefault(k, control_id)
        title = r.text(c, "title", where, required=False)
        theme = r.text(c, "theme", where, required=False)
        r.text(c, "description", where, required=False)
        for e in r.texts(c, "equivalents", where, required=False):
            equivalents.setdefault(key(e), []).append(control_id)
        themes[theme or "-"] += 1
        r.show(control_id, title or "", theme or "")
    bare = sorted(control_id for control_id in keys.values() if re.fullmatch(r"\d{1,2}\.\d{1,2}", control_id))
    if bare:
        r.warn(f"{len(bare)} numbers are only digits, such as {short(bare[0])}: a control of yours that refers to "
               f"ISO 27001 A.{bare[0]} would count here too. Give this framework's numbers a prefix, such as "
               f"CIS {bare[0]}, unless they are ISO 27001's.")
    clash = sorted(e for e in equivalents if e in keys)
    if clash:
        r.warn(f"{len(clash)} equivalents are also controls of this catalogue: {several(clash)}. A control of "
               "yours that refers to one counts towards both.")
    shared = sum(1 for ids in equivalents.values() if len(ids) > 1)
    if equivalents:
        r.notes.append(f"{len(equivalents)} equivalents (numbers in an older edition or another framework), "
                       f"{shared} of them shared by more than one control. A control of yours that refers to one "
                       "counts towards each control that lists it.")
    if rows and not any(isinstance(c.get("title"), str) and c["title"].strip() for _, c in rows):
        r.notes.append("The controls have no titles; write your own if you want them shown.")
    r.summary = [("Controls", str(len(rows))),
                 ("Themes", str(len([t for t in themes if t != "-"])))]
    r.notes.append("A catalogue changes no risk or calculation. It is what your controls' references are "
                   "compared with, in the coverage of the framework.")


def attack_name(data: Dict[str, Any]) -> Optional[str]:
    """The fixed name of an ATT&CK extract (one per domain), or None when it does not say its domain."""
    from .attack import DOMAINS, catalogue_name
    meta = data.get("attack")
    domain = meta.get("domain") if isinstance(meta, dict) else None
    return catalogue_name(domain) if isinstance(domain, str) and domain in DOMAINS else None


def _attack(data: Dict[str, Any], r: Report) -> None:
    from .attack import DOMAINS, EXTRACT_FORMAT, GROUP, MITIGATION, TACTIC, TECHNIQUE
    meta = data.get("attack")
    if not isinstance(meta, dict):
        r.error("'attack' must be an object with the catalogue's domain, version and date.")
        return
    if meta.get("format") != EXTRACT_FORMAT:
        r.error(f"This extract is format {short(meta.get('format'))[1:-1]}; RiskMesh reads format {EXTRACT_FORMAT}. "
                "Make it again from MITRE's file.")
    if not isinstance(meta.get("domain"), str) or meta["domain"] not in DOMAINS:
        r.error(f"'domain' must be one of {', '.join(DOMAINS)}.")
    if not isinstance(meta.get("version"), str) or not meta["version"].strip():
        r.warn("The catalogue does not say its version.")
    if not is_date(meta.get("modified")):
        r.warn("The catalogue does not say when it was last changed.")
    sha = meta.get("source_sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        r.error("'source_sha256' must be the SHA-256 of MITRE's file.")
    shortnames = set()
    for tid, t in r.rows(data, "tactics", "The file"):
        if not TACTIC.fullmatch(tid):
            r.error(f"{short(tid)} is not an ATT&CK tactic ID (e.g. TA0001).")
        r.text(t, "name", short(tid))
        name = r.text(t, "shortname", short(tid))
        if name:
            shortnames.add(name)
    techniques = r.rows(data, "techniques", "The file")
    known = {tid for tid, _ in techniques}
    revoked = deprecated = 0
    for tid, t in techniques:
        if not TECHNIQUE.fullmatch(tid):
            r.error(f"{short(tid)} is not an ATT&CK technique ID (e.g. T1566 or T1566.001).")
        name = r.text(t, "name", short(tid))
        tactics = r.texts(t, "tactics", short(tid), required=False)
        unknown = [x for x in tactics if shortnames and x not in shortnames]
        if unknown:
            r.warn(f"{short(tid)}: the tactics {several(unknown)} are not in the file.")
        if "." in tid and tid.split(".")[0] not in known:
            r.warn(f"{short(tid)} is a sub-technique of {tid.split('.')[0]}, which is not in the file.")
        revoked += bool(t.get("revoked"))
        deprecated += bool(t.get("deprecated"))
        new = t.get("replaced_by")
        if new is not None and (not isinstance(new, str) or new not in known):
            r.warn(f"{short(tid)} is replaced by {short(new)}, which is not in the file.")
        if not (t.get("revoked") or t.get("deprecated")):
            r.show(tid, name, ", ".join(tactics))
    for key, pattern, example in (("mitigations", MITIGATION, "M1032"), ("groups", GROUP, "G0034")):
        for xid, x in r.rows(data, key, "The file", required=False):
            if not pattern.fullmatch(xid):
                r.error(f"{short(xid)} is not an ATT&CK {key[:-1]} ID (e.g. {example}).")
            r.text(x, "name", short(xid))
            missing = [t for t in r.texts(x, "techniques", short(xid), required=False) if t not in known]
            if missing:
                r.warn(f"{short(xid)} names techniques that are not in the file: {several(missing)}.")
    active = len(known) - revoked - deprecated
    r.summary = [("Version", str(meta.get("version") or "-")), ("Tactics", str(len(shortnames))),
                 ("Techniques in use", str(active)), ("Revoked or deprecated", str(revoked + deprecated)),
                 ("Mitigations", str(len(_list(data.get("mitigations"))))),
                 ("Groups", str(len(_list(data.get("groups")))))]
    r.notes.append("The catalogue names and checks the ATT&CK IDs of threats, controls and actors, and shows the "
                   "techniques by tactic. It changes no figure. MITRE ATT&CK is a trademark of The MITRE "
                   "Corporation; the catalogue is MITRE's work, used under its terms of use.")
