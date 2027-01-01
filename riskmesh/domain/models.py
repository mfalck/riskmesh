"""
Domain entities. Plain dataclasses with no knowledge of storage or presentation.

Relations are stored as IDs on the referring side (see REFERENCES), so every
backend can persist them the same way and the service layer can check them.
"""

from dataclasses import MISSING, asdict, dataclass, field, fields
from typing import Any, Callable, ClassVar, Dict, List, Optional
from uuid import uuid4

ORGANIZATION_TYPES = ("COMPANY", "DEPARTMENT", "SUBSIDIARY", "SUPPLIER")
CONTROL_TYPES = ("PREVENTIVE", "DETECTIVE", "CORRECTIVE", "DIRECTIVE")
IMPLEMENTATION_STATUSES = ("PLANNED", "IN_PROGRESS", "IMPLEMENTED", "RETIRED")
RISK_EVENT_TYPES = ("INCIDENT", "NEAR_MISS", "AUDIT_FINDING")
RISK_EVENT_STATUSES = ("OPEN", "INVESTIGATING", "CLOSED")
CONTROL_EVENT_TYPES = ("TEST", "REVIEW", "AUDIT")
CONTROL_EVENT_STATUSES = ("PASSED", "FAILED", "PARTIAL", "IN_PROGRESS")
TEST_DIMENSIONS = ("OPERATING_EFFECTIVENESS", "DESIGN", "IMPLEMENTATION")
SERVICE_CRITICALITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
SUPPLIER_TIERS = ("CRITICAL", "IMPORTANT", "STANDARD")
# regimes a customer is subject to; they decide what the customer will ask of us
REGULATIONS = ("NIS2_ESSENTIAL", "NIS2_IMPORTANT", "DORA", "CER", "GDPR", "OTHER")
INCIDENT_STATUSES = ("OPEN", "CONTAINED", "RESOLVED", "CLOSED")
OBJECTIVE_CRITICALITIES = ("MISSION_CRITICAL", "IMPORTANT", "SUPPORTING")
ORG_EVENT_TYPES = ("REGISTERED", "CREATED", "RENAMED", "MOVED", "CHANGED", "SPLIT", "MERGED", "REORGANISED",
                   "CLOSED", "REOPENED", "DELETED")
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")  # most severe first
FINDING_SOURCES = ("AUDIT", "ISAE3402", "PENTEST", "INTERNAL", "SUPPLIER", "OTHER")
FINDING_STATUSES = ("OPEN", "IN_PROGRESS", "CLOSED", "ACCEPTED")
IMPORT_KINDS = ("vulnerability_scan", "findings", "reference_data", "assessment_sheet", "assurance_report")
THREAT_ACTOR_TYPES = ("CRIMINAL", "STATE", "INSIDER", "HACKTIVIST", "COMPETITOR", "ACCIDENTAL", "OTHER")
WEAKNESS_TYPES = ("TECHNICAL", "PROCESS", "PEOPLE", "SUPPLIER", "PHYSICAL")
TREATMENTS = ("MITIGATE", "ACCEPT", "TRANSFER", "AVOID")
ACCEPTANCE_PARTIES = ("INTERNAL", "CUSTOMER", "REGULATOR")   # who accepts a risk; none stands for another
POLICY_STATUSES = ("IN_FORCE", "PROPOSED")     # insurance: in the net figures, or an alternative
KRI_METRICS = ("patched_within_days", "open_vulnerability_age", "open_vulnerabilities", "open_findings",
               "overdue_findings", "finding_recurrence", "manual", "known_exploited_open", "expected_exploited")


def new_id() -> str:
    return str(uuid4())


@dataclass
class Entity:
    kind: ClassVar[str] = "entity"
    # the name of a list of them: the key in exports and backups, and the SQL table. kind + "s" unless a
    # subclass sets it, e.g. "weaknesses". It must never change for an existing type, or old files are unreadable.
    collection: ClassVar[str] = "entities"

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "collection" not in cls.__dict__:
            cls.collection = cls.kind + "s"
    id: str = field(default_factory=new_id, kw_only=True)
    created_at: Optional[str] = field(default=None, kw_only=True)  # ISO timestamps, set by the service
    updated_at: Optional[str] = field(default=None, kw_only=True)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]):
        """
        Builds the entity from stored data. Unknown keys are ignored; missing
        or null values of fields with a default get that default. That is what
        makes adding a field to the model a safe, automatic migration for data
        written by an older version (JSON file, Neo4j node, new SQL column).
        """
        values = {}
        for f in fields(cls):
            if f.name in data and data[f.name] is not None:
                values[f.name] = data[f.name]
            elif f.name in data and f.default is MISSING and f.default_factory is MISSING:
                values[f.name] = None  # required field stored as null: let validation report it
        return cls(**values)

    @classmethod
    def field_names(cls) -> List[str]:
        return [f.name for f in fields(cls)]


@dataclass
class BusinessUnit(Entity):
    kind: ClassVar[str] = "business_unit"
    name: str
    description: Optional[str] = None
    parent_id: Optional[str] = None
    code: Optional[str] = None
    organization_type: str = "DEPARTMENT"
    risk_owner_id: Optional[str] = None
    delegate_ids: List[str] = field(default_factory=list)
    # for a legal entity (the top company): what customers' DORA registers ask about us
    lei: Optional[str] = None                    # Legal Entity Identifier, 20 characters
    country: Optional[str] = None                # ISO country code, e.g. "DK"
    # given by RiskMesh, unique, never changed and never reused ("BU-0012"); `code` is your own org. number
    # (e.g. from SAP or HR), unique among the units that exist. The id (a GUID) is what everything links to
    number: Optional[str] = None
    closed_on: Optional[str] = None              # ISO date from which the unit no longer exists (it is kept)
    dimension_node_ids: List[str] = field(default_factory=list)  # matrix: e.g. its product, project, country


@dataclass
class OrgDimension(Entity):
    """A way to look across the line organisation (matrix): product, project, geography, legal entity ..."""
    kind: ClassVar[str] = "org_dimension"
    name: str
    description: Optional[str] = None
    # it places accountability (e.g. a function such as security, or a product): each risk then has
    # exactly one owner in it (Risk.structure_owner_ids, or the owner of the risk's value in it)
    accountable: bool = False


@dataclass
class OrgNode(Entity):
    """One value of a dimension, e.g. "Denmark" below "Nordics". Units belong to nodes."""
    kind: ClassVar[str] = "org_node"
    name: str
    dimension_id: str
    parent_id: Optional[str] = None
    code: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


@dataclass
class OrgEvent(Entity):
    """
    One change to the organisation, with the date it took effect. Only ever
    added. `states` holds each affected unit as it was after the change, so
    the organisation on any date can be rebuilt. The ids are kept as plain
    values: the history of a deleted unit stays.
    """
    kind: ClassVar[str] = "org_event"
    event_type: str
    effective_date: str
    seq: int
    unit_ids: List[str] = field(default_factory=list)
    states: Dict[str, Any] = field(default_factory=dict)
    predecessor_ids: List[str] = field(default_factory=list)
    successor_ids: List[str] = field(default_factory=list)
    note: Optional[str] = None


@dataclass
class NumberSeries(Entity):
    """The highest number given out, so that numbers of deleted units are never reused."""
    kind: ClassVar[str] = "number_series"
    last_number: int = 0


@dataclass
class Asset(Entity):
    kind: ClassVar[str] = "asset"
    name: str
    asset_type: str  # e.g. "physical", "virtual", "information"
    business_unit_id: str
    description: Optional[str] = None
    criticality: Optional[str] = None  # e.g. "low", "medium", "high", "critical"
    value: Optional[float] = None


@dataclass
class Person(Entity):
    kind: ClassVar[str] = "person"
    name: str
    title: Optional[str] = None
    email: Optional[str] = None


