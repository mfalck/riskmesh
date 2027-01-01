"""
The data contract: what each kind of row must hold, and the snapshot everything else is calculated from.

Plain dataclasses, so the package needs nothing RiskMesh does not. A row that does not fit is Quarantined, with where
it was, what it said and why. The snapshot's hash covers the rows, the settings and the day it is seen from: the same
hash and seed give the same figures.
"""

import re
from dataclasses import asdict, dataclass, field, fields
from datetime import date
from typing import Any, Dict, List, Optional, Type

from coremesh.audit import sha256

from riskmesh.domain.errors import ValidationError

SCHEMA_VERSION = 1
EXERCISE, CUSTOMER = "exercise", "customer"
SAFE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)")   # not possible as folder names on Windows


class ScopeError(ValidationError):
    """Data of one tenant, scope or kind met that of another: the run stops."""


@dataclass(frozen=True)
class Scope:
    """Whose data it is, and whether it is invented. Every run, folder and file belongs to exactly one."""
    tenant_id: str
    scope: str
    kind: str          # exercise | customer

    def __post_init__(self) -> None:
        for what, value in (("tenant", self.tenant_id), ("scope", self.scope)):
            if not SAFE_NAME.fullmatch(value) or RESERVED.fullmatch(value):
                raise ValidationError(f"The {what} must be small letters a-z, digits, - and _ (at most 63), "
                                      f"not {value!r}.")
        if self.kind not in (EXERCISE, CUSTOMER):
            raise ValidationError(f"The kind of data must be '{EXERCISE}' or '{CUSTOMER}'.")


@dataclass(frozen=True)
class Source:
    """Where a row came from."""
    file: str
    sha256: str
    sheet: str
    row: int


@dataclass(frozen=True)
class Quarantined:
    """One reason a row was not used. A row with three bad cells has three of these, and counts once."""
    file: str
    sheet: str
    row: int
    column: str
    raw_value: str
    reason: str


@dataclass(frozen=True)
class LossEvent:
    unit: str
    occurred_on: date
    amount: float                         # in the reporting currency
    source: Source
    id: Optional[str] = None
    risk: Optional[str] = None
    supplier: Optional[str] = None
    original_amount: Optional[float] = None
    original_currency: Optional[str] = None


@dataclass(frozen=True)
class SmeRating:
    """
    One expert's view of one risk. `measure` is what is rated: `score` (1-5), `frequency` (events a year) or `loss`
    (per event, reporting currency). low, likely and high are the values the expert is 5%, 50% and 95% sure to be above.
    """
    risk: str
    expert: str
    measure: str
    likely: float
    source: Source
    low: Optional[float] = None
    high: Optional[float] = None
    rated_on: Optional[date] = None
    basis: Optional[str] = None


@dataclass(frozen=True)
class CalibrationAnswer:
    """An expert's 5%, 50% and 95% values for a question whose answer became known."""
    expert: str
    question: str
    low: float
    likely: float
    high: float
    answer: float
    source: Source


@dataclass(frozen=True)
class Finding:
    id: str
    subject: str                          # what it is about: a control, supplier, contract, unit or risk
    source: Source
    title: str = ""
    severity: str = "MEDIUM"              # LOW | MEDIUM | HIGH | CRITICAL
    state: str = "OPEN"                   # OPEN | CLOSED
    kind: str = "FINDING"                 # FINDING | SLA_BREACH
    found_on: Optional[date] = None
    due: Optional[date] = None


@dataclass(frozen=True)
class Attestation:
    """A declaration about a supplier (ISAE 3402, SOC 2, a certificate): what it covers to, and what it leaves out."""
    supplier: str
    source: Source
    title: str = ""
    period_end: Optional[date] = None
    valid_until: Optional[date] = None    # None: not stated, which is not the same as valid
    carve_outs: List[str] = field(default_factory=list)
    cuecs: List[str] = field(default_factory=list)      # controls the supplier expects of the customer
    cuecs_followed_up: Optional[bool] = None            # None: nobody has said


@dataclass(frozen=True)
class Link:
    """`from_id` failing touches `to_id`. Links with the same `one_of` into a node: any one of them is enough."""
    from_id: str
    to_id: str
    source: Source
    from_kind: str = "other"
    to_kind: str = "other"
    one_of: Optional[str] = None
    chance: Optional[float] = None        # stated by a person, never estimated here


