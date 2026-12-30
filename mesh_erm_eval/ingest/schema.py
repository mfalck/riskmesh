"""
Which headings mean what. A sheet is recognised by its name or, failing that, by its columns; headings may be in
English or Danish and in any order. More can be added per file with --mapping.
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from riskmesh.domain.errors import ValidationError


@dataclass(frozen=True)
class Column:
    kind: str                      # text | name | number | amount | date | yes_no | chance | list | choice
    names: Tuple[str, ...]
    required: bool = False
    choices: Optional[Dict[str, str]] = None


SEVERITY = {"low": "LOW", "lav": "LOW", "medium": "MEDIUM", "moderate": "MEDIUM", "mellem": "MEDIUM",
            "middel": "MEDIUM", "high": "HIGH", "høj": "HIGH", "critical": "CRITICAL", "kritisk": "CRITICAL"}
STATE = {"open": "OPEN", "åben": "OPEN", "in progress": "OPEN", "i gang": "OPEN", "accepted": "OPEN",
         "accepteret": "OPEN", "closed": "CLOSED", "lukket": "CLOSED"}
FINDING = {"finding": "FINDING", "fund": "FINDING", "sla": "SLA_BREACH", "sla breach": "SLA_BREACH",
           "sla-brud": "SLA_BREACH", "sla_breach": "SLA_BREACH"}
MEASURE = {"score": "score", "1-5": "score", "frequency": "frequency", "frekvens": "frequency",
           "events a year": "frequency", "hændelser pr. år": "frequency", "loss": "loss", "tab": "loss",
           "tab pr. hændelse": "loss", "loss per event": "loss"}
NODES = ("unit", "process", "contract", "supplier", "subsupplier", "service", "control", "carve_out", "cuec", "risk",
         "other")
NODE = {**{n: n for n in NODES}, "enhed": "unit", "proces": "process", "kontrakt": "contract",
        "leverandør": "supplier", "underleverandør": "subsupplier", "subcontractor": "subsupplier",
        "ydelse": "service", "tjeneste": "service", "kontrol": "control", "carve-out": "carve_out", "risiko": "risk",
        "andet": "other"}

RISK = Column("name", ("risk", "risk id", "risiko", "risiko id", "risikonr", "risk no"), True)

SCHEMAS: Dict[str, Dict[str, Column]] = {
    "losses": {
        "unit": Column("name", ("unit", "business unit", "department", "enhed", "afdeling", "forretningsenhed"), True),
        "occurred_on": Column("date", ("date", "occurred on", "occurred", "event date", "timestamp", "dato",
                                       "hændelsesdato", "tidspunkt", "tidsstempel"), True),
        "amount": Column("amount", ("amount", "loss", "loss amount", "beløb", "tab", "tabsbeløb"), True),
        "currency": Column("text", ("currency", "valuta")),
        "id": Column("name", ("id", "event id", "loss id", "hændelse", "hændelses id", "nr", "no")),
        "risk": Column("name", RISK.names),
        "supplier": Column("name", ("supplier", "vendor", "leverandør")),
    },
    "ratings": {
        "risk": RISK,
        "expert": Column("name", ("expert", "sme", "assessor", "rated by", "ekspert", "fagperson", "vurderet af"), True),
        "measure": Column("choice", ("measure", "what", "mål", "måling", "hvad"), True, MEASURE),
        "low": Column("amount", ("low", "p5", "5%", "min", "lav", "mindst")),
        "likely": Column("amount", ("likely", "p50", "50%", "median", "most likely", "score", "sandsynlig",
                                    "mest sandsynlig", "vurdering"), True),
        "high": Column("amount", ("high", "p95", "95%", "max", "høj", "højst", "maks")),
        "currency": Column("text", ("currency", "valuta")),
        "rated_on": Column("date", ("rated on", "date", "assessed on", "dato", "vurderet den")),
        "basis": Column("text", ("basis", "reason", "rationale", "comment", "begrundelse", "grundlag", "kommentar")),
    },
    "calibration": {
        "expert": Column("name", ("expert", "sme", "ekspert", "fagperson"), True),
        "question": Column("name", ("question", "spørgsmål"), True),
        "low": Column("number", ("low", "p5", "5%", "lav"), True),
        "likely": Column("number", ("likely", "p50", "50%", "median", "sandsynlig"), True),
        "high": Column("number", ("high", "p95", "95%", "høj"), True),
        "answer": Column("number", ("answer", "actual", "outcome", "svar", "facit", "udfald"), True),
    },
    "findings": {
        "id": Column("name", ("id", "finding", "finding id", "key", "fund", "fund id", "nr", "no"), True),
        "subject": Column("name", ("subject", "about", "control", "supplier", "vedrører", "kontrol", "leverandør",
                                   "emne"), True),
        "title": Column("text", ("title", "description", "titel", "beskrivelse")),
        "severity": Column("choice", ("severity", "alvor", "alvorlighed"), False, SEVERITY),
        "state": Column("choice", ("state", "status", "tilstand"), False, STATE),
        "kind": Column("choice", ("kind", "type", "slags"), False, FINDING),
        "found_on": Column("date", ("found on", "found", "fundet", "fundet den", "date", "dato")),
        "due": Column("date", ("due", "deadline", "frist")),
    },
    "attestations": {
        "supplier": Column("name", ("supplier", "vendor", "leverandør", "underleverandør", "subsupplier"), True),
        "title": Column("text", ("title", "standard", "report", "declaration", "certificate", "titel", "erklæring",
                                 "certifikat")),
        "period_end": Column("date", ("period end", "period to", "periode slut", "periode til")),
        "valid_until": Column("date", ("valid until", "expires", "expiry", "gyldig til", "udløber", "udløb")),
        "carve_outs": Column("list", ("carve outs", "carve-outs", "carve out", "left out", "udeladt", "ikke omfattet")),
        "cuecs": Column("list", ("cuecs", "cuec", "user entity controls", "complementary user entity controls",
                                 "brugerkontroller", "kundens kontroller")),
        "cuecs_followed_up": Column("yes_no", ("cuecs followed up", "cuec followed up", "followed up", "cuec fulgt op",
                                               "fulgt op")),
    },
    "links": {
        "from_id": Column("name", ("from", "source", "depends on", "fra", "afhænger af"), True),
        "to_id": Column("name", ("to", "target", "touches", "til", "påvirker"), True),
        "from_kind": Column("choice", ("from kind", "from type", "fra type", "fra slags"), False, NODE),
        "to_kind": Column("choice", ("to kind", "to type", "til type", "til slags"), False, NODE),
        "one_of": Column("name", ("one of", "alternatives", "en af", "alternativer")),
        "chance": Column("chance", ("chance", "probability", "sandsynlighed")),
    },
    "risks": {
        "id": Column("name", ("id", *RISK.names), True),
        "name": Column("text", ("name", "title", "navn", "titel"), True),
        "unit": Column("name", ("unit", "business unit", "department", "enhed", "afdeling")),
    },
    "coverage": {
        "unit": Column("name", ("unit", "business unit", "enhed", "afdeling"), True),
        "start": Column("date", ("start", "from", "period start", "fra", "periode start"), True),
        "end": Column("date", ("end", "to", "period end", "til", "slut", "periode slut"), True),
        "covered": Column("yes_no", ("covered", "reported", "dækket", "indberettet"), True),
        "reason": Column("text", ("reason", "why", "årsag", "begrundelse")),
    },
    "correlations": {
        "risk_a": Column("name", ("risk a", "risiko a"), True),
        "risk_b": Column("name", ("risk b", "risiko b"), True),
        "coefficient": Column("number", ("coefficient", "correlation", "korrelation"), True),
    },
    "overrides": {
        "rule": Column("name", ("rule", "flag", "regel"), True),
        "subject": Column("name", ("subject", *RISK.names), True),
        "reason": Column("text", ("reason", "begrundelse"), True),
        "approved_by": Column("name", ("approved by", "godkendt af"), True),
        "valid_until": Column("date", ("valid until", "gyldig til"), True),
    },
}

SHEET_NAMES: Dict[str, Tuple[str, ...]] = {
    "losses": ("losses", "loss events", "historical losses", "tab", "tabshændelser", "historiske tab", "hændelser"),
    "ratings": ("ratings", "sme", "sme ratings", "assessments", "vurderinger", "sme vurderinger", "evalueringer"),
    "calibration": ("calibration", "kalibrering"),
    "findings": ("findings", "fund", "issues"),
    "attestations": ("attestations", "declarations", "reports", "erklæringer", "certifikater"),
    "links": ("links", "dependencies", "afhængigheder", "forbindelser"),
    "risks": ("risks", "risk register", "risici", "risikoregister"),
    "coverage": ("coverage", "dækning", "perioder"),
    "correlations": ("correlations", "korrelationer"),
    "overrides": ("overrides", "undtagelser", "godkendelser"),
}

TENANT = ("tenant", "tenant id", "kunde id", "customer id")

Mapping = Dict[str, Dict[str, str]]        # kind -> heading -> field


def bare(heading: Any) -> str:
    """A heading without case, punctuation and what is in brackets (its unit: "Beløb (t.kr.)")."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(heading))
    return " ".join(re.sub(r"[^\w%]+", " ", text.replace("_", " ")).split()).casefold()