@dataclass
class Risk(Entity):
    """
    A quantified risk. `frequency` and `impact` are distribution specs
    (see risk_model.py) for the inherent risk; the optional residual_*
    specs describe the risk after controls. Qualitative 1-5 scores are
    derived from these specs, never stored.
    """
    kind: ClassVar[str] = "risk"
    name: str
    business_unit_id: str
    frequency: Dict[str, Any]
    impact: Dict[str, Any]
    description: Optional[str] = None
    category: Optional[str] = None  # risk type, e.g. "cyber", "operational"
    asset_ids: List[str] = field(default_factory=list)
    owner_id: Optional[str] = None
    residual_frequency: Optional[Dict[str, Any]] = None
    residual_impact: Optional[Dict[str, Any]] = None
    service_ids: List[str] = field(default_factory=list)    # services the risk can disrupt
    supplier_ids: List[str] = field(default_factory=list)   # suppliers the risk comes from
    # How long one event takes the linked services down (hours, same spec formats as impact).
    # With it, each event also costs the services' own hourly cost and the customers' penalties,
    # all driven by the same duration (common shock, see consequences.py).
    outage_hours: Optional[Dict[str, Any]] = None
    residual_outage_hours: Optional[Dict[str, Any]] = None
    # the share of the events that take the services down (the others cost only their ordinary loss), e.g. a
    # compromised supplier that is also down in half of the cases. 1: every event
    outage_share: float = 1.0
    # which categories of observed events and public benchmarks are evidence for this risk
    # (e.g. ["data breach", "phishing"]); the risk's own category always counts too
    evidence_categories: List[str] = field(default_factory=list)
    # where the estimates come from: "data", "elicitation" (structured expert judgement) or "judgement";
    # it sets how uncertain they are (domain/uncertainty.py) unless estimate_uncertainty says it
    estimate_source: Optional[str] = None
    # the risk's own factors of uncertainty: {"frequency": k, "loss": k}, the true value between the
    # estimate divided by k and times k with 90% probability
    estimate_uncertainty: Dict[str, float] = field(default_factory=dict)
    # the shared basis of the estimates: the expert, workshop or benchmark they come from. Risks with the same
    # basis are wrong together when it is wrong (domain/uncertainty.py), which widens the range of the total
    estimate_basis: Optional[str] = None
    # the scenarios (ids in the reference data) this risk describes; the scenario overlap reference data then
    # shows risks that may describe the same loss and so count twice in the totals (for review only)
    scenario_ids: List[str] = field(default_factory=list)
    objective_ids: List[str] = field(default_factory=list)   # objectives this risk threatens directly
    threat_ids: List[str] = field(default_factory=list)      # what could happen (docs/THREATS.md)
    weakness_ids: List[str] = field(default_factory=list)    # why it could succeed here
    # how it grows over several years (docs/HORIZON.md, domain/horizon.py): a path or growth rate on the
    # frequency, events from the arrival of one of its threats, or exposure lost then. Only the
    # multi-year projection uses it; the one-year figures do not.
    horizon: Optional[Dict[str, Any]] = None
    # where it was read from: an organisation's own assessment sheet (services/sheet_import.py)
    sheet_source: Optional[Dict[str, Any]] = None
    # its own place in the matrix, at most one value per dimension: e.g. the project where line and project
    # meet. It takes the place of the values the risk would otherwise have through its unit in that dimension.
    dimension_node_ids: List[str] = field(default_factory=list)
    # how it was assessed: "quantitative" (the specs above, entered directly) or a method plugin such as
    # "iso27005" or "fair" whose inputs are kept here and from which the specs above are derived
    method: str = "quantitative"
    method_inputs: Dict[str, Any] = field(default_factory=dict)
    # what implemented controls do on top of the method's figures after controls, by control id:
    # {"name", "frequency": factor, "impact": factor, "date", "included": True when it is already in the
    # assessment (then both factors are 1)}
    method_adjustments: Dict[str, Any] = field(default_factory=dict)
    # the kinds of events under the risk, each with its own frequency and loss per event (see events.py):
    # {"id", "name", "description", "frequency", "impact", "residual_frequency", "residual_impact"}. With
    # events, the four specs above are derived from them; without, the risk is its own single event.
    events: List[Dict[str, Any]] = field(default_factory=list)
    # True: the events' estimates are of today, after the implemented controls; the figures before controls
    # are derived from them and the controls' effects (each time the risk is saved), never estimated apart
    estimates_after_controls: bool = False
    # its owner in each other structure that places accountability, by dimension id: {dimension id: person
    # id}. `owner_id` is its owner in the line. One owner per structure, so nothing is owned twice
    structure_owner_ids: Dict[str, str] = field(default_factory=dict)
    # consequences that are not money (safety, environment, reputation ...), see nonmonetary.py:
    # [{"scale_id", "level", "probability": chance per event}], at most one per scale
    non_monetary: List[Dict[str, Any]] = field(default_factory=list)
    # the last decision on what its observed events say about the estimate (services/evidence.py):
    # {"decision": "kept" | "applied", "reason", "date", "by", "events", "last_event", "current_rate",
    # "interval"}. It keeps the risk off the review list until new events are recorded. Not an input.
    calibration_review: Optional[Dict[str, Any]] = None
    # why the estimate after controls stands although the implemented controls contradict it (services/decisions.py):
    # {"reason", "by", "date", "after_controls", "implied_by_controls"}. It holds only for those figures: when either
    # has moved, the risk is contradicted again. Not an input.
    residual_explanation: Optional[Dict[str, Any]] = None
    # what is done about it (TREATMENTS) and why, and when it was and will be reviewed (services/acceptance.py).
    # Not inputs: no figure depends on them.
    treatment: Optional[str] = None
    treatment_reason: Optional[str] = None
    last_reviewed: Optional[str] = None
    next_review: Optional[str] = None


@dataclass
class ConsequenceScale(Entity):
    """
    A scale for consequences that are not money, e.g. safety or reputation: a written description of
    each level (the first is level 1), and the amount the organisation would be willing to pay to
    avoid a consequence at that level. The amount is `base_amount` at level 1 and rises by `factor`
    from level to level. It is a penalty for weighing risks, never money that is lost.
    """
    kind: ClassVar[str] = "consequence_scale"
    name: str
    levels: List[str] = field(default_factory=list)
    base_amount: float = 100_000.0
    factor: float = 3.0
    description: Optional[str] = None


@dataclass
class Supplier(Entity):
    """
    A third party we depend on. `subcontractor_ids` are its own suppliers
    (our fourth parties), so a failure can be traced down the chain.
    """
    kind: ClassVar[str] = "supplier"
    name: str
    tier: str = "STANDARD"                       # CRITICAL | IMPORTANT | STANDARD
    description: Optional[str] = None
    country: Optional[str] = None
    owner_id: Optional[str] = None               # who manages the relationship
    contract_start: Optional[str] = None         # ISO dates
    contract_end: Optional[str] = None
    next_review: Optional[str] = None
    processes_personal_data: bool = False
    data_locations: List[str] = field(default_factory=list)   # e.g. ["DK", "EU"]
    certifications: List[str] = field(default_factory=list)   # e.g. ["ISO 27001", "ISAE 3402"]
    exit_plan: bool = False
    # the exit plan as data (DORA art. 28(8)): how long leaving takes, what it costs, to what, and when it was
    # last tested
    exit_weeks: Optional[float] = None
    exit_cost: Optional[float] = None
    exit_alternative: Optional[str] = None
    exit_tested: Optional[str] = None            # ISO date
    subcontractor_ids: List[str] = field(default_factory=list)
    lei: Optional[str] = None                    # Legal Entity Identifier (DORA register of information)
    company_number: Optional[str] = None         # national registration number, e.g. CVR
    parent_company: Optional[str] = None         # ultimate parent, if part of a group


@dataclass
class Service(Entity):
    """Something we deliver to customers, the systems it runs on and the suppliers it needs."""
    kind: ClassVar[str] = "service"
    name: str
    business_unit_id: str                        # who delivers it
    description: Optional[str] = None
    criticality: str = "MEDIUM"                  # CRITICAL | HIGH | MEDIUM | LOW
    owner_id: Optional[str] = None
    asset_ids: List[str] = field(default_factory=list)
    supplier_ids: List[str] = field(default_factory=list)
    # of supplier_ids, those that back each other up: the service survives the failure of one of them while
    # another works (after failover_hours). A subcontractor they share takes them all down
    redundant_supplier_ids: List[str] = field(default_factory=list)
    # more groups of suppliers that back each other up, apart from redundant_supplier_ids (e.g. two clouds,
    # and two network providers): a supplier is only replaced by another of its own group
    redundancy_groups: List[List[str]] = field(default_factory=list)
    failover_hours: Optional[float] = None       # the outage while it switches to the other supplier
    # the chance (0 to 1) that the switch does not work when it is needed, for whatever reason: the same cause
    # hits the backup too, it was never tested, it lacks capacity. The outage then lasts its full time.
    # None: not judged, and counted as 0
    failover_failure: Optional[float] = None
    rto_hours: Optional[float] = None            # recovery time objective
    rpo_hours: Optional[float] = None            # recovery point objective
    # how long it may be down (the maximum tolerable disruption; DORA's impact tolerance), and the chance a
    # year of an outage beyond it that is accepted. See domain/tolerance.py
    tolerance_hours: Optional[float] = None
    tolerance_probability: Optional[float] = None
    outage_cost_per_hour: Optional[float] = None  # our own cost while it is down (staff, recovery, lost sales)
    ict_service_type: Optional[str] = None       # e.g. "Cloud hosting (IaaS)", as customers' DORA registers ask
    data_locations: List[str] = field(default_factory=list)   # where its data is stored and processed