@dataclass(frozen=True)
class RiskRow:
    id: str
    name: str
    source: Source
    unit: Optional[str] = None


@dataclass(frozen=True)
class Coverage:
    """Whether losses were reported for a unit in a period. Without it, a quiet month and a missing one look alike."""
    unit: str
    start: date
    end: date
    covered: bool
    source: Source
    reason: Optional[str] = None


@dataclass(frozen=True)
class Correlation:
    risk_a: str
    risk_b: str
    coefficient: float
    source: Source


@dataclass(frozen=True)
class Override:
    """A person's answer to a flag. It takes the flag off the list of what is open; it never changes a figure."""
    rule: str
    subject: str
    reason: str
    approved_by: str
    valid_until: date
    source: Source


KINDS: Dict[str, Type[Any]] = {
    "losses": LossEvent, "ratings": SmeRating, "calibration": CalibrationAnswer, "findings": Finding,
    "attestations": Attestation, "links": Link, "risks": RiskRow, "coverage": Coverage,
    "correlations": Correlation, "overrides": Override,
}


@dataclass
class SheetReport:
    """What became of one sheet. read == accepted + quarantined, or the run stops."""
    file: str
    sheet: str
    kind: Optional[str]
    read: int = 0
    accepted: int = 0
    quarantined: int = 0
    columns: Dict[str, str] = field(default_factory=dict)     # field -> the heading it was read from
    unused: List[str] = field(default_factory=list)           # headings nothing was read from
    notes: List[str] = field(default_factory=list)


@dataclass
class Dataset:
    """The snapshot: everything that was accepted, everything that was not, and how it was read."""
    scope: Scope
    as_of: date
    currency: str
    settings: Dict[str, Any] = field(default_factory=dict)
    files: List[Dict[str, Any]] = field(default_factory=list)
    sheets: List[SheetReport] = field(default_factory=list)
    records: Dict[str, List[Any]] = field(default_factory=lambda: {k: [] for k in KINDS})
    quarantine: List[Quarantined] = field(default_factory=list)

    def check(self) -> None:
        """Every row is accounted for."""
        for s in self.sheets:
            rows = {q.row for q in self.quarantine if (q.file, q.sheet) == (s.file, s.sheet)}
            if s.read != s.accepted + s.quarantined or (s.kind and len(rows) != s.quarantined):
                raise RuntimeError(f"{s.file}, {s.sheet}: {s.read} rows read, {s.accepted} accepted and "
                                   f"{s.quarantined} in quarantine do not add up.")

    def to_dict(self) -> Dict[str, Any]:
        out = plain({"schema": SCHEMA_VERSION, **asdict(self)})
        assert isinstance(out, dict)
        return out

    def hash(self) -> str:
        return str(sha256(self.to_dict()))

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Dataset":
        if d.get("schema") != SCHEMA_VERSION:
            raise ValidationError("The snapshot was made by another version of mesh_erm_eval. Run ingest again.")
        try:
            return cls(Scope(**d["scope"]), date.fromisoformat(d["as_of"]), d["currency"], d["settings"], d["files"],
                       [SheetReport(**s) for s in d["sheets"]],
                       {k: [_record(c, r) for r in d["records"][k]] for k, c in KINDS.items()},
                       [Quarantined(**q) for q in d["quarantine"]])
        except (KeyError, TypeError, ValueError) as e:
            raise ValidationError(f"The snapshot cannot be read ({e}). Run ingest again.") from e


def _record(kind: Type[Any], d: Dict[str, Any]) -> Any:
    values = dict(d)
    for f in fields(kind):
        if f.name in values and values[f.name] is not None:
            if f.name == "source":
                values[f.name] = Source(**values[f.name])
            elif f.type in (date, Optional[date]):
                values[f.name] = date.fromisoformat(values[f.name])
    return kind(**values)


def plain(value: Any) -> Any:
    """JSON's own types: dates as YYYY-MM-DD."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value.isoformat() if isinstance(value, date) else value


def key(name: Any) -> str:
    """How two spellings of one name are compared: case and spaces do not count."""
    return " ".join(str(name).split()).casefold()
