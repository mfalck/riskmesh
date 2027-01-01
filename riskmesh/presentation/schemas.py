"""Request/response models for the REST API (the contract web front ends use)."""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

Spec = Dict[str, Any]
OrgType = Literal["COMPANY", "DEPARTMENT", "SUBSIDIARY", "SUPPLIER"]
ControlType = Literal["PREVENTIVE", "DETECTIVE", "CORRECTIVE", "DIRECTIVE"]
ImplStatus = Literal["PLANNED", "IN_PROGRESS", "IMPLEMENTED", "RETIRED"]
RiskEventType = Literal["INCIDENT", "NEAR_MISS", "AUDIT_FINDING"]
RiskEventStatus = Literal["OPEN", "INVESTIGATING", "CLOSED"]
ControlEventType = Literal["TEST", "REVIEW", "AUDIT"]
ControlEventStatus = Literal["PASSED", "FAILED", "PARTIAL", "IN_PROGRESS"]

FREQUENCY_EXAMPLE = {"type": "poisson", "rate": 0.5}
IMPACT_EXAMPLE = {"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 1_000_000}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)  # NaN and infinity: 422, never stored


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


# -- Business units ---------------------------------------------------------

class BusinessUnitCreate(_In):
    name: str
    description: Optional[str] = None
    parent_id: Optional[str] = None
    code: Optional[str] = None
    organization_type: OrgType = "DEPARTMENT"
    lei: Optional[str] = None
    country: Optional[str] = None
    dimension_node_ids: List[str] = []
    effective_date: Optional[str] = Field(None, description="when it came into being (default: today)")


class BusinessUnitUpdate(_In):
    name: Optional[str] = None
    description: Optional[str] = None
    parent_id: Optional[str] = None
    code: Optional[str] = None
    organization_type: Optional[OrgType] = None
    risk_owner_id: Optional[str] = None
    delegate_ids: Optional[List[str]] = None
    lei: Optional[str] = None
    country: Optional[str] = None
    dimension_node_ids: Optional[List[str]] = None
    effective_date: Optional[str] = Field(None, description="when the change took effect (default: today)")


class BusinessUnitOut(_Out):
    name: str
    description: Optional[str] = None
    parent_id: Optional[str] = None
    code: Optional[str] = None
    organization_type: str
    risk_owner_id: Optional[str] = None
    delegate_ids: List[str] = []
    lei: Optional[str] = None
    country: Optional[str] = None
    number: Optional[str] = None
    closed_on: Optional[str] = None
    dimension_node_ids: List[str] = []


class UnitClose(_In):
    effective_date: Optional[str] = None
    note: Optional[str] = Field(None, max_length=250)


class Successor(_In):
    """An existing unit (id) or a new one (key and name). risk_owner_id and delegate_ids must be given."""
    id: Optional[str] = None
    key: Optional[str] = None
    name: Optional[str] = None
    parent_id: Optional[str] = None
    code: Optional[str] = None
    organization_type: Optional[OrgType] = None
    description: Optional[str] = None
    dimension_node_ids: Optional[List[str]] = None
    risk_owner_id: Optional[str] = None
    delegate_ids: Optional[List[str]] = None


class Reorganisation(_In):
    predecessor_ids: List[str]
    successors: List[Successor]
    assignments: Dict[str, str] = Field({}, description="item id -> successor id or key")
    default: Optional[str] = Field(None, description="the successor that gets every item without an assignment")
    effective_date: Optional[str] = None
    note: Optional[str] = Field(None, max_length=250)


class OrgDimensionCreate(_In):
    name: str
    description: Optional[str] = None
    accountable: bool = Field(False, description="it places accountability: each risk has exactly one owner in it")


class OrgDimensionUpdate(_In):
    name: Optional[str] = None
    description: Optional[str] = None
    accountable: Optional[bool] = None


class OrgNodeCreate(_In):
    dimension_id: str
    name: str
    parent_id: Optional[str] = None
    code: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


class OrgNodeUpdate(_In):
    name: Optional[str] = None
    parent_id: Optional[str] = None
    code: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


class RiskOwnerAssign(_In):
    person_id: Optional[str] = Field(None, description="null clears the risk owner")


# -- Assets -----------------------------------------------------------------

class AssetCreate(_In):
    name: str
    asset_type: str
    business_unit_id: str
    description: Optional[str] = None
    criticality: Optional[str] = None
    value: Optional[float] = Field(None, ge=0)


class AssetUpdate(_In):
    name: Optional[str] = None
    asset_type: Optional[str] = None
    business_unit_id: Optional[str] = None
    description: Optional[str] = None
    criticality: Optional[str] = None
    value: Optional[float] = Field(None, ge=0)


class AssetOut(_Out):
    name: str
    asset_type: str
    business_unit_id: str
    description: Optional[str] = None
    criticality: Optional[str] = None
    value: Optional[float] = None


# -- Persons ----------------------------------------------------------------

class PersonCreate(_In):
    name: str
    title: Optional[str] = None
    email: Optional[str] = None


class PersonUpdate(_In):
    name: Optional[str] = None
    title: Optional[str] = None
    email: Optional[str] = None


class PersonOut(_Out):
    name: str
    title: Optional[str] = None
    email: Optional[str] = None


# -- Consequences that are not money -------------------------------------------

class NonMonetaryIn(_In):
    scale_id: str
    level: int = Field(..., ge=1, le=10)
    probability: float = Field(..., gt=0, le=1, description="the chance of this consequence per event")


class ConsequenceScaleCreate(_In):
    name: str = Field(..., examples=["Safety"])
    levels: List[str] = Field(..., min_length=2, max_length=10, description="a description of each level, lowest first",
                              examples=[["First aid", "Lost-time injury", "Permanent injury", "One death"]])
    base_amount: float = Field(..., gt=0, description="what the organisation would pay to avoid level 1")
    factor: float = Field(..., gt=1, description="the amount rises by this factor from level to level")
    description: Optional[str] = None


class ConsequenceScaleUpdate(_In):
    name: Optional[str] = None
    levels: Optional[List[str]] = Field(None, min_length=2, max_length=10)
    base_amount: Optional[float] = Field(None, gt=0)
    factor: Optional[float] = Field(None, gt=1)
    description: Optional[str] = None


class ScaleLevelOut(BaseModel):
    level: int
    description: str
    amount: float


class ConsequenceScaleOut(_Out):
    name: str
    levels: List[str]
    base_amount: float
    factor: float
    description: Optional[str] = None
    amounts: List[ScaleLevelOut] = []


# -- Risks ------------------------------------------------------------------

Treatment = Literal["MITIGATE", "ACCEPT", "TRANSFER", "AVOID"]


class RiskCreate(_In):
    name: str
    business_unit_id: str
    frequency: Optional[Spec] = Field(None, examples=[FREQUENCY_EXAMPLE])
    impact: Optional[Spec] = Field(None, examples=[IMPACT_EXAMPLE])
    description: Optional[str] = None
    category: Optional[str] = None
    asset_ids: List[str] = []
    owner_id: Optional[str] = None
    residual_frequency: Optional[Spec] = None
    residual_impact: Optional[Spec] = None
    service_ids: List[str] = []
    supplier_ids: List[str] = []
    outage_hours: Optional[Spec] = Field(None, examples=[{"dist": "lognorm_p10_p90", "p10": 1, "p90": 24}],
                                         description="duration of one event's outage, in hours")
    residual_outage_hours: Optional[Spec] = None
    outage_share: float = Field(1.0, gt=0, le=1, description="share of the events that take services down")
    evidence_categories: List[str] = []
    estimate_source: Optional[str] = Field(None, description="data, elicitation or judgement")
    estimate_uncertainty: Dict[str, float] = Field(
        {}, description="factors of uncertainty, e.g. {\"frequency\": 2}: between half and twice the estimate")
    estimate_basis: Optional[str] = Field(None, description="the expert, workshop or benchmark the estimates "
                                                            "come from; risks with one basis are uncertain together")
    scenario_ids: List[str] = []
    objective_ids: List[str] = []
    threat_ids: List[str] = []
    weakness_ids: List[str] = []
    horizon: Optional[Dict[str, Any]] = Field(None, description="The multi-year horizon (docs/HORIZON.md): path or growth, starts_at_arrival, frequency_after_arrival, exposure")
    dimension_node_ids: List[str] = Field(
        [], description="its own place in the matrix, at most one value per dimension (else from its unit)")
    method: str = "quantitative"
    method_inputs: Dict[str, Any] = {}
    events: List[Dict[str, Any]] = Field(
        [], description="the kinds of events under the risk, each {name, frequency, impact, residual_frequency, "
                        "residual_impact} or consequences [{name, impact}] instead of impact; the risk's own "
                        "frequency and impact are then derived from them")
    estimates_after_controls: bool = Field(
        False, description="the events' estimates are of today; the figures before controls are derived")
    structure_owner_ids: Dict[str, str] = Field(
        {}, description="its owner in each dimension that places accountability: {dimension id: person id}")
    non_monetary: List[NonMonetaryIn] = Field([], description="consequences that are not money, one per scale")
    treatment: Optional[Treatment] = Field(None, description="what is done about it; no figure depends on it")
    treatment_reason: Optional[str] = None
    last_reviewed: Optional[str] = Field(None, description="YYYY-MM-DD")
    next_review: Optional[str] = Field(None, description="YYYY-MM-DD; without one, a review is due after a year")


class RiskUpdate(_In):
    name: Optional[str] = None
    business_unit_id: Optional[str] = None
    frequency: Optional[Spec] = None
    impact: Optional[Spec] = None
    description: Optional[str] = None
    category: Optional[str] = None
    asset_ids: Optional[List[str]] = None
    owner_id: Optional[str] = None
    residual_frequency: Optional[Spec] = None
    residual_impact: Optional[Spec] = None
    service_ids: Optional[List[str]] = None
    supplier_ids: Optional[List[str]] = None
    outage_hours: Optional[Spec] = None
    residual_outage_hours: Optional[Spec] = None
    outage_share: Optional[float] = Field(None, gt=0, le=1)
    evidence_categories: Optional[List[str]] = None
    estimate_source: Optional[str] = None
    estimate_uncertainty: Optional[Dict[str, float]] = None
    estimate_basis: Optional[str] = None
    scenario_ids: Optional[List[str]] = None
    objective_ids: Optional[List[str]] = None
    threat_ids: Optional[List[str]] = None
    weakness_ids: Optional[List[str]] = None
    horizon: Optional[Dict[str, Any]] = None
    dimension_node_ids: Optional[List[str]] = None
    method: Optional[str] = None
    method_inputs: Optional[Dict[str, Any]] = None
    events: Optional[List[Dict[str, Any]]] = None
    estimates_after_controls: Optional[bool] = None
    structure_owner_ids: Optional[Dict[str, str]] = None
    non_monetary: Optional[List[NonMonetaryIn]] = None
    treatment: Optional[Treatment] = Field(None, description="what is done about it; no figure depends on it")
    treatment_reason: Optional[str] = None
    last_reviewed: Optional[str] = Field(None, description="YYYY-MM-DD")
    next_review: Optional[str] = Field(None, description="YYYY-MM-DD; without one, a review is due after a year")
    method_adjustments: Optional[Dict[str, Any]] = Field(
        None, description="the control adjustments that still apply (they can only be removed); required when "
                          "the method's inputs change on a risk that has any")


class LostEffectDecision(_In):
    risk_id: str
    apply: bool = Field(..., description="true: add the control's effect; false: the assessment already includes it")


class ScoreOut(BaseModel):
    likelihood: int = Field(..., description="1-5, from P(at least one event per year)")
    impact: int = Field(..., description="1-5, from the median loss per event")
    score: int = Field(..., description="likelihood x impact, 1-25")
    level: str
    annual_probability: float
    typical_event_loss: float
    expected_annual_loss: float
    rare_severe: bool = False


class RiskScoresOut(BaseModel):
    inherent: ScoreOut
    residual: ScoreOut


class RiskOut(_Out):
    name: str
    business_unit_id: str
    frequency: Spec
    impact: Spec
    description: Optional[str] = None
    category: Optional[str] = None
    asset_ids: List[str] = []
    owner_id: Optional[str] = None
    residual_frequency: Optional[Spec] = None
    residual_impact: Optional[Spec] = None
    service_ids: List[str] = []
    supplier_ids: List[str] = []
    outage_hours: Optional[Spec] = None
    residual_outage_hours: Optional[Spec] = None
    outage_share: float = 1.0
    scores: RiskScoresOut
    control_ids: List[str] = []
    evidence_categories: List[str] = []
    estimate_source: Optional[str] = None
    estimate_uncertainty: Dict[str, float] = {}
    estimate_basis: Optional[str] = None
    scenario_ids: List[str] = []
    objective_ids: List[str] = []
    threat_ids: List[str] = []
    weakness_ids: List[str] = []
    horizon: Optional[Dict[str, Any]] = None
    sheet_source: Optional[Dict[str, Any]] = None
    dimension_node_ids: List[str] = []
    method: str = "quantitative"
    method_inputs: Dict[str, Any] = {}
    method_summary: Optional[str] = None
    method_outdated: Optional[str] = None
    method_adjustments: Dict[str, Any] = {}
    events: List[Dict[str, Any]] = []
    estimates_after_controls: bool = False
    structure_owner_ids: Dict[str, str] = {}
    non_monetary: List[Dict[str, Any]] = []
    treatment: Optional[str] = None
    treatment_reason: Optional[str] = None
    last_reviewed: Optional[str] = None
    next_review: Optional[str] = None


# -- Controls ---------------------------------------------------------------

class ControlCreate(_In):
    name: str
    business_unit_id: str
    description: Optional[str] = None
    control_type: ControlType = "PREVENTIVE"
    implementation_status: ImplStatus = "PLANNED"
    effectiveness_rating: Optional[int] = Field(None, ge=1, le=5)
    owner_id: Optional[str] = None
    risk_ids: List[str] = []
    implementation_cost: Optional[float] = Field(None, ge=0)
    annual_cost: Optional[float] = Field(None, ge=0)
    lifetime_years: float = Field(3.0, gt=0)
    frequency_reduction: Optional[float] = Field(None, ge=0, le=0.99)
    impact_reduction: Optional[float] = Field(None, ge=0, le=0.99)
    driver_id: Optional[str] = None
    driver_reduction: Optional[float] = Field(None, ge=0, le=0.9)
    iso_refs: Optional[List[str]] = None
    failure_rate: Optional[float] = Field(None, ge=0, le=1)
    detection_hours: Optional[float] = Field(None, ge=0, le=8760)
    response_hours: Optional[float] = Field(None, ge=0, le=8760)
    event_ids: List[str] = Field([], description="the events of its risks it acts on (ids or names); none: all")
    in_place: Optional[float] = Field(None, ge=0, le=1, description="share already in place: today's estimates include it")
    attack_mitigation_ids: List[str] = Field([], description="MITRE ATT&CK mitigations it implements, e.g. M1032")
    technique_ids: List[str] = Field([], description="ATT&CK techniques it stops directly, e.g. T1110")
    horizon_from_year: Optional[int] = Field(None, description="First year it works in the multi-year horizon")
    stops_exposure: bool = Field(False, description="It stops new exposure from that year (docs/HORIZON.md)")
    exposure_confidentiality_years: Optional[float] = None


class ControlUpdate(_In):
    name: Optional[str] = None
    business_unit_id: Optional[str] = None
    description: Optional[str] = None
    control_type: Optional[ControlType] = None
    implementation_status: Optional[ImplStatus] = None
    effectiveness_rating: Optional[int] = Field(None, ge=1, le=5)
    owner_id: Optional[str] = None
    risk_ids: Optional[List[str]] = None
    implementation_cost: Optional[float] = Field(None, ge=0)
    annual_cost: Optional[float] = Field(None, ge=0)
    lifetime_years: Optional[float] = Field(None, gt=0)
    frequency_reduction: Optional[float] = Field(None, ge=0, le=0.99)
    impact_reduction: Optional[float] = Field(None, ge=0, le=0.99)
    driver_id: Optional[str] = None
    driver_reduction: Optional[float] = Field(None, ge=0, le=0.9)
    iso_refs: Optional[List[str]] = None
    failure_rate: Optional[float] = Field(None, ge=0, le=1)
    detection_hours: Optional[float] = Field(None, ge=0, le=8760)
    response_hours: Optional[float] = Field(None, ge=0, le=8760)
    event_ids: Optional[List[str]] = None
    in_place: Optional[float] = Field(None, ge=0, le=1)
    attack_mitigation_ids: Optional[List[str]] = None
    technique_ids: Optional[List[str]] = None
    horizon_from_year: Optional[int] = None
    stops_exposure: Optional[bool] = None
    exposure_confidentiality_years: Optional[float] = None


class ControlOut(_Out):
    name: str
    business_unit_id: str
    description: Optional[str] = None
    control_type: str
    implementation_status: str
    effectiveness_rating: Optional[int] = None
    owner_id: Optional[str] = None
    risk_ids: List[str] = []
    implementation_cost: Optional[float] = None
    annual_cost: Optional[float] = None
    lifetime_years: float = 3.0
    frequency_reduction: Optional[float] = None
    impact_reduction: Optional[float] = None
    driver_id: Optional[str] = None
    driver_reduction: Optional[float] = None
    iso_refs: List[str] = []
    failure_rate: Optional[float] = None
    detection_hours: Optional[float] = None
    response_hours: Optional[float] = None
    event_ids: List[str] = []
    in_place: Optional[float] = None
    attack_mitigation_ids: List[str] = []
    technique_ids: List[str] = []
    horizon_from_year: Optional[int] = None
    stops_exposure: bool = False
    exposure_confidentiality_years: Optional[float] = None
    conclusions: Dict[str, Dict[str, Any]] = Field({}, description="AssuranceMesh's latest conclusion in each "
                                                   "dimension, as of the last sync (read only)")
    assurance: Dict[str, Any] = Field({}, description="what they mean here: state, factor (the share of its effect that "
                                                      "counts) and effective_factor_source (read only)")
    assurance_override: Dict[str, Any] = {}


# -- Threats, threat actors and weaknesses (docs/THREATS.md) --------------------

ThreatActorType = Literal["CRIMINAL", "STATE", "INSIDER", "HACKTIVIST", "COMPETITOR", "ACCIDENTAL", "OTHER"]
WeaknessType = Literal["TECHNICAL", "PROCESS", "PEOPLE", "SUPPLIER", "PHYSICAL"]


class ThreatActorCreate(_In):
    name: str
    actor_type: ThreatActorType = "CRIMINAL"
    motivation: Optional[str] = None
    capability: Optional[int] = Field(None, ge=1, le=5, description="1 = opportunist .. 5 = most capable")
    attack_group_id: Optional[str] = Field(None, description="the MITRE ATT&CK group it matches, e.g. G0034")
    description: Optional[str] = None


class ThreatActorUpdate(_In):
    name: Optional[str] = None
    actor_type: Optional[ThreatActorType] = None
    motivation: Optional[str] = None
    capability: Optional[int] = Field(None, ge=1, le=5)
    attack_group_id: Optional[str] = None
    description: Optional[str] = None


class ThreatActorOut(_Out):
    name: str
    actor_type: str
    motivation: Optional[str] = None
    capability: Optional[int] = None
    attack_group_id: Optional[str] = None
    description: Optional[str] = None


class ThreatCreate(_In):
    name: str
    actor_ids: List[str] = []
    technique_ids: List[str] = Field([], description="MITRE ATT&CK techniques it uses, e.g. T1566.001")
    arrival: Optional[Dict[str, Any]] = Field(None, description="When it becomes real, for the multi-year horizon: {p10, p90, as_of, source} (years)")
    description: Optional[str] = None


class ThreatUpdate(_In):
    name: Optional[str] = None
    actor_ids: Optional[List[str]] = None
    technique_ids: Optional[List[str]] = None
    arrival: Optional[Dict[str, Any]] = None
    description: Optional[str] = None


class ThreatOut(_Out):
    name: str
    actor_ids: List[str] = []
    technique_ids: List[str] = []
    arrival: Optional[Dict[str, Any]] = None
    description: Optional[str] = None


class WeaknessCreate(_In):
    name: str
    weakness_type: WeaknessType = "TECHNICAL"
    asset_ids: List[str] = []
    cves: List[str] = Field([], description="the CVEs it covers, e.g. CVE-2024-3400")
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


class WeaknessUpdate(_In):
    name: Optional[str] = None
    weakness_type: Optional[WeaknessType] = None
    asset_ids: Optional[List[str]] = None
    cves: Optional[List[str]] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


class WeaknessOut(_Out):
    name: str
    weakness_type: str
    asset_ids: List[str] = []
    cves: List[str] = []
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


# -- Third parties: suppliers, services, customers --------------------------------

Tier = Literal["CRITICAL", "IMPORTANT", "STANDARD"]
Criticality = Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
Regulation = Literal["NIS2_ESSENTIAL", "NIS2_IMPORTANT", "DORA", "CER", "GDPR", "OTHER"]


class SupplierCreate(_In):
    name: str
    tier: Tier = "STANDARD"
    description: Optional[str] = None
    country: Optional[str] = None
    owner_id: Optional[str] = None
    contract_start: Optional[str] = None
    contract_end: Optional[str] = None
    next_review: Optional[str] = None
    processes_personal_data: bool = False
    data_locations: List[str] = []
    certifications: List[str] = []
    exit_plan: bool = False
    exit_weeks: Optional[float] = Field(None, ge=0)
    exit_cost: Optional[float] = Field(None, ge=0)
    exit_alternative: Optional[str] = Field(None, max_length=500)
    exit_tested: Optional[str] = None
    subcontractor_ids: List[str] = []
    lei: Optional[str] = None
    company_number: Optional[str] = None
    parent_company: Optional[str] = None


class SupplierUpdate(_In):
    name: Optional[str] = None
    tier: Optional[Tier] = None
    description: Optional[str] = None
    country: Optional[str] = None
    owner_id: Optional[str] = None
    contract_start: Optional[str] = None
    contract_end: Optional[str] = None
    next_review: Optional[str] = None
    processes_personal_data: Optional[bool] = None
    data_locations: Optional[List[str]] = None
    certifications: Optional[List[str]] = None
    exit_plan: Optional[bool] = None
    exit_weeks: Optional[float] = Field(None, ge=0)
    exit_cost: Optional[float] = Field(None, ge=0)
    exit_alternative: Optional[str] = Field(None, max_length=500)
    exit_tested: Optional[str] = None
    subcontractor_ids: Optional[List[str]] = None
    lei: Optional[str] = None
    company_number: Optional[str] = None
    parent_company: Optional[str] = None


class SupplierOut(_Out):
    name: str
    tier: str
    description: Optional[str] = None
    country: Optional[str] = None
    owner_id: Optional[str] = None
    contract_start: Optional[str] = None
    contract_end: Optional[str] = None
    next_review: Optional[str] = None
    processes_personal_data: bool = False
    data_locations: List[str] = []
    certifications: List[str] = []
    exit_plan: bool = False
    exit_weeks: Optional[float] = Field(None, ge=0)
    exit_cost: Optional[float] = Field(None, ge=0)
    exit_alternative: Optional[str] = Field(None, max_length=500)
    exit_tested: Optional[str] = None
    subcontractor_ids: List[str] = []
    lei: Optional[str] = None
    company_number: Optional[str] = None
    parent_company: Optional[str] = None


IncidentStatus = Literal["OPEN", "CONTAINED", "RESOLVED", "CLOSED"]


class IncidentCreate(_In):
    title: str
    detected_at: str = Field(..., description="When we became aware, local time YYYY-MM-DDTHH:MM")
    status: IncidentStatus = "OPEN"
    description: Optional[str] = None
    service_ids: List[str] = []
    supplier_ids: List[str] = []
    risk_id: Optional[str] = None
    owner_id: Optional[str] = None
    nis2_significant: Optional[bool] = None
    resolved_at: Optional[str] = None
    root_cause: Optional[str] = None
    financial_impact: Optional[float] = Field(None, ge=0)
    notifications: Dict[str, str] = {}


class IncidentUpdate(_In):
    title: Optional[str] = None
    detected_at: Optional[str] = None
    status: Optional[IncidentStatus] = None
    description: Optional[str] = None
    service_ids: Optional[List[str]] = None
    supplier_ids: Optional[List[str]] = None
    risk_id: Optional[str] = None
    owner_id: Optional[str] = None
    nis2_significant: Optional[bool] = None
    resolved_at: Optional[str] = None
    root_cause: Optional[str] = None
    financial_impact: Optional[float] = Field(None, ge=0)
    notifications: Optional[Dict[str, str]] = None


class IncidentOut(_Out):
    title: str
    detected_at: str
    status: str
    description: Optional[str] = None
    service_ids: List[str] = []
    supplier_ids: List[str] = []
    risk_id: Optional[str] = None
    owner_id: Optional[str] = None
    nis2_significant: Optional[bool] = None
    resolved_at: Optional[str] = None
    root_cause: Optional[str] = None
    financial_impact: Optional[float] = None
    notifications: Dict[str, str] = {}


class NotificationSent(_In):
    key: str = Field(..., description="e.g. nis2:early_warning or customer:<id>")
    sent_at: Optional[str] = Field(None, description="default now; empty string undoes it")


ObjectiveCriticality = Literal["MISSION_CRITICAL", "IMPORTANT", "SUPPORTING"]


class DriverCreate(_In):
    name: str
    description: Optional[str] = None
    owner_id: Optional[str] = None
    level: float = Field(1.0, ge=0.05, le=20)
    uncertainty: float = Field(1.0, ge=1, le=10)
    indicator: Optional[str] = None


class DriverUpdate(_In):
    name: Optional[str] = None
    description: Optional[str] = None
    owner_id: Optional[str] = None
    level: Optional[float] = Field(None, ge=0.05, le=20)
    uncertainty: Optional[float] = Field(None, ge=1, le=10)
    indicator: Optional[str] = None


class DriverOut(_Out):
    name: str
    description: Optional[str] = None
    owner_id: Optional[str] = None
    level: float = 1.0
    uncertainty: float = 1.0
    indicator: Optional[str] = None


class DriverEffectCreate(_In):
    driver_id: str
    risk_id: str
    frequency_sensitivity: float = Field(1.0, ge=0, le=3)
    impact_sensitivity: float = Field(0.0, ge=0, le=3)
    rationale: Optional[str] = None


class DriverEffectUpdate(_In):
    frequency_sensitivity: Optional[float] = Field(None, ge=0, le=3)
    impact_sensitivity: Optional[float] = Field(None, ge=0, le=3)
    rationale: Optional[str] = None


class DriverEffectOut(_Out):
    driver_id: str
    risk_id: str
    frequency_sensitivity: float = 1.0
    impact_sensitivity: float = 0.0
    rationale: Optional[str] = None


class CausesIn(_In):
    happened: List[str] = Field(default_factory=list, description="ids of the risks that happened this year")
    not_happened: List[str] = Field(default_factory=list, description="ids of the risks that did not")
    bad_years: List[str] = Field(default_factory=list, description="ids of the drivers having a 1-in-10 bad year")
    good_years: List[str] = Field(default_factory=list, description="ids of the drivers that are not")


class WhatIf(_In):
    levels: Dict[str, float] = Field(..., description="driver id -> level to try")


class ScenarioIn(_In):
    name: Optional[str] = None
    description: Optional[str] = None
    driver_levels: Optional[Dict[str, float]] = None
    risk_factors: Optional[Dict[str, Dict[str, float]]] = None
    outage_supplier_id: Optional[str] = None
    outage_service_id: Optional[str] = None
    outage_hours: Optional[float] = Field(None, ge=0)
    likelihood: Optional[str] = None


class ScenarioOut(_Out):
    name: str
    description: Optional[str] = None
    driver_levels: Dict[str, float] = {}
    risk_factors: Dict[str, Dict[str, float]] = {}
    outage_supplier_id: Optional[str] = None
    outage_service_id: Optional[str] = None
    outage_hours: Optional[float] = None
    likelihood: Optional[str] = None


class ObjectiveCreate(_In):
    name: str
    criticality: ObjectiveCriticality = "IMPORTANT"
    description: Optional[str] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    service_ids: List[str] = []
    kpi: Optional[str] = None
    target_date: Optional[str] = None
    tolerance_loss: Optional[float] = Field(None, ge=0)
    tolerance_probability: Optional[float] = Field(None, gt=0, lt=1)


class ObjectiveUpdate(_In):
    name: Optional[str] = None
    criticality: Optional[ObjectiveCriticality] = None
    description: Optional[str] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    service_ids: Optional[List[str]] = None
    kpi: Optional[str] = None
    target_date: Optional[str] = None
    tolerance_loss: Optional[float] = Field(None, ge=0)
    tolerance_probability: Optional[float] = Field(None, gt=0, lt=1)


class ObjectiveOut(_Out):
    name: str
    criticality: str
    description: Optional[str] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    service_ids: List[str] = []
    kpi: Optional[str] = None
    target_date: Optional[str] = None
    tolerance_loss: Optional[float] = None
    tolerance_probability: Optional[float] = None


PolicyStatus = Literal["IN_FORCE", "PROPOSED"]


class PolicyCreate(_In):
    name: str
    risk_ids: List[str] = Field(..., min_length=1, description="the risks it covers")
    status: PolicyStatus = Field("IN_FORCE", description="PROPOSED: an alternative, valued in the decisions")
    insurer: Optional[str] = None
    policy_number: Optional[str] = None
    description: Optional[str] = None
    owner_id: Optional[str] = None
    deductible: float = Field(0.0, ge=0, description="per event")
    limit: Optional[float] = Field(None, gt=0, description="per event; null: no limit")
    aggregate_deductible: float = Field(0.0, ge=0, description="per year, on what the per-event terms recover")
    aggregate_limit: Optional[float] = Field(None, gt=0, description="per year; null: no limit")
    premium: float = Field(0.0, ge=0, description="per year")
    renewal_date: Optional[str] = None


class PolicyUpdate(_In):
    name: Optional[str] = None
    risk_ids: Optional[List[str]] = None
    status: Optional[PolicyStatus] = None
    insurer: Optional[str] = None
    policy_number: Optional[str] = None
    description: Optional[str] = None
    owner_id: Optional[str] = None
    deductible: Optional[float] = Field(None, ge=0)
    limit: Optional[float] = Field(None, gt=0)
    aggregate_deductible: Optional[float] = Field(None, ge=0)
    aggregate_limit: Optional[float] = Field(None, gt=0)
    premium: Optional[float] = Field(None, ge=0)
    renewal_date: Optional[str] = None


class PolicyOut(_Out):
    name: str
    status: str
    insurer: Optional[str] = None
    policy_number: Optional[str] = None
    description: Optional[str] = None
    owner_id: Optional[str] = None
    risk_ids: List[str] = []
    deductible: float = 0.0
    limit: Optional[float] = None
    aggregate_deductible: float = 0.0
    aggregate_limit: Optional[float] = None
    premium: float = 0.0
    renewal_date: Optional[str] = None


AcceptanceParty = Literal["INTERNAL", "CUSTOMER", "REGULATOR"]


class AcceptanceCreate(_In):
    risk_id: str
    justification: str = Field(..., min_length=1)
    party: AcceptanceParty = "INTERNAL"
    accepted_by: Optional[str] = Field(None, description="the name; or give accepted_by_id")
    accepted_by_id: Optional[str] = Field(None, description="the person, when it is one of ours")
    customer_id: Optional[str] = Field(None, description="whose acceptance, for a customer's")
    accepted_on: Optional[str] = Field(None, description="YYYY-MM-DD; default today")
    scope: Optional[str] = None
    valid_until: str = Field(..., description="YYYY-MM-DD; to be decided again after it")
    reference: str = Field(..., min_length=1, description="where the decision is written down")


class AcceptanceUpdate(_In):
    """What was decided is locked: withdraw it and record a new acceptance instead."""
    reference: Optional[str] = None
    withdrawn_on: Optional[str] = Field(None, description="YYYY-MM-DD: it no longer holds")


class AcceptanceOut(_Out):
    risk_id: str
    risk: str
    party: str
    accepted_by: str
    accepted_by_id: Optional[str] = None
    customer_id: Optional[str] = None
    customer: Optional[str] = None
    accepted_on: str
    justification: str
    scope: Optional[str] = None
    valid_until: Optional[str] = None
    reference: Optional[str] = None
    withdrawn_on: Optional[str] = None
    accepted_loss: Optional[float] = Field(None, description="the risk's expected loss a year when it was accepted")
    loss_now: Optional[float] = None
    accepted_tail: Optional[float] = Field(None, description="its average loss in the worst 1% of years, then")
    tail_now: Optional[float] = None
    recorded_on: Optional[str] = Field(None, description="the day it was recorded here")
    status: str = Field(..., description="VALID, LOSS_HIGHER, TAIL_HIGHER, EXPIRED, REPLACED or WITHDRAWN")


class DecisionOption(_In):
    name: str = Field(..., min_length=1)
    cost: Optional[float] = Field(None, ge=0, description="a year")
    note: Optional[str] = None


class DecisionCreate(_In):
    name: str = Field(..., min_length=1, description="what is to be decided")
    description: Optional[str] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = Field(None, description="the person who follows it up")
    due_on: Optional[str] = Field(None, description="YYYY-MM-DD: when it must be decided")
    options: List[DecisionOption] = Field(default_factory=list, description="at least two before it is decided")
    assumptions: List[str] = Field(default_factory=list)
    premortem: Optional[str] = Field(None, description="what could make it go wrong")
    risk_ids: List[str] = Field(default_factory=list)
    control_ids: List[str] = Field(default_factory=list)
    supplier_ids: List[str] = Field(default_factory=list)
    objective_ids: List[str] = Field(default_factory=list)
    kri_ids: List[str] = Field(default_factory=list, description="the early signals to watch")
    replaces_id: Optional[str] = Field(None, description="the decision it takes the place of")
    reference: Optional[str] = None


class DecisionUpdate(DecisionCreate):
    """Everything while it is open; once decided only owner_id, reference, withdrawn_on and more control_ids."""
    name: Optional[str] = Field(None, min_length=1)  # type: ignore[assignment]
    withdrawn_on: Optional[str] = Field(None, description="YYYY-MM-DD: it no longer holds")


class DecisionDecide(_In):
    chosen: str = Field(..., description="the name of one of its options")
    reason: str = Field(..., min_length=1)
    review_on: str = Field(..., description="YYYY-MM-DD: when to look at it again")
    decided_by: Optional[str] = Field(None, description="the name; or give decided_by_id")
    decided_by_id: Optional[str] = None
    decided_on: Optional[str] = Field(None, description="YYYY-MM-DD; default today")
    reference: Optional[str] = Field(None, description="where it is written down")


class DecisionReview(_In):
    outcome: Literal["STANDS", "DECIDE_AGAIN"]
    note: str = Field(..., min_length=1, description="how the assumptions held")
    review_on: Optional[str] = Field(None, description="YYYY-MM-DD: the next look, when it stands")
    by: Optional[str] = Field(None, description="default: who is signed in")


class DecisionOut(_Out):
    name: str
    description: Optional[str] = None
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    owner: Optional[str] = None
    due_on: Optional[str] = None
    options: List[Dict[str, Any]]
    assumptions: List[str]
    premortem: Optional[str] = None
    risk_ids: List[str]
    control_ids: List[str]
    supplier_ids: List[str]
    objective_ids: List[str]
    kri_ids: List[str]
    about: Dict[str, List[str]] = Field(..., description="the names of what it is about")
    controls: List[Dict[str, str]]
    replaces_id: Optional[str] = None
    replaces: Optional[str] = None
    replaced_by: Optional[str] = None
    chosen: Optional[str] = None
    reason: Optional[str] = None
    decided_on: Optional[str] = None
    decided_by: Optional[str] = None
    decided_by_id: Optional[str] = None
    reference: Optional[str] = None
    review_on: Optional[str] = None
    withdrawn_on: Optional[str] = None
    reviews: List[Dict[str, Any]]
    status: str = Field(..., description="OPEN, OVERDUE, STANDS, REVIEW_DUE, SIGNAL_RED, LOSS_HIGHER, TAIL_HIGHER, "
                                         "DECIDE_AGAIN, REPLACED or WITHDRAWN")
    look: List[Dict[str, Any]] = Field(..., description="every reason to look at it: code, item, then, now")
    compared: List[Dict[str, Any]] = Field(..., description="per risk and KRI, the figures when decided and now")


class ObservationCreate(_In):
    date: str
    category: str
    count: int = Field(1, ge=0)
    loss: Optional[float] = Field(None, ge=0)
    outage_hours: Optional[float] = Field(None, ge=0, lt=1e6)   # hours down per event; 0: nothing was down
    penalties_paid: Optional[float] = Field(None, ge=0)          # of the loss, paid to customers
    business_unit_id: Optional[str] = None
    supplier_id: Optional[str] = None
    risk_id: Optional[str] = None
    description: Optional[str] = None
    source: Optional[str] = None


class ObservationUpdate(_In):
    date: Optional[str] = None
    category: Optional[str] = None
    count: Optional[int] = Field(None, ge=0)
    loss: Optional[float] = Field(None, ge=0)
    outage_hours: Optional[float] = Field(None, ge=0, lt=1e6)   # hours down per event; 0: nothing was down
    penalties_paid: Optional[float] = Field(None, ge=0)          # of the loss, paid to customers
    business_unit_id: Optional[str] = None
    supplier_id: Optional[str] = None
    risk_id: Optional[str] = None
    description: Optional[str] = None
    source: Optional[str] = None


class ObservationOut(_Out):
    date: str
    category: str
    count: int = 1
    loss: Optional[float] = None
    outage_hours: Optional[float] = None
    penalties_paid: Optional[float] = None
    business_unit_id: Optional[str] = None
    supplier_id: Optional[str] = None
    risk_id: Optional[str] = None
    description: Optional[str] = None
    source: Optional[str] = None


class BenchmarkCreate(_In):
    name: str
    category: str
    source: Optional[str] = None
    year: Optional[int] = None
    events_per_year: Optional[float] = Field(None, ge=0)
    loss_p10: Optional[float] = Field(None, gt=0)
    loss_p90: Optional[float] = Field(None, gt=0)
    weight: float = Field(1.0, gt=0)
    notes: Optional[str] = None


class BenchmarkUpdate(_In):
    name: Optional[str] = None
    category: Optional[str] = None
    source: Optional[str] = None
    year: Optional[int] = None
    events_per_year: Optional[float] = Field(None, ge=0)
    loss_p10: Optional[float] = Field(None, gt=0)
    loss_p90: Optional[float] = Field(None, gt=0)
    weight: Optional[float] = Field(None, gt=0)
    notes: Optional[str] = None


class BenchmarkOut(_Out):
    name: str
    category: str
    source: Optional[str] = None
    year: Optional[int] = None
    events_per_year: Optional[float] = None
    loss_p10: Optional[float] = None
    loss_p90: Optional[float] = None
    weight: float = 1.0
    notes: Optional[str] = None


class CalibrationApply(_In):
    frequency: bool = True
    impact: bool = True
    expert_years: float = Field(2.0, gt=0)
    expert_events: float = Field(5.0, gt=0)
    uncertain: bool = False
    tail: bool = False   # the spliced loss: calibrated lognormal body and a GPD tail
    outage: bool = False   # the outage duration calibrated from the observed outages' hours
    reason: Optional[str] = Field(None, max_length=2000)   # why: recorded in the audit log


class ResidualExplanation(_In):
    reason: str = Field(..., min_length=1, max_length=2000)   # kept on the risk and in the audit log


class OneEstimate(_In):
    is_from: Literal["before", "after"]   # the one estimate is the loss before the controls, or with them in place
    reason: str = Field("", max_length=2000)


class AssuranceOverride(_In):
    reason: str = Field(..., min_length=1, max_length=2000)
    expires: str = Field(..., description="the last day it counts (YYYY-MM-DD)")


class CalibrationKeep(_In):
    reason: str = Field(..., min_length=1, max_length=2000)   # why the estimate stays: in the audit log
    expert_years: float = Field(2.0, gt=0)
    expert_events: float = Field(5.0, gt=0)


class CorrelationCreate(_In):
    risk_a_id: str
    risk_b_id: str
    coefficient: float = Field(..., ge=-0.99, le=0.99)
    rationale: Optional[str] = None


class CorrelationUpdate(_In):
    risk_a_id: Optional[str] = None
    risk_b_id: Optional[str] = None
    coefficient: Optional[float] = Field(None, ge=-0.99, le=0.99)
    rationale: Optional[str] = None


class CorrelationOut(_Out):
    risk_a_id: str
    risk_b_id: str
    coefficient: float
    rationale: Optional[str] = None


class SharedWeaknessCreate(_In):
    name: str = Field(..., min_length=1)
    control_ids: List[str] = Field(..., min_length=1, description="controls that tend to fail together; one is enough "
                                                                  "with a chance")
    degree: float = Field(..., ge=0, le=1, description="a judgement; 1: they always fail together; 0 only with a chance")
    reason: str = Field(..., min_length=1, description="why, and what the degree rests on")
    supplier_id: Optional[str] = Field(None, description="the supplier they all rest on, if that is why")
    chance: Optional[float] = Field(None, gt=0, lt=1, description="the chance that all of them fail for a whole year, on "
                                                                  "every risk at once; left out of the figures without it")

    @model_validator(mode="after")
    def _enough(self) -> "SharedWeaknessCreate":
        if self.chance is None and (len(self.control_ids) < 2 or self.degree == 0):
            raise ValueError("give two controls or more and a degree above 0, or a chance")
        return self


class SharedWeaknessUpdate(_In):
    name: Optional[str] = Field(None, min_length=1)
    control_ids: Optional[List[str]] = Field(None, min_length=1)
    degree: Optional[float] = Field(None, ge=0, le=1)
    reason: Optional[str] = Field(None, min_length=1)
    supplier_id: Optional[str] = None
    chance: Optional[float] = Field(None, gt=0, lt=1)


class SharedWeaknessOut(_Out):
    name: str
    control_ids: List[str]
    degree: float
    reason: str
    supplier_id: Optional[str] = None
    chance: Optional[float] = None


class AppetitePoint(BaseModel):
    loss: float = Field(..., gt=0)
    probability: float = Field(..., gt=0, lt=1)


class AppetiteCreate(_In):
    name: str
    points: List[AppetitePoint]
    business_unit_id: Optional[str] = None
    statement: Optional[str] = None
    owner_id: Optional[str] = None


class AppetiteUpdate(_In):
    name: Optional[str] = None
    points: Optional[List[AppetitePoint]] = None
    business_unit_id: Optional[str] = None
    statement: Optional[str] = None
    owner_id: Optional[str] = None


class AppetiteOut(_Out):
    name: str
    points: List[Dict[str, float]] = []
    business_unit_id: Optional[str] = None
    statement: Optional[str] = None
    owner_id: Optional[str] = None


class ServiceCreate(_In):
    name: str
    business_unit_id: str
    description: Optional[str] = None
    criticality: Criticality = "MEDIUM"
    owner_id: Optional[str] = None
    asset_ids: List[str] = []
    supplier_ids: List[str] = []
    redundant_supplier_ids: List[str] = Field([], description="of supplier_ids, those that back each other up")
    redundancy_groups: List[List[str]] = Field([], description="more groups of supplier_ids that back each other "
                                                               "up; a supplier is replaced only by its own group")
    failover_hours: Optional[float] = Field(None, ge=0)
    failover_failure: Optional[float] = Field(None, ge=0, le=1, description="the chance that the failover does "
                                              "not work when it is needed; not set: taken to always work")
    rto_hours: Optional[float] = Field(None, ge=0)
    tolerance_hours: Optional[float] = Field(None, gt=0, lt=1e6)        # how long it may be down
    tolerance_probability: Optional[float] = Field(None, gt=0, lt=1)    # accepted chance a year beyond it
    rpo_hours: Optional[float] = Field(None, ge=0)
    outage_cost_per_hour: Optional[float] = Field(None, ge=0)
    ict_service_type: Optional[str] = None
    data_locations: List[str] = []


class ServiceUpdate(_In):
    name: Optional[str] = None
    business_unit_id: Optional[str] = None
    description: Optional[str] = None
    criticality: Optional[Criticality] = None
    owner_id: Optional[str] = None
    asset_ids: Optional[List[str]] = None
    supplier_ids: Optional[List[str]] = None
    redundant_supplier_ids: Optional[List[str]] = None
    redundancy_groups: Optional[List[List[str]]] = None
    failover_hours: Optional[float] = Field(None, ge=0)
    failover_failure: Optional[float] = Field(None, ge=0, le=1, description="the chance that the failover does "
                                              "not work when it is needed; not set: taken to always work")
    rto_hours: Optional[float] = Field(None, ge=0)
    tolerance_hours: Optional[float] = Field(None, gt=0, lt=1e6)        # how long it may be down
    tolerance_probability: Optional[float] = Field(None, gt=0, lt=1)    # accepted chance a year beyond it
    rpo_hours: Optional[float] = Field(None, ge=0)
    outage_cost_per_hour: Optional[float] = Field(None, ge=0)
    ict_service_type: Optional[str] = None
    data_locations: Optional[List[str]] = None


class ServiceOut(_Out):
    name: str
    business_unit_id: str
    description: Optional[str] = None
    criticality: str
    owner_id: Optional[str] = None
    asset_ids: List[str] = []
    supplier_ids: List[str] = []
    redundant_supplier_ids: List[str] = []
    redundancy_groups: List[List[str]] = []
    failover_hours: Optional[float] = None
    failover_failure: Optional[float] = None
    rto_hours: Optional[float] = None
    tolerance_hours: Optional[float] = None
    tolerance_probability: Optional[float] = None
    rpo_hours: Optional[float] = None
    outage_cost_per_hour: Optional[float] = None
    ict_service_type: Optional[str] = None
    data_locations: List[str] = []


class CustomerCreate(_In):
    name: str
    sector: Optional[str] = None
    regulations: List[Regulation] = []
    service_ids: List[str] = []
    critical_function: bool = False
    account_owner_id: Optional[str] = None
    contract_start: Optional[str] = None
    contract_end: Optional[str] = None
    contract_value: Optional[float] = Field(None, ge=0)
    notification_hours: Optional[float] = Field(None, ge=0)
    audit_rights: bool = False
    exit_support: bool = False
    notes: Optional[str] = None
    penalty_per_hour: Optional[float] = Field(None, ge=0)
    penalty_grace_hours: Optional[float] = Field(None, ge=0)
    penalty_cap: Optional[float] = Field(None, ge=0)
    penalty_annual_cap: Optional[float] = Field(None, ge=0)
    own_loss_per_outage_hour: Optional[float] = Field(None, ge=0)


class CustomerUpdate(_In):
    name: Optional[str] = None
    sector: Optional[str] = None
    regulations: Optional[List[Regulation]] = None
    service_ids: Optional[List[str]] = None
    critical_function: Optional[bool] = None
    account_owner_id: Optional[str] = None
    contract_start: Optional[str] = None
    contract_end: Optional[str] = None
    contract_value: Optional[float] = Field(None, ge=0)
    notification_hours: Optional[float] = Field(None, ge=0)
    audit_rights: Optional[bool] = None
    exit_support: Optional[bool] = None
    notes: Optional[str] = None
    penalty_per_hour: Optional[float] = Field(None, ge=0)
    penalty_grace_hours: Optional[float] = Field(None, ge=0)
    penalty_cap: Optional[float] = Field(None, ge=0)
    penalty_annual_cap: Optional[float] = Field(None, ge=0)
    own_loss_per_outage_hour: Optional[float] = Field(None, ge=0)


class CustomerOut(_Out):
    name: str
    sector: Optional[str] = None
    regulations: List[str] = []
    service_ids: List[str] = []
    critical_function: bool = False
    account_owner_id: Optional[str] = None
    contract_start: Optional[str] = None
    contract_end: Optional[str] = None
    contract_value: Optional[float] = None
    notification_hours: Optional[float] = None
    audit_rights: bool = False
    exit_support: bool = False
    notes: Optional[str] = None
    penalty_per_hour: Optional[float] = None
    penalty_grace_hours: Optional[float] = None
    penalty_cap: Optional[float] = None
    penalty_annual_cap: Optional[float] = None
    own_loss_per_outage_hour: Optional[float] = None


# -- Events -----------------------------------------------------------------

class RiskEventCreate(_In):
    name: str
    risk_id: str
    date: str = Field(..., examples=["2026-11-24"])
    event_type: RiskEventType = "INCIDENT"
    status: RiskEventStatus = "OPEN"
    description: Optional[str] = None
    impact_description: Optional[str] = None
    financial_impact: Optional[float] = Field(None, ge=0)


class RiskEventUpdate(_In):
    name: Optional[str] = None
    risk_id: Optional[str] = None
    date: Optional[str] = None
    event_type: Optional[RiskEventType] = None
    status: Optional[RiskEventStatus] = None
    description: Optional[str] = None
    impact_description: Optional[str] = None
    financial_impact: Optional[float] = Field(None, ge=0)


class RiskEventOut(_Out):
    name: str
    risk_id: str
    date: str
    event_type: str
    status: str
    description: Optional[str] = None
    impact_description: Optional[str] = None
    financial_impact: Optional[float] = None


class ControlEventCreate(_In):
    control_id: str
    date: str = Field(..., examples=["2026-11-24"])
    event_type: ControlEventType = "TEST"
    status: ControlEventStatus = "IN_PROGRESS"
    description: Optional[str] = None
    tester: Optional[str] = None
    method: Optional[str] = Field(None, description="e.g. re-performance, inspection, inquiry")
    sample_size: Optional[int] = Field(None, ge=0)
    exceptions: Optional[int] = Field(None, ge=0)
    evidence: Optional[str] = Field(None, description="where the evidence is kept")
    dimension: Optional[str] = Field(None, description="what was tested: OPERATING_EFFECTIVENESS (when empty), DESIGN or IMPLEMENTATION")


class ControlEventUpdate(_In):
    control_id: Optional[str] = None
    date: Optional[str] = None
    event_type: Optional[ControlEventType] = None
    status: Optional[ControlEventStatus] = None
    description: Optional[str] = None
    tester: Optional[str] = None
    method: Optional[str] = Field(None, description="e.g. re-performance, inspection, inquiry")
    sample_size: Optional[int] = Field(None, ge=0)
    exceptions: Optional[int] = Field(None, ge=0)
    evidence: Optional[str] = Field(None, description="where the evidence is kept")
    dimension: Optional[str] = Field(None, description="what was tested: OPERATING_EFFECTIVENESS (when empty), DESIGN or IMPLEMENTATION")


class ControlEventOut(_Out):
    control_id: str
    date: str
    event_type: str
    status: str
    description: Optional[str] = None
    tester: Optional[str] = None
    method: Optional[str] = Field(None, description="e.g. re-performance, inspection, inquiry")
    sample_size: Optional[int] = Field(None)
    exceptions: Optional[int] = Field(None)
    evidence: Optional[str] = Field(None, description="where the evidence is kept")
    dimension: Optional[str] = Field(None, description="what was tested: OPERATING_EFFECTIVENESS (when empty), DESIGN or IMPLEMENTATION")


# -- Audit ------------------------------------------------------------------

class AuditEntryOut(_Out):
    seq: int
    action: str
    entity_type: str
    entity_id: Optional[str] = None
    details: Optional[str] = None
    user_id: str
    timestamp: str
    source: str
    reason: Optional[str] = None
    changes: Optional[Dict[str, Any]] = Field(None, description="{field: [before, after]}")
    state_hash: Optional[str] = None
    prev_hash: str
    hash: str


# -- Simulation -------------------------------------------------------------

class AnalysisRequestRef(_In):
    """The request in another application (ContractMesh) that this analysis answers, and what it was based on.
    RiskMesh records it with the run, as the caller's statement; nothing in it changes the calculation."""
    app: str = Field(..., min_length=1, max_length=40, description="e.g. contractmesh")
    id: str = Field(..., min_length=1, max_length=80, description="the request's id there")
    question: Optional[str] = Field(None, max_length=2000)
    control_status: List[Dict[str, Any]] = Field(
        default_factory=list, max_length=500,
        description="the status of the controls concerned, as the caller last read it from AssuranceMesh")


class SimulationRequest(_In):
    engine: Literal["analytic", "monte_carlo"] = Field(
        "analytic", description="analytic = exact distributions via FFT; monte_carlo = simulation")
    n_trials: int = Field(50_000, ge=100, le=1_000_000, description="Monte Carlo only")
    seed: Optional[int] = Field(42, description="Monte Carlo only: the same seed gives the same figures; null for "
                                                "other years each time")
    vary_drivers: bool = Field(False, description="Analytic only: include the drivers' variation from year to "
                                                   "year, without simulation")
    residual: bool = True
    unit_id: Optional[str] = Field(None, description="Only risks in this unit and its children")
    cache: bool = Field(True, description="Reuse a stored run with the same data and settings")
    label: Optional[str] = Field(None, max_length=200, description="Name the run, e.g. 'Board meeting'")
    request: Optional[AnalysisRequestRef] = Field(None, description="The request in another application this answers")


class RunLabel(_In):
    label: Optional[str] = Field(None, max_length=200)


# -- Users and login --------------------------------------------------------------

Role = Literal["viewer", "editor", "admin"]


class LoginRequest(_In):
    username: str = Field(..., max_length=200)
    password: str = Field(..., max_length=1024)


class _NewPassword(_In):
    revoke_api_tokens: bool = Field(False, description="Also end the user's API tokens (sessions always end)")


class PasswordChange(_NewPassword):
    current_password: str = Field(..., max_length=1024)
    new_password: str = Field(..., min_length=10, max_length=1024)


class PasswordSet(_NewPassword):
    password: str = Field(..., min_length=10, max_length=1024)


class UserCreate(_In):
    username: str
    role: Role = "viewer"
    password: str = Field(..., min_length=10, max_length=1024)
    display_name: Optional[str] = None
    email: Optional[str] = None


class UserUpdate(_In):
    role: Optional[Role] = None
    display_name: Optional[str] = None
    email: Optional[str] = None
    active: Optional[bool] = None


class AcceptedFigures(_In):
    run_id: str = Field(..., description="the prepared run whose uncertain figures are accepted")
    figures: List[str] = Field(..., max_length=2000, description="exactly the ids in `uncertain`")
    reason: str = Field(..., min_length=10, max_length=1000)


class ImpactPreview(_In):
    impact: Spec = Field(..., examples=[{"dist": "lognorm_percentiles", "min": 0, "p_low": 50, "low": 40_000,
                                          "p_high": 80, "high": 90_000}])


class PeriodReopen(_In):
    reason: str = Field(..., min_length=1, max_length=1000,
                        description="why the period is reopened; its figures are kept as an earlier version")


class PeriodClose(_In):
    note: Optional[str] = Field(None, max_length=1000)
    accept: Optional[AcceptedFigures] = None


class AnchorCreate(_In):
    reason: Optional[str] = Field(None, max_length=500)


class TokenCreate(_In):
    name: str = Field(..., min_length=1, max_length=100)
    days: Optional[int] = Field(365, ge=1, le=3650, description="null = does not expire")


class CustomerTokenCreate(_In):
    name: Optional[str] = Field(None, max_length=100, description="empty = the customer's name")
    days: int = Field(365, ge=1, le=366)


class ReleaseWithdraw(_In):
    reason: str = Field(..., min_length=1, max_length=2000)


# -- sandboxes ------------------------------------------------------------------------------

class SandboxCreate(_In):
    title: str = Field(..., min_length=1, max_length=200)
    purpose: Optional[str] = Field(None, max_length=2000)
    expires_on: Optional[str] = Field(None, description="the last day it can be changed (YYYY-MM-DD); "
                                                        "default: in 90 days")
    source: str = Field("empty", description="empty, copy (everything) or units (unit_ids and those below them)")
    unit_ids: List[str] = Field(default_factory=list, max_length=1000)


class PromotionRequest(_In):
    ids: List[str] = Field(..., min_length=1, max_length=5000, description="what to move: ids in the sandbox")
    mapping: Dict[str, str] = Field(default_factory=dict, description="sandbox id -> the main analysis's id of the "
                                                                      "same kind, to refer to instead")
    as_new: List[str] = Field(default_factory=list, max_length=5000, description="move these as new, with new ids")


class PromotionApply(PromotionRequest):
    preview_hash: str = Field(..., min_length=64, max_length=64)


class SandboxUpdate(_In):
    expires_on: str = Field(..., description="a new last day (YYYY-MM-DD)")


# -- KRIs and findings ----------------------------------------------------------------------

class FindingCreate(_In):
    title: str
    found_at: str
    source_type: str = "AUDIT"
    severity: str = "MEDIUM"
    status: str = "OPEN"
    due_at: Optional[str] = None
    closed_at: Optional[str] = None
    reference: Optional[str] = None
    iso_control: Optional[str] = None
    control_id: Optional[str] = None
    test_id: Optional[str] = Field(None, description="the control test it came from; the two count as one failure")
    business_unit_id: Optional[str] = None
    supplier_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None
    accepted_by: Optional[str] = Field(None, description="who accepted it, when the status is ACCEPTED")
    accepted_until: Optional[str] = None
    acceptance_reason: Optional[str] = None


class FindingUpdate(_In):
    title: Optional[str] = None
    found_at: Optional[str] = None
    source_type: Optional[str] = None
    severity: Optional[str] = None
    status: Optional[str] = None
    due_at: Optional[str] = None
    closed_at: Optional[str] = None
    reference: Optional[str] = None
    iso_control: Optional[str] = None
    control_id: Optional[str] = None
    test_id: Optional[str] = Field(None, description="the control test it came from; the two count as one failure")
    business_unit_id: Optional[str] = None
    supplier_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None
    accepted_by: Optional[str] = Field(None, description="who accepted it, when the status is ACCEPTED")
    accepted_until: Optional[str] = None
    acceptance_reason: Optional[str] = None


class KriCreate(_In):
    name: str
    metric: str = "manual"
    params: Dict[str, Any] = {}
    unit: Optional[str] = None
    green: Optional[float] = None
    red: Optional[float] = None
    driver_id: Optional[str] = None
    driver_at_green: Optional[float] = Field(None, ge=0.05, le=20)
    driver_at_red: Optional[float] = Field(None, ge=0.05, le=20)
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


class KriUpdate(_In):
    name: Optional[str] = None
    metric: Optional[str] = None
    params: Optional[Dict[str, Any]] = None
    unit: Optional[str] = None
    green: Optional[float] = None
    red: Optional[float] = None
    driver_id: Optional[str] = None
    driver_at_green: Optional[float] = Field(None, ge=0.05, le=20)
    driver_at_red: Optional[float] = Field(None, ge=0.05, le=20)
    business_unit_id: Optional[str] = None
    owner_id: Optional[str] = None
    description: Optional[str] = None


class KriReadingCreate(_In):
    date: str
    value: float
    note: Optional[str] = None



class ApplicabilityIn(_In):
    """One line of the statement of applicability (docs/FRAMEWORKS.md)."""
    framework: str = Field(min_length=1, max_length=100)
    control: str = Field(min_length=1, max_length=100)
    applicable: bool
    justification: Optional[str] = Field(default=None, max_length=2000)
    risk_ids: List[str] = Field(default_factory=list, max_length=500)   # the assessed risks it treats
    decided_by_id: Optional[str] = None
    decided_at: Optional[str] = None


class CopulaIn(_In):
    """How correlated risks' bad years are joined (docs/MODEL.md, tail dependence)."""
    copula: Literal["gaussian", "t"] = "gaussian"
    degrees_of_freedom: Optional[float] = Field(default=None, ge=2, le=100)   # t only; default 4
    tail_stress: float = Field(default=0.0, ge=0, le=1)