@dataclass
class Customer(Entity):
    """
    A customer, the services it uses and what its regulation and contract
    demand of us (DORA: whether we support a critical or important function).
    """
    kind: ClassVar[str] = "customer"
    name: str
    sector: Optional[str] = None                 # e.g. "municipal", "energy", "finance"
    regulations: List[str] = field(default_factory=list)
    service_ids: List[str] = field(default_factory=list)
    critical_function: bool = False
    account_owner_id: Optional[str] = None
    contract_start: Optional[str] = None
    contract_end: Optional[str] = None
    contract_value: Optional[float] = None       # per year
    notification_hours: Optional[float] = None   # contractual deadline for telling them about an incident
    audit_rights: bool = False
    exit_support: bool = False
    notes: Optional[str] = None
    # Contractual penalty (or service credit) for an outage: per hour beyond the grace period, up to the cap
    penalty_per_hour: Optional[float] = None
    penalty_grace_hours: Optional[float] = None
    penalty_cap: Optional[float] = None          # per event
    # the most it can get in penalties in a year, over all outages (e.g. a share of the contract value)
    penalty_annual_cap: Optional[float] = None
    # what an outage costs the customer itself per hour (for the customer's own perspective)
    own_loss_per_outage_hour: Optional[float] = None


@dataclass
class Incident(Entity):
    """
    An incident as it happens: when we became aware of it, what it hits, and
    whom we have told. The deadlines (NIS2 reporting, each affected customer's
    contractual notification) are derived, never stored; `notifications`
    records when each was met: {"nis2:early_warning": "2026-11-27T14:05", ...}.
    Times are local, "YYYY-MM-DDTHH:MM".
    """
    kind: ClassVar[str] = "incident"
    title: str
    detected_at: str
    status: str = "OPEN"
    description: Optional[str] = None
    service_ids: List[str] = field(default_factory=list)     # services affected
    supplier_ids: List[str] = field(default_factory=list)    # suppliers where it started
    risk_id: Optional[str] = None                            # the risk that materialised
    owner_id: Optional[str] = None
    nis2_significant: Optional[bool] = None                  # None = not yet assessed
    resolved_at: Optional[str] = None
    root_cause: Optional[str] = None
    financial_impact: Optional[float] = None
    notifications: Dict[str, str] = field(default_factory=dict)


@dataclass
class ThreatActor(Entity):
    """Who could attack or cause harm, e.g. a ransomware group or a careless insider (docs/THREATS.md)."""
    kind: ClassVar[str] = "threat_actor"
    name: str
    actor_type: str = "CRIMINAL"                 # THREAT_ACTOR_TYPES
    motivation: Optional[str] = None             # e.g. "money", "espionage"
    capability: Optional[int] = None             # 1 (opportunist) .. 5 (most capable)
    attack_group_id: Optional[str] = None        # the MITRE ATT&CK group it matches, e.g. "G0034"
    description: Optional[str] = None


@dataclass
class Threat(Entity):
    """
    What could happen, e.g. "Ransomware through phishing": who is behind it and the MITRE ATT&CK
    techniques it uses. Risks name the threats they come from (Risk.threat_ids).
    """
    kind: ClassVar[str] = "threat"
    name: str
    actor_ids: List[str] = field(default_factory=list)
    technique_ids: List[str] = field(default_factory=list)   # e.g. ["T1566.001", "T1486"]
    description: Optional[str] = None
    # when it becomes real, for the multi-year horizon: {"p10": 2032, "p90": 2045, "as_of": 2026, "source": ...}
    # (docs/HORIZON.md). Every risk that names the threat shares the same arrival year.
    arrival: Optional[Dict[str, Any]] = None


@dataclass
class Weakness(Entity):
    """
    Why a threat could succeed here, e.g. "No MFA on the VPN". Not a scan finding: those are
    Vulnerability. A weakness may name the CVEs it covers, so the scan findings with them show with it.
    """
    kind: ClassVar[str] = "weakness"
    collection: ClassVar[str] = "weaknesses"
    name: str
    weakness_type: str = "TECHNICAL"             # WEAKNESS_TYPES
    asset_ids: List[str] = field(default_factory=list)
    cves: List[str] = field(default_factory=list)            # e.g. ["CVE-2024-3400"]
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


@dataclass
class Objective(Entity):
    """
    Something the organisation must achieve, e.g. "Keep the citizen portal
    available 99.9%" or "Deliver meter data to the energy market on time".
    Risks threaten it directly (Risk.objective_ids) or by disrupting the
    services that deliver it. The tolerance says how much loss against the
    objective is acceptable: at most `tolerance_probability` chance per year
    of losing more than `tolerance_loss`.
    """
    kind: ClassVar[str] = "objective"
    name: str
    criticality: str = "IMPORTANT"               # MISSION_CRITICAL | IMPORTANT | SUPPORTING
    description: Optional[str] = None
    business_unit_id: Optional[str] = None       # None: an objective of the whole organisation
    owner_id: Optional[str] = None
    service_ids: List[str] = field(default_factory=list)   # services that deliver it
    kpi: Optional[str] = None                    # how achievement is measured, e.g. "availability >= 99.9%"
    target_date: Optional[str] = None
    tolerance_loss: Optional[float] = None
    tolerance_probability: Optional[float] = None


@dataclass
class Observation(Entity):
    """
    Something that actually happened, as data: one event or a count of them
    (e.g. "12 phishing incidents in March"). Its level follows from what it
    names: a supplier, a business unit, or neither (the whole group).
    Used to check and calibrate the estimates of the risks it is evidence for.
    """
    kind: ClassVar[str] = "observation"
    date: str                                   # ISO date of the event (or the end of the period counted)
    category: str                               # e.g. "data breach", "security incident"
    count: int = 1
    loss: Optional[float] = None                # total loss of these events, if known
    business_unit_id: Optional[str] = None
    supplier_id: Optional[str] = None
    risk_id: Optional[str] = None               # when it is known which risk it was
    description: Optional[str] = None
    source: Optional[str] = None                # e.g. "incident log", "insurance claims 2025"
    # how long the outage lasted, in hours per event (the average when several): calibrates the risk's
    # outage duration and backtests what the model says such an outage costs against `loss`
    outage_hours: Optional[float] = None
    # of the loss, what was paid to customers as penalties or service credits
    penalties_paid: Optional[float] = None


@dataclass
class Benchmark(Entity):
    """
    A public figure for organisations like ours, e.g. from a national
    statistics office, a data protection authority or an industry report:
    how often an event happens per year and/or what one costs. `weight` says
    how much it counts: in years of our own data for the frequency, in
    observed events for the loss.
    """
    kind: ClassVar[str] = "benchmark"
    name: str
    category: str
    source: Optional[str] = None                # citation or URL
    year: Optional[int] = None
    events_per_year: Optional[float] = None     # for an organisation like ours
    loss_p10: Optional[float] = None            # per event
    loss_p90: Optional[float] = None
    weight: float = 1.0
    notes: Optional[str] = None


@dataclass
class Driver(Entity):
    """
    A common cause behind several risks: "patch and access hygiene", "economic
    downturn", "hosting platform stability". Its `level` scales the risks it
    drives (1 = as estimated; 0.7 = 30% better, 1.5 = 50% worse), which is how
    interventions are tried out. `uncertainty` is how much it varies from year
    to year: the multiplier in a bad year (1 in 10), e.g. 1.5. A bad year of the
    driver is a bad year for every risk it drives, so the risks move together
    for a reason - applied by the Monte Carlo engine.
    """
    kind: ClassVar[str] = "driver"
    name: str
    description: Optional[str] = None
    owner_id: Optional[str] = None
    level: float = 1.0
    uncertainty: float = 1.0                     # P90 of the yearly multiplier (1 = no variation)
    indicator: Optional[str] = None              # what is measured, e.g. "% of critical patches within 14 days"
    # what controls kept in AssuranceMesh have multiplied the level by, by control id, so it can be taken back when one
    # does not count. Emptied when somebody sets the level: it is then no longer known what of it is theirs.
    moved_by: Dict[str, float] = field(default_factory=dict)


@dataclass
class DriverEffect(Entity):
    """
    How strongly a driver moves a risk: elasticities. With sensitivity 1 the
    frequency doubles when the driver doubles; 0.5 is a weaker link, 2 a
    stronger one, 0 none.
    """
    kind: ClassVar[str] = "driver_effect"
    driver_id: str
    risk_id: str
    frequency_sensitivity: float = 1.0
    impact_sensitivity: float = 0.0
    rationale: Optional[str] = None