def check_mapping(data: Dict[str, Any]) -> Mapping:
    """A mapping file: {"losses": {"Brutto ekskl. moms": "amount"}}."""
    for kind, columns in data.items():
        if kind not in SCHEMAS or not isinstance(columns, dict):
            raise ValidationError(f"The mapping has an unknown kind of sheet: {kind!r}. Known: {', '.join(SCHEMAS)}.")
        for heading, name in columns.items():
            if name not in SCHEMAS[kind]:
                raise ValidationError(f"The mapping sends {heading!r} to {name!r}, which {kind} does not have. "
                                      f"It has: {', '.join(SCHEMAS[kind])}.")
    return data


def match(headings: List[Any], kind: str, mapping: Mapping) -> Tuple[Dict[str, int], List[str]]:
    """({field: column}, problems). A mapped heading goes before a known one; two columns for a field is a problem."""
    own = {bare(h): f for h, f in mapping.get(kind, {}).items()}
    known = {bare(n): f for f, c in reversed(list(SCHEMAS[kind].items())) for n in c.names}
    found: Dict[str, List[int]] = {}
    by_mapping: Dict[str, List[int]] = {}
    for i, h in enumerate(headings):
        if h is None or not bare(h):
            continue
        if bare(h) in own:
            by_mapping.setdefault(own[bare(h)], []).append(i)
        elif bare(h) in known:
            found.setdefault(known[bare(h)], []).append(i)
    found.update(by_mapping)
    problems = [f"several columns can be {f}: " + ", ".join(repr(str(headings[i])) for i in at)
                for f, at in found.items() if len(at) > 1]
    return {f: at[0] for f, at in found.items()}, problems


def kind_of(sheet: str, rows: List[List[Any]], mapping: Mapping) -> Tuple[Optional[str], int, List[str]]:
    """(kind, index of the heading row, problems): by the sheet's name, else by its columns."""
    named = next((k for k, names in SHEET_NAMES.items() if bare(sheet) in names), None)
    best: List[Tuple[int, int, int, str]] = []
    for kind in [named] if named else list(SCHEMAS):
        need = {f for f, c in SCHEMAS[kind].items() if c.required}
        for at, row in enumerate(rows[:20]):
            got = set(match(row, kind, mapping)[0])
            if named or need <= got:
                best.append((len(got & need), len(got), -at, kind))
    best = sorted((b for b in best if b[1]), reverse=True)
    if not best:
        return named, 0, ["no row with headings was found"] if named else ["not a kind of sheet that is known"]
    top = best[0]
    others = sorted({b[3] for b in best if b[:2] == top[:2] and b[3] != top[3]})
    if others:
        return None, 0, ["can be " + " or ".join(sorted([top[3], *others])) + ": name the sheet after what it holds"]
    return top[3], -top[2], []