@dataclass
class Scenario(Entity):
    """
    A named "what if the world turns": drivers at other levels ("economic climate
    1.5"), risks hit harder ({"<risk id>": {"frequency": 3, "impact": 1.5}}),
    and optionally an outage of a supplier or service for a number of hours.
    Evaluated against today on the total, the appetite and the objectives.
    """
    kind: ClassVar[str] = "scenario"
    name: str
    description: Optional[str] = None
    driver_levels: Dict[str, float] = field(default_factory=dict)          # driver id -> level
    risk_factors: Dict[str, Dict[str, float]] = field(default_factory=dict)  # risk id -> {"frequency", "impact"}
    outage_supplier_id: Optional[str] = None
    outage_service_id: Optional[str] = None
    outage_hours: Optional[float] = None
    likelihood: Optional[str] = None             # free text, e.g. "plausible within 5 years"


@dataclass
class Correlation(Entity):
    """
    How strongly two risks tend to have bad years together, from -1 to 1.
    Applied by the Monte Carlo engine as a rank (Gaussian copula) correlation
    between the risks' annual losses; each risk's own distribution is unchanged.
    """
    kind: ClassVar[str] = "correlation"
    risk_a_id: str
    risk_b_id: str
    coefficient: float
    rationale: Optional[str] = None


@dataclass
class Appetite(Entity):
    """
    Risk appetite as a tolerance curve: for each loss, the highest acceptable
    probability that the annual loss exceeds it. For the whole organisation,
    or one business unit including its children.
    """
    kind: ClassVar[str] = "appetite"
    name: str
    business_unit_id: Optional[str] = None   # None: the whole organisation
    points: List[Dict[str, float]] = field(default_factory=list)   # [{"loss": .., "probability": ..}]
    statement: Optional[str] = None
    owner_id: Optional[str] = None


# [integration] max_proof_age_days: how old the last proof that a control ran may be, by how often it runs. A quarterly one
# that ran on the first day of one quarter and the last of the next has half a year between. The others have no limit but
# that of the conclusion.
MAX_PROOF_AGE_DAYS = {"CONTINUOUS": 90, "DAILY": 90, "WEEKLY": 90, "MONTHLY": 90, "QUARTERLY": 185, "HALF_YEARLY": 365}
FREQUENCIES = (*MAX_PROOF_AGE_DAYS, "YEARLY", "AD_HOC")


@dataclass
class Control(Entity):
    kind: ClassVar[str] = "control"
    name: str
    business_unit_id: str
    description: Optional[str] = None
    control_type: str = "PREVENTIVE"
    implementation_status: str = "PLANNED"
    effectiveness_rating: Optional[int] = None  # 1 (weak) .. 5 (strong)
    owner_id: Optional[str] = None
    risk_ids: List[str] = field(default_factory=list)
    # what it costs and what it does, for decisions (see domain/decisions.py)
    implementation_cost: Optional[float] = None  # one-off
    annual_cost: Optional[float] = None          # running cost per year
    lifetime_years: float = 3.0                  # the implementation cost is spread over this
    frequency_reduction: Optional[float] = None  # share of events it prevents, 0-0.99
    impact_reduction: Optional[float] = None     # share of the loss per event it removes, 0-0.99
    driver_id: Optional[str] = None              # a driver it improves, e.g. patch automation -> patch hygiene
    driver_reduction: Optional[float] = None     # share it lowers that driver's level by, 0-0.9
    iso_refs: List[str] = field(default_factory=list)  # ISO/IEC 27001:2022 Annex A controls, e.g. ["A.8.8"]
    failure_rate: Optional[float] = None         # share of the time it does not work (from tests and findings)
    # FAIR-CAM's loss event controls: how soon it detects an incident (a detective control) and how soon it
    # contains it and restores the service once detected (a corrective one), in hours, when it works. Together
    # they limit how long an outage of its risks lasts (services/significance.py, response_times)
    detection_hours: Optional[float] = None
    response_hours: Optional[float] = None
    # the events of its risks it acts on (ids from Risk.events); a risk none of whose events are named gets
    # the effect on all its events. Empty: all events, as for a risk without events.
    event_ids: List[str] = field(default_factory=list)
    # how much of a planned or in-progress control is already in place (0-1). The estimates of today already
    # include that part, so its value and implementing it count only the rest.
    in_place: Optional[float] = None
    # MITRE ATT&CK: the mitigations it implements (M1032) and techniques it stops directly (T1110). They
    # only describe what it covers (docs/THREATS.md); its effect on the figures is set above.
    attack_mitigation_ids: List[str] = field(default_factory=list)
    technique_ids: List[str] = field(default_factory=list)
    # the effect implement_control built into its risks' estimates after controls: {"frequency", "impact",
    # "share", "risk_ids", "event_ids", "date"}. While it is set, the risks follow the control: when it is no
    # longer implemented (or deleted) the effect is taken out again, and a new failure rate or reduction
    # moves them (services/decisions.py). Not set: the estimates were made with the control in mind.
    # Of a control kept in AssuranceMesh also "driver" (the one it moved), "driver_out" (its move is taken back while
    # the control does not count) and "as_it_was" (estimates that cannot be worked out again when it counts again).
    built_in: Dict[str, Any] = field(default_factory=dict)
    # the latest conclusion in each dimension (DESIGN, IMPLEMENTATION, OPERATING_EFFECTIVENESS), kept by
    # AssuranceMesh and only changed by `riskmesh sync` (services/effectiveness.py): {"conclusion", "assessed_on",
    # "period_start", "period_end", "place", "assessment_id", "not_assessed_in", "doubts"}, only what is set. Of
    # its operation also "frequency" (how often it runs) and "proven_until" (the last day there is proof for).
    conclusions: Dict[str, Any] = field(default_factory=dict)
    # what those mean for the figures, worked out by RiskMesh (services/control_assurance.py): {"state", "why",
    # "factor" (0 or 1: the share of its effect that counts), "effective_factor_source", "assessment_ids", "as_of"}.
    # Empty: AssuranceMesh concludes nothing on it, and its effect counts as it is set here.
    assurance: Dict[str, Any] = field(default_factory=dict)
    # who lets the effect count for a while although the conclusion does not: {"reason", "by", "date", "expires",
    # "state", "why"}, the last two as they were when it was given
    assurance_override: Dict[str, Any] = field(default_factory=dict)
    # the multi-year horizon (docs/HORIZON.md): the first year it works in the projection (None: from the
    # start if implemented, not at all if not), whether it stops new exposure, and the shorter time the
    # exposed data stays confidential once it is in place (e.g. shorter retention).
    horizon_from_year: Optional[int] = None
    stops_exposure: bool = False
    exposure_confidentiality_years: Optional[float] = None


@dataclass
class SharedWeakness(Entity):
    """
    Controls that tend to fail together, e.g. because the same supplier operates them all. The degree (0-1) says
    how much: at 1 they always fail together, and only the strongest counts. A person's judgement, with the
    reason; the estimates stay as they are and the calculations take it into account (domain/shared.py).

    With `chance` they also all stop working at once in some years, on every risk they act on
    (domain/common_failure.py). Without it nothing of that is in the figures. Then one control is enough, and the
    degree can be 0.
    """
    kind: ClassVar[str] = "shared_weakness"
    collection: ClassVar[str] = "shared_weaknesses"
    name: str
    control_ids: List[str] = field(default_factory=list)   # a control is in one shared weakness only
    degree: float = 0.5
    reason: str = ""                             # why they fail together, and what the degree rests on
    supplier_id: Optional[str] = None            # the supplier they all rest on, if that is why
    chance: Optional[float] = None               # the chance that they all fail, for the whole of a year; None: left out


@dataclass
class InsurancePolicy(Entity):
    """
    Insurance that transfers part of some risks' losses: of an event that costs X the insurer pays
    min(max(X - deductible, 0), limit), and of a year at most the aggregate limit, once what it would
    pay is above the aggregate deductible (domain/insurance.py). A risk is covered by one policy in
    force at most; a proposed policy is an alternative to a control, valued in the decisions.
    """
    kind: ClassVar[str] = "insurance_policy"
    collection: ClassVar[str] = "insurance_policies"
    name: str
    status: str = "IN_FORCE"                     # POLICY_STATUSES
    insurer: Optional[str] = None
    policy_number: Optional[str] = None
    description: Optional[str] = None
    owner_id: Optional[str] = None
    risk_ids: List[str] = field(default_factory=list)
    deductible: float = 0.0                      # per event
    limit: Optional[float] = None                # per event; None: no limit
    aggregate_deductible: float = 0.0            # per year
    aggregate_limit: Optional[float] = None      # per year; None: no limit
    premium: float = 0.0                         # per year
    renewal_date: Optional[str] = None


@dataclass
class RiskAcceptance(Entity):
    """
    Someone's decision to live with a risk: who, when, how much of it, why and until when. The parties accept
    apart from each other. Recorded by a person, never made or renewed by RiskMesh (services/acceptance.py).
    """
    kind: ClassVar[str] = "risk_acceptance"
    risk_id: str
    accepted_by: str                             # the name, also of someone who is not a person here
    accepted_on: str                             # YYYY-MM-DD
    justification: str
    party: str = "INTERNAL"                      # ACCEPTANCE_PARTIES
    accepted_by_id: Optional[str] = None         # the Person, when it is one of ours
    customer_id: Optional[str] = None            # whose acceptance, for a customer's
    scope: Optional[str] = None                  # what of the risk is accepted, and on which conditions
    valid_until: Optional[str] = None            # to be decided again after this date
    reference: Optional[str] = None              # where the decision is written down
    withdrawn_on: Optional[str] = None
    accepted_loss: Optional[float] = None        # the risk's expected loss a year after controls when accepted
    accepted_tail: Optional[float] = None        # and its average loss in the worst 1% of years (TVaR 99)


@dataclass
class Decision(Entity):
    """
    A decision: the question, the options, what was chosen, by whom, why and on which assumptions. Open until it is
    decided, then locked. Taken by people, never by RiskMesh, and no figure depends on it (services/decision_log.py).
    """
    kind: ClassVar[str] = "decision"
    name: str                                    # the question, e.g. "How do we protect the backups?"
    description: Optional[str] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None               # who follows it up
    due_on: Optional[str] = None                 # when it must be decided
    options: List[Dict[str, Any]] = field(default_factory=list)   # [{"name", "cost" (a year), "note"}]
    assumptions: List[str] = field(default_factory=list)
    premortem: Optional[str] = None              # it went wrong: what was the likeliest cause?
    risk_ids: List[str] = field(default_factory=list)
    control_ids: List[str] = field(default_factory=list)
    supplier_ids: List[str] = field(default_factory=list)
    objective_ids: List[str] = field(default_factory=list)
    kri_ids: List[str] = field(default_factory=list)      # the early signals that it does not go as expected
    replaces_id: Optional[str] = None            # the decision it takes the place of
    chosen: Optional[str] = None                 # the name of an option
    reason: Optional[str] = None
    decided_on: Optional[str] = None             # YYYY-MM-DD; not set: open
    decided_by: Optional[str] = None             # the name, also of someone who is not a person here
    decided_by_id: Optional[str] = None
    reference: Optional[str] = None              # where it is written down, e.g. the minutes
    review_on: Optional[str] = None              # to be looked at again on this date
    withdrawn_on: Optional[str] = None
    # what it was based on: [{"risk_id", "loss", "tail_loss"}] (a year, and TVaR 99) and [{"kri_id", "reading", "signal"}]
    figures: List[Dict[str, Any]] = field(default_factory=list)
    reviews: List[Dict[str, Any]] = field(default_factory=list)   # [{"on", "by", "outcome", "note"}], only added to


@dataclass
class RiskEvent(Entity):
    """Something that happened: an incident, near miss or audit finding."""
    kind: ClassVar[str] = "risk_event"
    name: str
    risk_id: str
    date: str  # ISO date
    event_type: str = "INCIDENT"
    status: str = "OPEN"
    description: Optional[str] = None
    impact_description: Optional[str] = None
    financial_impact: Optional[float] = None


@dataclass
class ControlEvent(Entity):
    """A test, review or audit of a control."""
    kind: ClassVar[str] = "control_event"
    control_id: str
    date: str  # ISO date
    event_type: str = "TEST"
    status: str = "IN_PROGRESS"
    description: Optional[str] = None
    # what an auditor asks of a test: who did it, how, on how many items, with how many exceptions, and the proof
    tester: Optional[str] = None
    method: Optional[str] = None                 # e.g. re-performance, inspection, inquiry
    sample_size: Optional[int] = None
    exceptions: Optional[int] = None
    evidence: Optional[str] = None               # where it is kept
    # what was tested, as AssuranceMesh says: OPERATING_EFFECTIVENESS, or DESIGN / IMPLEMENTATION, where the sample
    # says nothing about how often the control fails. Not set: operation
    dimension: Optional[str] = None
    # where the control was tested, when it is in several places (AssuranceMesh's implementation): its id and name,
    # and whether the control is no longer used there
    place_id: Optional[str] = None
    place: Optional[str] = None
    place_retired: bool = False


@dataclass
class AuditEntry(Entity):
    """
    One link in the tamper-evident audit chain. Written by the service on every
    change; never updated or deleted, and not part of export/import.

    hash = SHA-256 over all other fields (canonical JSON), including prev_hash,
    so altering, removing or reordering an entry breaks the chain.
    state_hash = SHA-256 of the entity after the change (None after DELETE),
    so data edited outside RiskMesh can be detected.
    """
    kind: ClassVar[str] = "audit_entry"
    action: str  # CREATE, UPDATE, DELETE, IMPORT
    entity_type: str
    entity_id: Optional[str] = None
    details: Optional[str] = None
    user_id: str = "system"
    timestamp: str = ""
    seq: int = 0                                  # 1, 2, 3, ... without gaps
    source: str = "system"                        # api, cli, import:sha256:<...>, system
    reason: Optional[str] = None                  # why the change was made
    changes: Optional[Dict[str, Any]] = None      # {field: [before, after]}
    state_hash: Optional[str] = None
    prev_hash: str = ""
    hash: str = ""
    actor_id: Optional[str] = None                # the user's id (user_id is the name they had)
    hash_version: Optional[int] = None            # which fields the hash covers; None: the first list
    correlation_id: Optional[str] = None          # the request's id, the same in ContractMesh and AssuranceMesh
    on_behalf_of: Optional[str] = None            # who another application said it acted for: a statement only


@dataclass
class AnalysisRun(Entity):
    """
    A stored analysis result (the run register). `fingerprint` is the SHA-256
    of everything the result depends on: the risks and units in scope, the
    engine, its settings and version. While the data is unchanged the stored
    report is reused instead of recalculated; if the data changes the run
    becomes "stale" but stays in the register as a record of what was reported.
    """
    kind: ClassVar[str] = "analysis_run"
    number: int                      # 1, 2, 3, ... for referring to runs ("run #17")
    fingerprint: str
    mode: str                        # "single" or "compare" (inherent vs residual)
    engine: str                      # "analytic", "monte_carlo" or "closing"
    params: Dict[str, Any]           # n_trials, seed, residual, unit_id, engine version
    report: Dict[str, Any]
    created_by: str = "system"
    package_version: str = ""
    audit_seq: int = 0               # audit chain head when the run was made
    audit_hash: str = ""
    duration_ms: Optional[float] = None
    label: Optional[str] = None      # e.g. "Board meeting 2026-12-01"
    currency: Optional[str] = None   # the currency its amounts are in (None: made before it was recorded)
    # a closing run: what it was calculated from (risks, units, correlations), so it can be recalculated after
    # the data has changed; covered by the run's state hash in the audit log (None: made before they were kept)
    inputs: Optional[Dict[str, Any]] = None
    build: Optional[str] = None      # hash of the program's own source: tells two builds of one version apart


ROLES = ("viewer", "editor", "admin")  # each role includes the rights of the ones before it


@dataclass
class User(Entity):
    """
    Someone who can log in. Local users have a password (scrypt hash);
    single-sign-on users (auth_source "oidc") are created on first login and
    identified by external_id = "<issuer>|<subject>".
    """
    kind: ClassVar[str] = "user"
    username: str
    role: str = "viewer"
    display_name: Optional[str] = None
    email: Optional[str] = None
    active: bool = True
    auth_source: str = "local"
    external_id: Optional[str] = None
    password_hash: Optional[str] = None


@dataclass
class ApiToken(Entity):
    """A login session or a long-lived API key. Only the SHA-256 of the token is stored."""
    kind: ClassVar[str] = "api_token"
    user_id: str
    token_hash: str
    token_type: str = "session"   # "session" (expires) or "api" (for scripts)
    name: Optional[str] = None
    expires_at: Optional[str] = None
    last_used_at: Optional[str] = None
    revoked: bool = False


@dataclass
class CustomerRelease(Entity):
    """
    A customer's report as it was when somebody prepared it (services/customer_access.py). A draft is to be
    read; the customer can fetch the newest one that was released, unless it was withdrawn.
    """
    kind: ClassVar[str] = "customer_release"
    customer_id: str
    number: int
    report_hash: str
    report_data: Dict[str, Any]
    status: str = "draft"                # draft | released | withdrawn
    prepared_by: Optional[str] = None
    released_by: Optional[str] = None
    released_at: Optional[str] = None
    withdrawn_by: Optional[str] = None
    withdrawn_at: Optional[str] = None
    reason: Optional[str] = None         # why it was withdrawn


@dataclass
class CustomerToken(Entity):
    """
    A token with which a customer fetches the report released to it, and nothing else. Never an ApiToken: what
    signs users in does not look here. Only the SHA-256 of the token is stored.
    """
    kind: ClassVar[str] = "customer_token"
    customer_id: str
    token_hash: str
    name: Optional[str] = None
    expires_at: Optional[str] = None
    last_used_at: Optional[str] = None
    last_release_id: Optional[str] = None   # the release it fetched last
    revoked: bool = False


@dataclass
class AuditAnchor(Entity):
    """
    A signed and/or third-party time-stamped statement "the audit chain had
    entry #seq with hash H at time T". Kept outside the chain so that removing
    the newest entries (which the chain itself cannot reveal) is detected.
    """
    kind: ClassVar[str] = "audit_anchor"
    seq: int
    head_hash: str
    statement: str                       # canonical JSON that was signed
    signature: Optional[str] = None      # base64
    # what signed it, also inside the signed statement; None: an anchor from before (Ed25519) or unsigned
    signature_algorithm: Optional[str] = None
    public_key: Optional[str] = None     # PEM of the signing key
    key_id: Optional[str] = None         # short fingerprint of the public key
    tsa_url: Optional[str] = None        # RFC 3161 time-stamp authority
    tsa_token: Optional[str] = None      # DER time-stamp token, base64
    tsa_time: Optional[str] = None       # time asserted by the authority
    reason: Optional[str] = None         # e.g. "period 2026-Q4 closed"
    created_by: str = "system"


PERIOD_TYPES = ("month", "quarter", "year")


@dataclass
class ClosingJob(Entity):
    """
    The heavy calculation of a closing: its preparation, or the reproduction of a closing run.
    There is only one job, so only one is calculated at a time, and it shows how far it is. Not a
    figure and not audited: the result of a preparation is an AnalysisRun, and that of a
    reproduction is kept only here. `token` is the process that does the work; it changes when
    the job is taken over.
    """
    kind: ClassVar[str] = "closing_job"
    token: str
    status: str                          # running | done | failed
    started_by: str
    started_at: str
    seen_at: str                         # last sign of life
    done: int = 0                        # blocks simulated
    step: Optional[str] = None           # what is being done
    run_id: Optional[str] = None         # the run that was made, or that is reproduced
    details: Optional[str] = None        # why it failed, or the result of a reproduction
    purpose: str = "prepare"             # prepare | reproduce
    reproducible: Optional[bool] = None  # the result of a reproduction (None: it cannot be said)


@dataclass
class ReportingPeriod(Entity):
    """A month, quarter or year whose figures are frozen when it is closed."""
    kind: ClassVar[str] = "reporting_period"
    key: str                             # "2026-11", "2026-Q4" or "2026"
    period_type: str
    start: str                           # ISO date, inclusive
    end: str                             # ISO date, inclusive
    status: str = "open"                 # open | closed
    closed_at: Optional[str] = None
    closed_by: Optional[str] = None
    run_id: Optional[str] = None         # the analysis run the figures come from
    anchor_id: Optional[str] = None      # audit anchor made at closing
    facts_hash: Optional[str] = None     # SHA-256 of the period's facts: verify_audit detects edits
    note: Optional[str] = None
    currency: Optional[str] = None       # the currency its figures are in; it stays when the data is converted
    # the model card of its figures as they were at closing (domain/modelcard.py; without the Markdown,
    # which is made from it); empty for periods closed before cards were kept
    model_card: Dict[str, Any] = field(default_factory=dict)
    # the earlier closings of a reopened period, oldest first: {"version", "closed_at", "closed_by", "run_id",
    # "facts_hash", "note", "currency", "model_card", "reopened_at", "reopened_by", "reason"}. Their facts are
    # kept with `superseded` set to the version
    versions: List[Dict[str, Any]] = field(default_factory=list)
    # what a reader of the figures must know about the closing itself: closed before the period ended or long
    # after, or by someone whose account was made by the one they check
    remarks: List[str] = field(default_factory=list)
    # the settings that decide what the figures look like and which controls held, as they were (ServiceCore)
    settings: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PeriodFact(Entity):
    """
    One row of the reporting fact table: the frozen figures of a closed period
    for the total, a business unit (incl. sub-units), a category or a risk.
    Flat on purpose, so Excel and Power BI can read it directly.
    """
    kind: ClassVar[str] = "period_fact"
    period_key: str
    period_end: str
    level: str                           # total | unit | category | risk
    # the earlier closing this row belongs to, after the period was reopened; None: the current figures
    superseded: Optional[int] = None
    entity_id: Optional[str] = None
    name: Optional[str] = None
    business_unit_id: Optional[str] = None
    category: Optional[str] = None
    risk_count: Optional[int] = None
    high_risk_count: Optional[int] = None
    eal_inherent: Optional[float] = None
    eal_residual: Optional[float] = None
    p50: Optional[float] = None
    p90: Optional[float] = None
    p99: Optional[float] = None
    tvar99: Optional[float] = None
    p99_inherent: Optional[float] = None
    likelihood_inherent: Optional[int] = None
    impact_inherent: Optional[int] = None
    score_inherent: Optional[float] = None
    likelihood_residual: Optional[int] = None
    impact_residual: Optional[int] = None
    score_residual: Optional[float] = None
    controls: Optional[int] = None
    control_effectiveness: Optional[float] = None
    events: Optional[int] = None
    actual_loss: Optional[float] = None
    # after the insurance in force (the total and units; closing-4 and later): the premium is not part of the losses
    eal_net: Optional[float] = None
    p99_net: Optional[float] = None
    tvar99_net: Optional[float] = None
    premium: Optional[float] = None      # a year, of the total


@dataclass
class ImportFile(Entity):
    """
    One imported file exactly as it was received (raw archive): a vulnerability
    scan, a findings list or reference data, with where it came from and its
    SHA-256. Never changed after the import; what was read from it can always
    be rebuilt.
    """
    kind: ClassVar[str] = "import_file"
    file_kind: str                       # vulnerability_scan | findings | reference_data
    filename: str
    sha256: str
    size: int
    content_b64: str                     # the file's bytes, base64
    source: Optional[str] = None         # e.g. "Qualys", "ISAE 3402 report 2025 (PwC)"
    received_at: Optional[str] = None    # date of the scan or report
    rows: int = 0                        # rows read from it
    options: Dict[str, Any] = field(default_factory=dict)  # how it was read (to read it again the same way)
    note: Optional[str] = None


@dataclass
class Vulnerability(Entity):
    """
    One weakness on one host, followed across scans (same host and plugin/QID).
    Derived from the archived scans, so it is rebuilt from them, not edited.
    """
    kind: ClassVar[str] = "vulnerability"
    key: str                             # host|plugin: the same vulnerability in every scan
    host: str
    title: str
    severity: str                        # CRITICAL .. INFO
    first_found: str                     # ISO date
    last_found: str
    status: str = "OPEN"                 # OPEN | FIXED
    fixed_at: Optional[str] = None
    plugin_id: Optional[str] = None      # QID / plugin id
    cve: Optional[str] = None
    asset_id: Optional[str] = None       # the asset whose name matches the host
    business_unit_id: Optional[str] = None
    import_file_id: Optional[str] = None  # the last scan that reported it
    # when we could first see it: the first scan that reported it, or first_found when that scan lists closed ones too
    entered_at: Optional[str] = None
    # by scanner (the scans' source, lower case): the last scan that found it open. One scanner closes no other's
    seen_by: Dict[str, str] = field(default_factory=dict)


@dataclass
class Finding(Entity):
    """
    A finding from an audit, an ISAE 3402 report, a penetration test or a
    supplier review. Mapped to an ISO 27001 Annex A control (and/or one of our
    controls) it is evidence of how often that control fails.
    """
    kind: ClassVar[str] = "finding"
    title: str
    found_at: str                        # ISO date
    source_type: str = "AUDIT"
    severity: str = "MEDIUM"
    status: str = "OPEN"
    due_at: Optional[str] = None
    closed_at: Optional[str] = None
    reference: Optional[str] = None      # its id in the report, e.g. "ISAE-2025-03"
    iso_control: Optional[str] = None    # e.g. "A.8.8"
    control_id: Optional[str] = None
    test_id: Optional[str] = None        # the control test it came from: the two are one failure, not two
    business_unit_id: Optional[str] = None
    supplier_id: Optional[str] = None
    owner_id: Optional[str] = None
    owner_name: Optional[str] = None     # who is responsible, when the program it came from names one who is not a person here
    description: Optional[str] = None
    import_file_id: Optional[str] = None
    # the report it was found in: e.g. our own ISAE 3402 report for a solution (a service) and a customer
    report_name: Optional[str] = None
    report_year: Optional[int] = None
    service_id: Optional[str] = None
    customer_id: Optional[str] = None
    auditor_contact: Optional[str] = None     # who at the audit firm to ask about it
    # when status is ACCEPTED: since when (it counts as open until then), by whom, until when and why
    accepted_on: Optional[str] = None
    accepted_by: Optional[str] = None
    accepted_until: Optional[str] = None
    acceptance_reason: Optional[str] = None


@dataclass
class Kri(Entity):
    """
    A key risk indicator: a measured value with thresholds (green / red), a
    trend, and optionally a driver it tells about. Built-in metrics are
    computed from the vulnerabilities and findings; "manual" ones from readings.
    With a driver, the value suggests the driver's level: `driver_at_green`
    at the green threshold, `driver_at_red` at the red one, in between on a line.
    """
    kind: ClassVar[str] = "kri"
    name: str
    metric: str = "manual"
    params: Dict[str, Any] = field(default_factory=dict)  # e.g. {"days": 14, "severity": "CRITICAL"}
    unit: Optional[str] = None
    green: Optional[float] = None
    red: Optional[float] = None
    higher_is_better: bool = False
    driver_id: Optional[str] = None
    driver_at_green: Optional[float] = None
    driver_at_red: Optional[float] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


@dataclass
class KriReading(Entity):
    """A measured value of a manual KRI."""
    kind: ClassVar[str] = "kri_reading"
    kri_id: str
    date: str
    value: float
    note: Optional[str] = None


@dataclass
class DatasetInfo(Entity):
    """
    Says that the data is an invented example (`riskmesh demo`). It is part of the data, so it goes
    along with exports and backups: wherever the data ends up, every client and report shows that
    it is not real. Importing a file without it, replacing everything, removes it.
    """
    kind: ClassVar[str] = "dataset_info"
    name: str                            # the dataset, e.g. "demo-history"
    title: str
    demo: bool = True
    loaded_on: Optional[str] = None      # the day its dates are relative to (ISO date)
    description: Optional[str] = None


@dataclass
class CurrencySetting(Entity):
    """
    The workspace's currency (docs/CURRENCY.md): every amount in the data is in it. It holds the
    settings that are amounts too, so they change with it: the impact bands of the 1-5 score and the
    NIS2 threshold. It is part of the data, so exports and backups say what their amounts are in.
    Without one the configuration's defaults apply.
    """
    kind: ClassVar[str] = "currency_setting"
    code: str                                     # ISO 4217, e.g. "DKK"
    impact_bands: List[float] = field(default_factory=list)  # median loss per event at the 1-5 score's edges
    significant_loss: Optional[float] = None      # NIS2: a single incident above this is significant
    confirmed: bool = False                       # chosen and confirmed for this workspace (not a default)


SANDBOX_STATUSES = ("active", "archived", "deleted")
SANDBOX_SOURCES = ("empty", "copy", "units")


@dataclass
class SandboxRecord(Entity):
    """
    A sandbox of this workspace: a temporary, independent analysis in a storage of its own (see
    docs/SANDBOXES.md). The register lives in the main analysis, so creating, extending, archiving
    and deleting are in its audit trail. A deleted sandbox keeps its record, with the fingerprint of
    its last full export.
    """
    kind: ClassVar[str] = "sandbox_record"
    slug: str                            # the address is <workspace>~<slug>
    title: str
    owner: str                           # user name
    expires_on: str                      # the last day it can be changed (ISO date)
    purpose: Optional[str] = None
    status: str = "active"               # active | archived | deleted (expired is worked out from the date)
    source: str = "empty"                # empty | copy | units
    unit_ids: List[str] = field(default_factory=list)
    file: Optional[str] = None           # the SQLite file, relative to the sandboxes folder
    archived_at: Optional[str] = None
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None
    deleted_fingerprint: Optional[str] = None


@dataclass
class SandboxInfo(Entity):
    """
    Says that the data is a sandbox: temporary, and not part of the overall risk picture. It is part
    of the data, like the demo mark, so wherever the data ends up it says what it is. `origins` holds
    the fingerprint of each copied entity's original ("kind:id"), to see later whether it changed.
    """
    kind: ClassVar[str] = "sandbox_info"
    parent: str                          # the workspace it belongs to
    slug: str
    title: str
    owner: str
    expires_on: str
    purpose: Optional[str] = None
    status: str = "active"
    source: str = "empty"
    unit_ids: List[str] = field(default_factory=list)
    copied_at: Optional[str] = None
    origins: Dict[str, str] = field(default_factory=dict)
    promotions: List[Dict[str, Any]] = field(default_factory=list)  # results moved to the main analysis


@dataclass
class AssuranceReport(Entity):
    """
    A supplier's assurance report (ISAE 3402, ISAE 3000, SOC 1 / SOC 2) as reviewed: what it covers, its
    opinion, the controls the auditor tested with their deviations, and the controls it expects of us
    (complementary user entity controls, CUECs), each linked to the controls of ours that do it. Read
    from the PDF with domain/assurance.py, reviewed by a person, then stored; the PDF is archived.
    """
    kind: ClassVar[str] = "assurance_report"
    name: str
    supplier_id: str
    service_ids: List[str] = field(default_factory=list)
    standard: Optional[str] = None              # ISAE 3402 | ISAE 3000 | SOC 1 | SOC 2 | SOC 3 | OTHER
    report_type: Optional[str] = None           # "1" (design, at a date) | "2" (operating, over a period)
    criteria: List[str] = field(default_factory=list)   # SOC 2: the trust services criteria covered
    period_start: Optional[str] = None
    period_end: Optional[str] = None
    issued_on: Optional[str] = None
    bridge_letter_until: Optional[str] = None   # a bridge letter covers the time after the period until this date
    auditor: Optional[str] = None
    opinion: Optional[str] = None               # unqualified | qualified | adverse | disclaimer
    subservice_method: Optional[str] = None     # carve-out | inclusive
    subservice_supplier_ids: List[str] = field(default_factory=list)
    subservice_organisations: List[str] = field(default_factory=list)   # named, not (yet) suppliers here
    status: str = "final"                       # draft | final | issued
    controls: List[Dict[str, Any]] = field(default_factory=list)   # tested: reference, control, sample, deviations
    cuecs: List[Dict[str, Any]] = field(default_factory=list)      # text, control_ids
    import_file_id: Optional[str] = None        # the PDF, archived


# Data entities in dependency order (referenced types first)
@dataclass
class ApplicabilityDecision(Entity):
    """
    Whether a control of a control framework applies to you, and why: one line of the statement of
    applicability (ISO/IEC 27001 6.1.3 d). The framework is the catalogue's name and the control its
    number as written there (services/frameworks.py), so a decision holds for every version of the
    catalogue that keeps the number.
    """
    kind: ClassVar[str] = "applicability_decision"
    framework: str
    control: str
    applicable: bool = True
    justification: Optional[str] = None     # why it applies (a law, a contract) or why it does not
    risk_ids: List[str] = field(default_factory=list)   # the assessed risks it treats: why it applies
    decided_by_id: Optional[str] = None     # a Person
    decided_at: Optional[str] = None        # YYYY-MM-DD


DATA_TYPES = (Person, ConsequenceScale, OrgDimension, OrgNode, BusinessUnit, Asset, Supplier, Service, Customer, Objective,
              ThreatActor, Threat, Weakness, Risk, Driver, DriverEffect,
              Scenario, Correlation, Appetite, Control, InsurancePolicy, RiskAcceptance,
              RiskEvent, ControlEvent, Incident, Observation, Benchmark, ImportFile, Finding, Kri, KriReading,
              OrgEvent, DatasetInfo, SandboxRecord, SandboxInfo, CurrencySetting, ApplicabilityDecision,
              AssuranceReport, Decision, SharedWeakness)
# Vulnerability is derived from the archived scans (ImportFile), so it is not a data type of its own
ENTITY_TYPES = DATA_TYPES + (AuditEntry, AnalysisRun, User, ApiToken, AuditAnchor, ReportingPeriod, PeriodFact,
                             Vulnerability, NumberSeries, ClosingJob, CustomerRelease, CustomerToken)
# entities whose stored state verify_audit() compares with the audit trail
VERIFIED_TYPES = DATA_TYPES + (User, ReportingPeriod, CustomerRelease)
# what a backup holds and a restore writes. Never login sessions, API keys or customers' tokens: they are not
# verified, so a restored token could only be trusted if nobody could have edited the file.
BACKUP_TYPES = tuple(cls for cls in ENTITY_TYPES if cls not in (ApiToken, CustomerToken))

# (from type, field, to type, field is a list, graph relationship name)
REFERENCES = [
    (BusinessUnit, "parent_id", BusinessUnit, False, "CHILD_OF"),
    (BusinessUnit, "risk_owner_id", Person, False, "HAS_RISK_OWNER"),
    (BusinessUnit, "delegate_ids", Person, True, "HAS_DELEGATE"),
    (BusinessUnit, "dimension_node_ids", OrgNode, True, "MEMBER_OF"),
    (OrgNode, "dimension_id", OrgDimension, False, "IN_DIMENSION"),
    (OrgNode, "parent_id", OrgNode, False, "CHILD_OF"),
    (OrgNode, "owner_id", Person, False, "OWNED_BY"),
    (Asset, "business_unit_id", BusinessUnit, False, "BELONGS_TO"),
    (Risk, "business_unit_id", BusinessUnit, False, "BELONGS_TO"),
    (Risk, "asset_ids", Asset, True, "AFFECTS"),
    (Risk, "owner_id", Person, False, "OWNED_BY"),
    (Control, "business_unit_id", BusinessUnit, False, "BELONGS_TO"),
    (Control, "owner_id", Person, False, "OWNED_BY"),
    (ApplicabilityDecision, "decided_by_id", Person, False, "DECIDED_BY"),
    (ApplicabilityDecision, "risk_ids", Risk, True, "JUSTIFIED_BY"),
    (Control, "risk_ids", Risk, True, "MITIGATES"),
    (InsurancePolicy, "risk_ids", Risk, True, "COVERS"),
    (InsurancePolicy, "owner_id", Person, False, "OWNED_BY"),
    (RiskAcceptance, "risk_id", Risk, False, "ACCEPTS"),
    (RiskAcceptance, "accepted_by_id", Person, False, "ACCEPTED_BY"),
    (RiskAcceptance, "customer_id", Customer, False, "ACCEPTED_FOR"),
    (Decision, "business_unit_id", BusinessUnit, False, "BELONGS_TO"),
    (Decision, "owner_id", Person, False, "OWNED_BY"),
    (Decision, "decided_by_id", Person, False, "DECIDED_BY"),
    (Decision, "replaces_id", Decision, False, "REPLACES"),
    (Decision, "risk_ids", Risk, True, "ABOUT"),
    (Decision, "control_ids", Control, True, "CARRIED_OUT_BY"),
    (Decision, "supplier_ids", Supplier, True, "CONCERNS"),
    (Decision, "objective_ids", Objective, True, "SERVES"),
    (Decision, "kri_ids", Kri, True, "WATCHED_BY"),
    (RiskEvent, "risk_id", Risk, False, "RELATED_TO"),
    (ControlEvent, "control_id", Control, False, "TESTS"),
    (Risk, "service_ids", Service, True, "DISRUPTS"),
    (Risk, "supplier_ids", Supplier, True, "ORIGINATES_AT"),
    (Supplier, "owner_id", Person, False, "OWNED_BY"),
    (Supplier, "subcontractor_ids", Supplier, True, "SUBCONTRACTS_TO"),
    (Service, "business_unit_id", BusinessUnit, False, "DELIVERED_BY"),
    (Service, "owner_id", Person, False, "OWNED_BY"),
    (Service, "asset_ids", Asset, True, "RUNS_ON"),
    (Service, "supplier_ids", Supplier, True, "DEPENDS_ON"),
    (Service, "redundant_supplier_ids", Supplier, True, "BACKED_UP_BY"),
    (Customer, "service_ids", Service, True, "USES"),
    (Customer, "account_owner_id", Person, False, "ACCOUNT_OWNER"),
    (Driver, "owner_id", Person, False, "OWNED_BY"),
    (DriverEffect, "driver_id", Driver, False, "DRIVES"),
    (DriverEffect, "risk_id", Risk, False, "DRIVEN"),
    (Scenario, "outage_supplier_id", Supplier, False, "SCENARIO_OUTAGE"),
    (Scenario, "outage_service_id", Service, False, "SCENARIO_OUTAGE"),
    (Control, "driver_id", Driver, False, "IMPROVES"),
    (SharedWeakness, "control_ids", Control, True, "WEAKENS"),
    (SharedWeakness, "supplier_id", Supplier, False, "RESTS_ON"),
    (Correlation, "risk_a_id", Risk, False, "CORRELATES"),
    (Correlation, "risk_b_id", Risk, False, "CORRELATES"),
    (Appetite, "business_unit_id", BusinessUnit, False, "APPLIES_TO"),
    (Appetite, "owner_id", Person, False, "OWNED_BY"),
    (Incident, "service_ids", Service, True, "AFFECTED"),
    (Incident, "supplier_ids", Supplier, True, "STARTED_AT"),
    (Incident, "risk_id", Risk, False, "MATERIALISED"),
    (Incident, "owner_id", Person, False, "HANDLED_BY"),
    (Objective, "business_unit_id", BusinessUnit, False, "PURSUED_BY"),
    (Objective, "owner_id", Person, False, "OWNED_BY"),
    (Objective, "service_ids", Service, True, "DELIVERED_THROUGH"),
    (Risk, "objective_ids", Objective, True, "THREATENS"),
    (Risk, "dimension_node_ids", OrgNode, True, "PLACED_IN"),
    (Observation, "business_unit_id", BusinessUnit, False, "OBSERVED_AT"),
    (Observation, "supplier_id", Supplier, False, "OBSERVED_AT"),
    (Observation, "risk_id", Risk, False, "EVIDENCE_FOR"),
    (Finding, "control_id", Control, False, "FINDING_ON"),
    (Finding, "test_id", ControlEvent, False, "FOUND_BY"),
    (Finding, "business_unit_id", BusinessUnit, False, "FOUND_AT"),
    (Finding, "supplier_id", Supplier, False, "FOUND_AT"),
    (Finding, "owner_id", Person, False, "OWNED_BY"),
    (Finding, "import_file_id", ImportFile, False, "IMPORTED_FROM"),
    (Finding, "service_id", Service, False, "FOUND_IN"),
    (AssuranceReport, "supplier_id", Supplier, False, "ASSURES"),
    (AssuranceReport, "service_ids", Service, True, "COVERS"),
    (AssuranceReport, "subservice_supplier_ids", Supplier, True, "CARVES_OUT"),
    (AssuranceReport, "import_file_id", ImportFile, False, "IMPORTED_FROM"),
    (Finding, "customer_id", Customer, False, "REPORTED_TO"),
    (Kri, "driver_id", Driver, False, "INDICATES"),
    (Kri, "business_unit_id", BusinessUnit, False, "MEASURED_AT"),
    (Kri, "owner_id", Person, False, "OWNED_BY"),
    (KriReading, "kri_id", Kri, False, "READING_OF"),
    (Threat, "actor_ids", ThreatActor, True, "CARRIED_OUT_BY"),
    (Weakness, "asset_ids", Asset, True, "WEAKNESS_OF"),
    (Weakness, "business_unit_id", BusinessUnit, False, "BELONGS_TO"),
    (Weakness, "owner_id", Person, False, "OWNED_BY"),
    (Risk, "threat_ids", Threat, True, "FROM_THREAT"),
    (Risk, "weakness_ids", Weakness, True, "EXPLOITS"),
]

# References inside dict and list fields: (from type, field, where, to type). `where` is "key" or "value"
# for the keys or values of a dict, "groups" for a list of lists of ids, or the name of a key in each dict of a
# list, which holds one id or a list of them. They are checked like REFERENCES; when the target is deleted, the
# entry that names it is removed, or only its id where the entry holds a list.
NESTED_REFERENCES = [
    (Risk, "structure_owner_ids", "key", OrgDimension),
    (Risk, "structure_owner_ids", "value", Person),
    (Risk, "non_monetary", "scale_id", ConsequenceScale),
    (Service, "redundancy_groups", "groups", Supplier),
    (AssuranceReport, "cuecs", "control_ids", Control),
    (Decision, "figures", "risk_id", Risk),
    (Decision, "figures", "kri_id", Kri),
]


def nested_ids(value: Any, where: str) -> List[str]:
    """The ids a nested reference names in a field's value."""
    found: List[str] = []

    def note(target_id: str) -> str:
        found.append(str(target_id))
        return target_id
    map_nested(value, where, note)
    return found


def map_nested(value: Any, where: str, change: Callable[[str], Optional[str]]) -> Any:
    """
    The field's value with each id a nested reference names replaced by change(id). None: the id is
    gone, and with it the entry that names it. An entry that names a list of ids only loses that id.
    """
    if where == "key":
        return {new: v for k, v in (value or {}).items() if (new := change(k) if k else k) is not None}
    if where == "value":
        return {k: new for k, v in (value or {}).items() if (new := change(v) if v else v) is not None or not v}
    if where == "groups":     # a list of lists of ids; a group left with one member backs nothing up
        groups = [[new for i in g or [] if i and (new := change(i)) is not None] for g in value or []]
        return [g for g in groups if len(g) >= 2]
    out = []
    for d in value or []:
        if isinstance(d, dict) and d.get(where):
            if isinstance(d[where], list):
                d = {**d, where: [new for i in d[where] if i and (new := change(i)) is not None]}
            else:
                new_id = change(d[where])
                if new_id is None:
                    continue
                d = {**d, where: new_id}
        out.append(d)
    return out


def without_nested(value: Any, where: str, target_id: str) -> Any:
    """The field's value without the entries that name target_id."""
    return map_nested(value, where, lambda i: None if i == target_id else i)
