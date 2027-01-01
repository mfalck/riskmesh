"""
Excel workbook: download all data as one workbook, edit it, upload it again.

One sheet per entity type, written for people rather than machines:
references are names (a hidden ID column keeps the link stable), lists are
separated by ";", yes/no columns and fixed values get drop-down lists, and a
distribution is a model plus its few numbers. An empty download is the
template for a new organisation.

Upload is checked completely before anything is stored, and can be
previewed (`dry_run`): what would be created, updated, left alone or (with
replace) removed. Rows without an ID are new. Sheets missing from the
workbook are left untouched. With replace=False (merge, the default) rows
missing from a sheet are kept; with replace=True they are deleted.
Everything goes through import_data, so validation, cascades and the audit
log are exactly as for a JSON import.
"""

import contextlib
import io
import json
import re
from collections import Counter
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple, Type, cast

from ..domain import audit, xlsx
from ..domain.branding import Logo, excel_logo
from ..domain.errors import ValidationError
from ..domain.models import (
    ACCEPTANCE_PARTIES,
    CONTROL_EVENT_STATUSES,
    CONTROL_EVENT_TYPES,
    CONTROL_TYPES,
    DATA_TYPES,
    FINDING_SOURCES,
    FINDING_STATUSES,
    IMPLEMENTATION_STATUSES,
    INCIDENT_STATUSES,
    KRI_METRICS,
    OBJECTIVE_CRITICALITIES,
    ORGANIZATION_TYPES,
    POLICY_STATUSES,
    REFERENCES,
    REGULATIONS,
    RISK_EVENT_STATUSES,
    RISK_EVENT_TYPES,
    SERVICE_CRITICALITIES,
    SEVERITIES,
    SUPPLIER_TIERS,
    THREAT_ACTOR_TYPES,
    TREATMENTS,
    WEAKNESS_TYPES,
    Appetite,
    Asset,
    Benchmark,
    BusinessUnit,
    ConsequenceScale,
    Control,
    ControlEvent,
    Correlation,
    Customer,
    Decision,
    Driver,
    DriverEffect,
    Entity,
    Finding,
    Incident,
    InsurancePolicy,
    Kri,
    KriReading,
    Objective,
    Observation,
    OrgDimension,
    OrgNode,
    Person,
    Risk,
    RiskAcceptance,
    RiskEvent,
    Scenario,
    Service,
    SharedWeakness,
    Supplier,
    Threat,
    ThreatActor,
    Weakness,
    new_id,
)
from ..domain.risk_model import negbin_from_range, rate_p90_of
from .core import ServiceCore
from .spreadsheet import append_row, set_value

SEP = "; "
MAX_ERRORS = 25

# distribution model names in the workbook <-> spec keys
MODELS = {"lognormal": "lognorm_p10_p90", "lognormal from min": "lognorm_min_p50_p90",
          "lognormal from percentiles": "lognorm_percentiles", "pert": "pert",
          "triangular": "triangular", "uniform": "uniform", "fixed": "fixed"}
MODEL_NAMES = {v: k for k, v in MODELS.items()}
SPEC_COLUMNS = [("low P10", "p10"), ("high P90", "p90"), ("min", "min"), ("most likely", "mode"),
                ("max", "max"), ("fixed", "value"), ("median P50", "p50"), ("lower percentile", "p_low"),
                ("at lower", "low"), ("upper percentile", "p_high"), ("at upper", "high")]
SPEC_FIELDS = {"lognorm_p10_p90": ("p10", "p90"), "lognorm_min_p50_p90": ("min", "p50", "p90"),
               "lognorm_percentiles": ("min", "p_low", "low", "p_high", "high"),
               "pert": ("min", "mode", "max"),
               "triangular": ("min", "mode", "max"), "uniform": ("min", "max"), "fixed": ("value",)}


class Col:
    """One column: header, model field, how to read/write it."""

    def __init__(self, header: str, field: str, kind: str = "text", required: bool = False,
                 values: Tuple[str, ...] = (), ref: Optional[Type[Entity]] = None, width: int = 18,
                 note: str = "", aliases: Tuple[str, ...] = ()):
        self.header, self.field, self.kind, self.required = header, field, kind, required
        self.values, self.ref, self.width, self.note = values, ref, width, note
        self.aliases = aliases   # earlier or other headers of the column, read as this one

    @property
    def target(self) -> Type[Entity]:
        """The entity type a reference column points to."""
        assert self.ref is not None, f"column {self.header!r} is not a reference"
        return self.ref


def _spec_cols(prefix: str, field: str) -> List[Col]:
    return ([Col(f"{prefix}: model", field, "spec_model", values=tuple(MODELS), width=14)]
            + [Col(f"{prefix}: {label}", field, "spec_value", width=12, note=key) for label, key in SPEC_COLUMNS])


# json fields whose empty value is None, not {} (so a round trip changes nothing)
NONE_WHEN_EMPTY = ("horizon", "arrival", "sheet_source")

SHEETS: List[Tuple[str, Type[Entity], List[Col]]] = [
    ("Dimensions", OrgDimension, [
        Col("Name", "name", required=True, width=24), Col("Description", "description", width=40),
        Col("Places accountability", "accountable", "bool", width=13)]),
    ("Dimension values", OrgNode, [
        Col("Name", "name", required=True, width=28),
        Col("Dimension", "dimension_id", "ref", required=True, ref=OrgDimension, width=24),
        Col("Parent", "parent_id", "ref", ref=OrgNode, width=24), Col("Code", "code", width=10),
        Col("Owner", "owner_id", "ref", ref=Person, width=20), Col("Description", "description", width=40)]),
    ("Organisation", BusinessUnit, [
        Col("Name", "name", required=True, width=28), Col("Number", "number", width=11),
        Col("Org. number", "code", width=12, aliases=("code", "org number", "org.nr.", "org. nr.", "orgnr",
                                                      "sap", "sap number", "cost center", "cost centre")),
        Col("Type", "organization_type", "enum", values=ORGANIZATION_TYPES, width=14),
        Col("Parent", "parent_id", "ref", ref=BusinessUnit, width=24),
        Col("Risk owner", "risk_owner_id", "ref", ref=Person, width=20),
        Col("Delegates", "delegate_ids", "refs", ref=Person, width=24),
        Col("LEI", "lei", width=22), Col("Country", "country", width=9),
        Col("Dimension values", "dimension_node_ids", "refs", ref=OrgNode, width=28),
        Col("Closed on", "closed_on", "date", width=12),
        Col("Description", "description", width=40)]),
    ("People", Person, [
        Col("Name", "name", required=True, width=24), Col("Title", "title", width=20),
        Col("Email", "email", width=28)]),
    ("Consequence scales", ConsequenceScale, [
        Col("Name", "name", required=True, width=20),
        Col("Levels (one per line, lowest first)", "levels", "lines", required=True, width=48),
        Col("Amount at level 1", "base_amount", "number", required=True, width=14),
        Col("Factor per level", "factor", "number", required=True, width=10),
        Col("Description", "description", width=40)]),
    ("Assets", Asset, [
        Col("Name", "name", required=True, width=26), Col("Type", "asset_type", required=True, width=14),
        Col("Organisation", "business_unit_id", "ref", required=True, ref=BusinessUnit, width=22),
        Col("Criticality", "criticality", width=12), Col("Value", "value", "number", width=14),
        Col("Description", "description", width=40)]),
    ("Suppliers", Supplier, [
        Col("Name", "name", required=True, width=26),
        Col("Tier", "tier", "enum", values=SUPPLIER_TIERS, width=12), Col("Country", "country", width=10),
        Col("Relationship owner", "owner_id", "ref", ref=Person, width=20),
        Col("Contract start", "contract_start", "date", width=13), Col("Contract end", "contract_end", "date", width=13),
        Col("Next review", "next_review", "date", width=13),
        Col("Personal data", "processes_personal_data", "bool", width=10),
        Col("Data locations", "data_locations", "list", width=16),
        Col("Certifications", "certifications", "list", width=24),
        Col("Exit plan", "exit_plan", "bool", width=10),
        Col("Exit weeks", "exit_weeks", "number", width=10, note="how long leaving it takes"),
        Col("Exit cost", "exit_cost", "number", width=12),
        Col("Exit alternative", "exit_alternative", width=24),
        Col("Exit plan tested", "exit_tested", "date", width=12),
        Col("Subcontractors", "subcontractor_ids", "refs", ref=Supplier, width=26),
        Col("LEI", "lei", width=22), Col("Company number", "company_number", width=14),
        Col("Ultimate parent", "parent_company", width=22),
        Col("Description", "description", width=40)]),
    ("Services", Service, [
        Col("Name", "name", required=True, width=28),
        Col("Delivered by", "business_unit_id", "ref", required=True, ref=BusinessUnit, width=22),
        Col("Criticality", "criticality", "enum", values=SERVICE_CRITICALITIES, width=12),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("RTO hours", "rto_hours", "number", width=10), Col("RPO hours", "rpo_hours", "number", width=10),
        Col("Outage cost per hour", "outage_cost_per_hour", "number", width=14),
        Col("Suppliers", "supplier_ids", "refs", ref=Supplier, width=28),
        Col("Backed up by each other", "redundant_supplier_ids", "refs", ref=Supplier, width=28,
            note="of its suppliers, those that back each other up"),
        Col("Failover hours", "failover_hours", "number", width=10),
        Col("Failover fails %", "failover_failure", "percent", width=10,
            note="how often the switch to a backup does not work when it is needed"),
        Col("Impact tolerance hours", "tolerance_hours", "number", width=12,
            note="how long it may be down (the maximum tolerable disruption)"),
        Col("Accepted chance beyond tolerance", "tolerance_probability", "number", width=14,
            note="a year, e.g. 0.1"),
        Col("Assets", "asset_ids", "refs", ref=Asset, width=24),
        Col("ICT service type", "ict_service_type", width=24),
        Col("Data locations", "data_locations", "list", width=16),
        Col("Description", "description", width=40)]),
    ("Customers", Customer, [
        Col("Name", "name", required=True, width=26), Col("Sector", "sector", width=12),
        Col("Regulation", "regulations", "list", values=REGULATIONS, width=24,
            note="; ".join(REGULATIONS)),
        Col("Critical function", "critical_function", "bool", width=10),
        Col("Services", "service_ids", "refs", ref=Service, width=30),
        Col("Account owner", "account_owner_id", "ref", ref=Person, width=20),
        Col("Contract start", "contract_start", "date", width=13), Col("Contract end", "contract_end", "date", width=13),
        Col("Contract value", "contract_value", "number", width=14),
        Col("Notify within hours", "notification_hours", "number", width=10),
        Col("Audit rights", "audit_rights", "bool", width=10), Col("Exit support", "exit_support", "bool", width=10),
        Col("Penalty per hour", "penalty_per_hour", "number", width=12),
        Col("Penalty after hours", "penalty_grace_hours", "number", width=10),
        Col("Penalty cap", "penalty_cap", "number", width=12),
        Col("Penalty cap a year", "penalty_annual_cap", "number", width=12),
        Col("Their own loss per outage hour", "own_loss_per_outage_hour", "number", width=14),
        Col("Notes", "notes", width=40)]),
    ("Objectives", Objective, [
        Col("Name", "name", required=True, width=34),
        Col("Criticality", "criticality", "enum", values=OBJECTIVE_CRITICALITIES, width=16),
        Col("Organisation", "business_unit_id", "ref", ref=BusinessUnit, width=22),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Delivered through services", "service_ids", "refs", ref=Service, width=28),
        Col("KPI", "kpi", width=30), Col("Target date", "target_date", "date", width=12),
        Col("Tolerance: loss above", "tolerance_loss", "number", width=14),
        Col("Tolerance: max chance per year %", "tolerance_probability", "percent", width=12),
        Col("Description", "description", width=40)]),
    ("Threat actors", ThreatActor, [
        Col("Name", "name", required=True, width=28),
        Col("Type", "actor_type", "enum", values=THREAT_ACTOR_TYPES, width=13),
        Col("Motivation", "motivation", width=20), Col("Capability 1-5", "capability", "int", width=10),
        Col("ATT&CK group", "attack_group_id", width=12, note="e.g. G0034"),
        Col("Description", "description", width=40)]),
    ("Threats", Threat, [
        Col("Name", "name", required=True, width=30),
        Col("Threat actors", "actor_ids", "refs", ref=ThreatActor, width=28),
        Col("ATT&CK techniques", "technique_ids", "list", width=28, note="e.g. T1566.001; T1486"),
        Col("Description", "description", width=40),
        Col("Arrival (JSON)", "arrival", "json", width=30,
            note='multi-year horizon, e.g. {"p10": 2032, "p90": 2045, "source": "..."}')]),
    ("Weaknesses", Weakness, [
        Col("Name", "name", required=True, width=30),
        Col("Type", "weakness_type", "enum", values=WEAKNESS_TYPES, width=12),
        Col("Assets", "asset_ids", "refs", ref=Asset, width=24),
        Col("CVEs", "cves", "list", width=24, note="e.g. CVE-2024-3400"),
        Col("Organisation", "business_unit_id", "ref", ref=BusinessUnit, width=22),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Description", "description", width=40)]),
    ("Risks", Risk, [
        Col("Name", "name", required=True, width=28),
        Col("Organisation", "business_unit_id", "ref", required=True, ref=BusinessUnit, width=22),
        Col("Category", "category", width=12), Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Events per year", "frequency", "freq_rate", width=10),
        Col("Events per year, high (P90)", "frequency", "freq_high", width=10),
        Col("Chance per year %", "frequency", "freq_p", width=10),
        *_spec_cols("Loss", "impact"),
        Col("Residual events per year", "residual_frequency", "freq_rate", width=10),
        Col("Residual events per year, high (P90)", "residual_frequency", "freq_high", width=10),
        Col("Residual chance per year %", "residual_frequency", "freq_p", width=10),
        *_spec_cols("Residual loss", "residual_impact"),
        *_spec_cols("Outage hours", "outage_hours"),
        *_spec_cols("Residual outage hours", "residual_outage_hours"),
        Col("Share of events with an outage", "outage_share", "number", width=10,
            note="1 when every event takes the services down, e.g. 0.5 for half of them"),
        Col("Assets", "asset_ids", "refs", ref=Asset, width=22),
        Col("Services", "service_ids", "refs", ref=Service, width=26),
        Col("Suppliers", "supplier_ids", "refs", ref=Supplier, width=22),
        Col("Evidence categories", "evidence_categories", "list", width=24),
        Col("Source of the estimates", "estimate_source", "enum", values=("data", "elicitation", "judgement"),
            width=14),
        Col("Uncertainty (JSON)", "estimate_uncertainty", "json", width=24,
            note='factors, e.g. {"frequency": 2, "loss": 3}'),
        Col("Basis of the estimates", "estimate_basis", width=22,
            note="the expert, workshop or benchmark; risks with one basis are uncertain together"),
        Col("Scenarios", "scenario_ids", "list", width=18, note="ids in the reference data"),
        Col("Threatens objectives", "objective_ids", "refs", ref=Objective, width=28),
        Col("Threats", "threat_ids", "refs", ref=Threat, width=28),
        Col("Weaknesses", "weakness_ids", "refs", ref=Weakness, width=28),
        Col("Horizon (JSON)", "horizon", "json", width=30,
            note='multi-year horizon, e.g. {"growth": 0.1} or {"exposure": {...}} (docs/HORIZON.md)'),
        Col("Read from sheet (JSON)", "sheet_source", "json", width=24,
            note="the assessment sheet, row and file it was imported from"),
        Col("Place in the matrix", "dimension_node_ids", "refs", ref=OrgNode, width=28),
        Col("Owners in structures (dimension: person; ...)", "structure_owner_ids", "owners", ref=OrgDimension,
            width=34),
        Col("Not money (scale: level 2 @ 10%; ...)", "non_monetary", "nonmonetary", ref=ConsequenceScale,
            width=34, note="the level, and the chance of it per event"),
        Col("Method", "method", width=14),
        Col("Method inputs (JSON)", "method_inputs", "json", width=40),
        Col("Control adjustments (JSON)", "method_adjustments", "json", width=40),
        # the kinds of events under the risk; with events, the estimates above follow from them
        Col("Events (JSON)", "events", "json_list", width=40),
        Col("Estimates of today", "estimates_after_controls", "bool", width=10),
        Col("Treatment", "treatment", "enum", values=TREATMENTS, width=12),
        Col("Reason for the treatment", "treatment_reason", width=30),
        Col("Last reviewed", "last_reviewed", "date", width=12), Col("Next review", "next_review", "date", width=12),
        Col("Description", "description", width=40)]),
    ("Drivers", Driver, [
        Col("Name", "name", required=True, width=30), Col("Level", "level", "number", width=8),
        Col("Bad-year multiplier", "uncertainty", "number", width=10),
        Col("Owner", "owner_id", "ref", ref=Person, width=20), Col("Indicator", "indicator", width=34),
        Col("Description", "description", width=40)]),
    ("Driver effects", DriverEffect, [
        Col("Driver", "driver_id", "ref", required=True, ref=Driver, width=28),
        Col("Risk", "risk_id", "ref", required=True, ref=Risk, width=28),
        Col("Frequency sensitivity", "frequency_sensitivity", "number", width=11),
        Col("Loss sensitivity", "impact_sensitivity", "number", width=11),
        Col("Rationale", "rationale", width=40)]),
    ("Scenarios", Scenario, [
        Col("Name", "name", required=True, width=30), Col("Likelihood", "likelihood", width=20),
        Col("Driver levels (driver=level; ...)", "driver_levels", "levels", ref=Driver, width=40),
        Col("Risks hit (risk: frequency x, impact y; ...)", "risk_factors", "factors", ref=Risk, width=48),
        Col("Outage of supplier", "outage_supplier_id", "ref", ref=Supplier, width=22),
        Col("Outage of service", "outage_service_id", "ref", ref=Service, width=22),
        Col("Outage hours", "outage_hours", "number", width=9),
        Col("Description", "description", width=40)]),
    ("Correlations", Correlation, [
        Col("Risk A", "risk_a_id", "ref", required=True, ref=Risk, width=28),
        Col("Risk B", "risk_b_id", "ref", required=True, ref=Risk, width=28),
        Col("Coefficient -1 to 1", "coefficient", "number", required=True, width=12),
        Col("Rationale", "rationale", width=50)]),
    ("Appetite", Appetite, [
        Col("Name", "name", required=True, width=28),
        Col("Organisation", "business_unit_id", "ref", ref=BusinessUnit, width=22),
        Col("Tolerance (loss @ max chance per year)", "points", "points", required=True, width=40),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Statement", "statement", width=50)]),
    ("Controls", Control, [
        Col("Name", "name", required=True, width=28),
        Col("Organisation", "business_unit_id", "ref", required=True, ref=BusinessUnit, width=22),
        Col("Type", "control_type", "enum", values=CONTROL_TYPES, width=13),
        Col("Implementation", "implementation_status", "enum", values=IMPLEMENTATION_STATUSES, width=14),
        Col("Effectiveness 1-5", "effectiveness_rating", "int", width=10),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Risks", "risk_ids", "refs", ref=Risk, width=30),
        Col("Implementation cost", "implementation_cost", "number", width=14),
        Col("Annual cost", "annual_cost", "number", width=12),
        Col("Lifetime years", "lifetime_years", "number", width=9),
        Col("Fewer events %", "frequency_reduction", "percent", width=10),
        Col("Lower loss per event %", "impact_reduction", "percent", width=10),
        Col("Improves driver", "driver_id", "ref", ref=Driver, width=24),
        Col("Lowers the driver %", "driver_reduction", "percent", width=10),
        Col("ISO 27001", "iso_refs", "list", width=14),
        Col("Fails %", "failure_rate", "percent", width=9),
        Col("Detects within (hours)", "detection_hours", "number", width=10),
        Col("Responds within (hours)", "response_hours", "number", width=10),
        Col("In place %", "in_place", "percent", width=9),
        Col("Events (IDs)", "event_ids", "list", width=24),
        Col("ATT&CK mitigations", "attack_mitigation_ids", "list", width=18, note="e.g. M1032"),
        Col("ATT&CK techniques it stops", "technique_ids", "list", width=22, note="e.g. T1110"),
        Col("Works from year (horizon)", "horizon_from_year", "int", width=10),
        Col("Stops exposure", "stops_exposure", "bool", width=10),
        Col("Confidential years with it", "exposure_confidentiality_years", "number", width=10),
        Col("Description", "description", width=40)]),
    ("Shared weaknesses", SharedWeakness, [
        Col("Name", "name", required=True, width=30),
        Col("Controls", "control_ids", "refs", required=True, ref=Control, width=44, note="two or more, or one with a chance per year"),
        Col("Degree 0 to 1", "degree", "number", required=True, width=10, note="1: they always fail together"),
        Col("Reason", "reason", required=True, width=50),
        Col("Supplier", "supplier_id", "ref", ref=Supplier, width=24),
        Col("All fail in a year %", "chance", "percent", width=12,
            note="empty: not in the figures; 5: one year in 20 none of them helps on any risk")]),
    ("Insurance", InsurancePolicy, [
        Col("Name", "name", required=True, width=28),
        Col("Status", "status", "enum", values=POLICY_STATUSES, width=12),
        Col("Insurer", "insurer", width=20), Col("Policy number", "policy_number", width=14),
        Col("Risks covered", "risk_ids", "refs", required=True, ref=Risk, width=34),
        Col("Deductible per event", "deductible", "number", width=13),
        Col("Limit per event", "limit", "number", width=13, note="empty: no limit"),
        Col("Annual aggregate deductible", "aggregate_deductible", "number", width=13),
        Col("Annual aggregate limit", "aggregate_limit", "number", width=13, note="empty: no limit"),
        Col("Premium per year", "premium", "number", width=13),
        Col("Renewal date", "renewal_date", "date", width=12),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Description", "description", width=40)]),
    ("Acceptances", RiskAcceptance, [
        Col("Risk", "risk_id", "ref", required=True, ref=Risk, width=28),
        Col("Party", "party", "enum", values=ACCEPTANCE_PARTIES, width=12),
        Col("Accepted by", "accepted_by", required=True, width=22),
        Col("Person", "accepted_by_id", "ref", ref=Person, width=20, note="when it is one of ours"),
        Col("Customer", "customer_id", "ref", ref=Customer, width=22, note="only for a customer's acceptance"),
        Col("Accepted on", "accepted_on", "date", required=True, width=12),
        Col("Valid until", "valid_until", "date", width=12, note="required for a new one"),
        Col("Withdrawn on", "withdrawn_on", "date", width=12),
        Col("Expected loss when accepted", "accepted_loss", "number", width=14,
            note="kept by RiskMesh when it is recorded there; empty: later rises are not flagged"),
        Col("Worst 1% of years when accepted", "accepted_tail", "number", width=14, note="kept in the same way"),
        Col("Scope", "scope", width=30), Col("Justification", "justification", required=True, width=40),
        Col("Reference", "reference", width=26,
            note="where the decision is written down; required for a new one")]),
    ("Decision log", Decision, [
        Col("Name", "name", required=True, width=34, note="what is to be decided"),
        Col("Organisation", "business_unit_id", "ref", ref=BusinessUnit, width=22),
        Col("Owner", "owner_id", "ref", ref=Person, width=20, note="who follows it up"),
        Col("Decide by", "due_on", "date", width=12),
        Col("Options (JSON)", "options", "json_list", width=40, note='[{"name": "...", "cost": 100000, "note": "..."}]'),
        Col("Assumptions (one per line)", "assumptions", "lines", width=40),
        Col("What could make it go wrong", "premortem", width=40),
        Col("Risks", "risk_ids", "refs", ref=Risk, width=30), Col("Controls", "control_ids", "refs", ref=Control, width=30),
        Col("Suppliers", "supplier_ids", "refs", ref=Supplier, width=24),
        Col("Objectives", "objective_ids", "refs", ref=Objective, width=24),
        Col("Early signals (KRIs)", "kri_ids", "refs", ref=Kri, width=24),
        Col("Chosen", "chosen", width=24), Col("Reason", "reason", width=40),
        Col("Decided on", "decided_on", "date", width=12, note="empty: still open"),
        Col("Decided by", "decided_by", width=22),
        Col("Person", "decided_by_id", "ref", ref=Person, width=20, note="when it is one of ours"),
        Col("Reference", "reference", width=26), Col("Look again on", "review_on", "date", width=12),
        Col("Withdrawn on", "withdrawn_on", "date", width=12),
        Col("Replaces", "replaces_id", "ref", ref=Decision, width=30),
        Col("Figures then (JSON)", "figures", "json_list", width=24, note="kept by RiskMesh when it is decided there"),
        Col("Looked back at (JSON)", "reviews", "json_list", width=24, note="only added to"),
        Col("Description", "description", width=40)]),
    ("Risk events", RiskEvent, [
        Col("Name", "name", required=True, width=28),
        Col("Risk", "risk_id", "ref", required=True, ref=Risk, width=26),
        Col("Date", "date", "date", required=True, width=12),
        Col("Type", "event_type", "enum", values=RISK_EVENT_TYPES, width=14),
        Col("Status", "status", "enum", values=RISK_EVENT_STATUSES, width=14),
        Col("Financial impact", "financial_impact", "number", width=14),
        Col("Description", "description", width=40), Col("Impact description", "impact_description", width=30)]),
    ("Incidents", Incident, [
        Col("Title", "title", required=True, width=30),
        Col("Detected (YYYY-MM-DD HH:MM)", "detected_at", "time", required=True, width=17),
        Col("Status", "status", "enum", values=INCIDENT_STATUSES, width=12),
        Col("NIS2 significant", "nis2_significant", "maybe", width=11),
        Col("Services", "service_ids", "refs", ref=Service, width=26),
        Col("Started at supplier", "supplier_ids", "refs", ref=Supplier, width=22),
        Col("Risk", "risk_id", "ref", ref=Risk, width=22), Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Resolved", "resolved_at", "time", width=17),
        Col("Financial impact", "financial_impact", "number", width=14),
        Col("Root cause", "root_cause", width=30), Col("Description", "description", width=40),
        Col("Notifications sent (JSON)", "notifications", "json", width=30)]),
    ("Observations", Observation, [
        Col("Date", "date", "date", required=True, width=12),
        Col("Category", "category", required=True, width=20),
        Col("Count", "count", "int", width=8), Col("Loss", "loss", "number", width=14),
        Col("Organisation", "business_unit_id", "ref", ref=BusinessUnit, width=22),
        Col("Supplier", "supplier_id", "ref", ref=Supplier, width=22),
        Col("Risk", "risk_id", "ref", ref=Risk, width=24),
        Col("Source", "source", width=20), Col("Description", "description", width=40),
        Col("Outage hours", "outage_hours", "number", width=10),
        Col("Penalties paid", "penalties_paid", "number", width=14)]),
    ("Benchmarks", Benchmark, [
        Col("Name", "name", required=True, width=32), Col("Category", "category", required=True, width=20),
        Col("Events per year", "events_per_year", "number", width=12),
        Col("Loss low P10", "loss_p10", "number", width=14), Col("Loss high P90", "loss_p90", "number", width=14),
        Col("Weight", "weight", "number", width=9), Col("Year", "year", "int", width=8),
        Col("Source", "source", width=36), Col("Notes", "notes", width=40)]),
    ("Control tests", ControlEvent, [
        Col("Control", "control_id", "ref", required=True, ref=Control, width=28),
        Col("Date", "date", "date", required=True, width=12),
        Col("Type", "event_type", "enum", values=CONTROL_EVENT_TYPES, width=12),
        Col("Status", "status", "enum", values=CONTROL_EVENT_STATUSES, width=12),
        Col("Description", "description", width=40),
        Col("Tester", "tester", width=18), Col("Method", "method", width=16),
        Col("Sample size", "sample_size", "int", width=9), Col("Exceptions", "exceptions", "int", width=9),
        Col("Evidence", "evidence", width=30, note="where it is kept")]),
    ("Findings", Finding, [
        Col("Title", "title", required=True, width=36),
        Col("Found", "found_at", "date", required=True, width=12),
        Col("Source", "source_type", "enum", values=FINDING_SOURCES, width=11),
        Col("Severity", "severity", "enum", values=SEVERITIES, width=10),
        Col("Status", "status", "enum", values=FINDING_STATUSES, width=12),
        Col("Due", "due_at", "date", width=12), Col("Closed", "closed_at", "date", width=12),
        Col("Reference", "reference", width=14), Col("ISO 27001", "iso_control", width=10),
        Col("Control", "control_id", "ref", ref=Control, width=26),
        Col("Organisation", "business_unit_id", "ref", ref=BusinessUnit, width=20),
        Col("Supplier", "supplier_id", "ref", ref=Supplier, width=20),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Description", "description", width=40),
        Col("Accepted on", "accepted_on", "date", width=12, note="when the status is ACCEPTED"),
        Col("Accepted by", "accepted_by", width=20), Col("Accepted until", "accepted_until", "date", width=12),
        Col("Why accepted", "acceptance_reason", width=30)]),
    ("KRIs", Kri, [
        Col("Name", "name", required=True, width=32),
        Col("Measures", "metric", "enum", values=KRI_METRICS, width=22),
        Col("Settings (JSON)", "params", "json", width=24),
        Col("Unit", "unit", width=8), Col("Green at", "green", "number", width=9),
        Col("Red at", "red", "number", width=9),
        Col("Driver", "driver_id", "ref", ref=Driver, width=24),
        Col("Driver level at green", "driver_at_green", "number", width=10),
        Col("Driver level at red", "driver_at_red", "number", width=10),
        Col("Organisation", "business_unit_id", "ref", ref=BusinessUnit, width=20),
        Col("Owner", "owner_id", "ref", ref=Person, width=20),
        Col("Description", "description", width=40)]),
    ("KRI readings", KriReading, [
        Col("KRI", "kri_id", "ref", required=True, ref=Kri, width=32),
        Col("Date", "date", "date", required=True, width=12),
        Col("Value", "value", "number", required=True, width=10), Col("Note", "note", width=30)]),
]
SHEET_OF = {cls: name for name, cls, _ in SHEETS}

# Everything a customer gets in its workbook. Only these columns are written, so a new field or sheet is
# never sent by accident. Decided on 2026-11-30: the customer's own agreement, and names and basic data of
# its services, suppliers, risks and controls. Never people, costs, loss figures, assessment inputs, causes of
# incidents, internal ids or free text (descriptions, notes). Adding a column here is a decision to send it.
CUSTOMER_SHEETS: List[Tuple[str, Type[Entity], Tuple[str, ...]]] = [
    ("Agreement", Customer, (
        "Name", "Sector", "Regulation", "Critical function", "Services", "Contract start", "Contract end",
        "Contract value", "Notify within hours", "Audit rights", "Exit support", "Penalty per hour",
        "Penalty after hours", "Penalty cap")),
    ("Services", Service, (
        "Name", "Criticality", "RTO hours", "RPO hours", "Suppliers", "ICT service type", "Data locations")),
    ("Suppliers", Supplier, (
        "Name", "Tier", "Country", "Personal data", "Data locations", "Certifications", "Subcontractors", "LEI",
        "Company number", "Ultimate parent")),
    ("Risks", Risk, ("Name", "Category", "Services", "Suppliers")),
    ("Controls", Control, ("Name", "Type", "Implementation", "Risks", "ISO 27001")),
]

README = [
    "RiskMesh workbook",
    "",
    "One sheet per kind of data. Edit, add or delete rows, then upload the workbook in RiskMesh",
    "(web: Import / Export, desktop: File > Import from Excel, command line: riskmesh excel import).",
    "",
    "- ID: leave empty for new rows; keep it for existing ones (it is what links a row to stored data).",
    "- References (Organisation, Owner, Risk, ...) are names; use the ID instead if a name is not unique.",
    "- Lists (Delegates, Suppliers, Services, ...) are separated by ';'.",
    "- Yes/no columns: yes or no.  Dates: YYYY-MM-DD.",
    "- Frequency: fill either 'Events per year' (can repeat) or 'Chance per year %' (at most once).",
    "    'Events per year, high (P90)' makes the rate itself uncertain (e.g. typically 2, up to 4).",
    "- A distribution is a model (lognormal, pert, triangular, uniform, fixed) and its numbers:",
    "    lognormal: low P10 and high P90 (80% of events between them); pert/triangular: min, most likely, max;",
    "    uniform: min and max; fixed: fixed. Leave the model empty for 'none' (e.g. no residual estimate).",
    "- Outage hours: how long one event takes the linked services down (costs and customer penalties per hour).",
    "- Incidents: times as YYYY-MM-DD HH:MM; NIS2 significant yes, no or empty (not yet assessed).",
    "- Risks: Method 'quantitative' uses the columns above; 'iso27005' or 'fair' take their inputs from the",
    "    Method inputs column (JSON, e.g. {\"likelihood\": 4, \"consequence\": 3}) and fill in the distributions.",
    "- Scenarios: drivers at other levels ('Economic climate=1.5'), risks hit harder ('Ransomware attack:",
    "    frequency 3, impact 1.5'; separate several with ';') and/or an outage of a supplier or service.",
    "- Drivers: common causes. Level 1 = as estimated; Bad-year multiplier e.g. 1.5. Driver effects: how",
    "    strongly each risk follows its driver (sensitivity 1 = proportionally, 0.5 weaker, 2 stronger).",
    "- Controls: costs and effect (Fewer events %, Lower loss per event %) value the control (Decisions).",
    "- Objectives: what we must achieve. Risks threaten one when they name it (Threatens objectives) or can",
    "    disrupt a service it is delivered through. Tolerance: at most this chance per year of losing more.",
    "- Threat actors, Threats and Weaknesses: who could attack, what could happen (with its MITRE ATT&CK",
    "    techniques, e.g. 'T1566.001; T1486') and why it could succeed here. Risks name them (Threats,",
    "    Weaknesses); Controls name the ATT&CK mitigations they implement. They change no figure.",
    "- Observations: events that happened, one row per event or a count (Count) with their total Loss.",
    "    Fill Organisation or Supplier for that level; leave both empty for the whole group.",
    "    They count for risks whose Evidence categories (or category) include the observation's Category.",
    "- Benchmarks: public figures for organisations like ours (events per year, loss range per event).",
    "    Weight: how much it counts - in years of our own data (frequency) and in events (loss).",
    "- Insurance: policies on the risks. Of an event the insurer pays the loss above the deductible, up to the",
    "    limit; of a year at most the aggregate limit, above the aggregate deductible. Empty limit: no limit.",
    "    IN_FORCE counts in the net figures (a risk in one policy in force at most); PROPOSED is an alternative.",
    "- Acceptances: who has accepted a risk, when, why and until when. Ours (INTERNAL), a customer's and a",
    "    regulator's are apart. They change no figure.",
    "- Decision log: what was decided, between which options, by whom and why. Without a date it is open. What was",
    "    decided cannot be changed. It changes no figure.",
    "- Correlations: how strongly two risks tend to have bad years together, -1 to 1 (0.3 weak, 0.6 strong).",
    "- Shared weaknesses: controls that tend to fail together, e.g. run by the same supplier. Degree 0-1 is a judgement.",
    "- Appetite tolerance: points 'loss @ chance', e.g. '1000000 @ 10%; 10000000 @ 1%' = at most 10% chance",
    "    per year of losing more than 1,000,000 and at most 1% of more than 10,000,000. No organisation = all.",
    "",
    "Upload shows a preview first. Sheets you remove from the workbook are left untouched.",
    "Merge (default) keeps stored rows that are not in a sheet; replace deletes them (administrators only).",
]


# -- cell conversion -------------------------------------------------------------------------------

def _text(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s or None


def _number(v: Any) -> Optional[float]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise ValueError("expected a number")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "").replace(" ", "")
    if "," in s and "." in s:          # 1.234,5 or 1,234.5
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}([.,]\d{3})+", s) and len(set(re.findall(r"[.,]", s))) == 1:
        s = re.sub(r"[.,]", "", s)     # 10.000 / 1,000,000: thousands separators
    else:
        s = s.replace(",", ".")        # 2,5 -> 2.5
    return float(s)


def _bool(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("yes", "y", "ja", "j", "true", "x", "1", "1.0"):
        return True
    if s in ("no", "n", "nej", "false", "0", "0.0", ""):
        return False
    raise ValueError("expected yes or no")


def _date(v: Any) -> Optional[str]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()[:10]
    try:
        date.fromisoformat(s)
    except ValueError:
        raise ValueError(f"'{v}' is not a date (YYYY-MM-DD)") from None
    return s


def _points(v: Any) -> List[Dict[str, float]]:
    """'1000000 @ 10%; 10000000 @ 1%' -> [{"loss": 1e6, "probability": 0.1}, ...]."""
    out = []
    for part in _split(v):
        if "@" not in part:
            raise ValueError(f"'{part}' should be 'loss @ chance', e.g. '1000000 @ 10%'")
        loss_text, prob_text = part.split("@", 1)
        prob_text = prob_text.strip()
        percent = prob_text.endswith("%")
        loss, prob = _number(loss_text), _number(prob_text.rstrip("%"))
        if loss is None or prob is None:
            raise ValueError(f"'{part}' should be 'loss @ chance', e.g. '1000000 @ 10%'")
        out.append({"loss": loss, "probability": prob / 100 if percent or prob >= 1 else prob})
    return out


def _split(v: Any, comma: bool = False) -> List[str]:
    s = _text(v)
    if not s:
        return []
    for sep in ("\n", ",") if comma else ("\n",):
        s = s.replace(sep, ";")
    return [x.strip() for x in s.split(";") if x.strip()]


class ExcelExchange(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def demo_notice(self) -> Optional[str]: ...
        def logo(self) -> Optional[Logo]: ...
        def sandbox_notice(self) -> Optional[str]: ...
        @property
        def currency_code(self) -> str: ...
        def _affected(self, incident: Incident, g: Dict[str, Any]) -> Dict[str, Any]: ...
        def _graph(self) -> Dict[str, Any]: ...
        def customer_profile(self, customer_id: str) -> Dict[str, Any]: ...
        def export_data(self) -> Dict[str, Any]: ...
        def import_data(self, data: Dict[str, Any], replace: bool = True) -> Dict[str, int]: ...


    # -- export ------------------------------------------------------------------------------------

    def _customer_part(self, customer_id: str) -> Dict[type, set]:
        """
        The ids of everything that belongs to one customer's part of the graph. Types that are not
        listed here are left out (internal findings and KRIs, for example, are not the customer's).
        What the customer itself may see of it is decided by CUSTOMER_SHEETS.
        """
        p = self.customer_profile(customer_id)
        services = {s["id"] for s in p["services"]}
        suppliers = {s["id"] for s in p["suppliers"]}
        risks = {r["id"] for r in p["risks"]}
        controls = {c["id"] for c in p["controls"]}
        g = self._graph()
        incidents = {i.id for i in self.repo.list(Incident)
                     if customer_id in {c.id for c in self._affected(i, g)["customers"].values()}}
        return {
            Customer: {customer_id}, Service: services, Supplier: suppliers, Risk: risks, Control: controls,
            Incident: incidents,
            RiskEvent: {e.id for e in self.repo.list(RiskEvent) if e.risk_id in risks},
            ControlEvent: {e.id for e in self.repo.list(ControlEvent) if e.control_id in controls},
            Objective: {o.id for o in self.repo.list(Objective) if set(o.service_ids) & services},
            DriverEffect: {e.id for e in self.repo.list(DriverEffect) if e.risk_id in risks},
            Driver: {e.driver_id for e in self.repo.list(DriverEffect) if e.risk_id in risks},
            Correlation: {c.id for c in self.repo.list(Correlation) if c.risk_a_id in risks and c.risk_b_id in risks},
            Observation: {o.id for o in self.repo.list(Observation)
                          if o.risk_id in risks or (o.supplier_id in suppliers)},
            Asset: {a for s in self.repo.list(Service) if s.id in services for a in s.asset_ids}
            | {a for r in self.repo.list(Risk) if r.id in risks for a in r.asset_ids},
            Benchmark: {b.id for b in self.repo.list(Benchmark)},  # public figures
        }

    def _customer_data(self, customer_id: str, data: Dict[type, List[Entity]]) -> Dict[type, List[Entity]]:
        """Only the customer's part of the data, and the units and people its rows refer to."""
        keep = self._customer_part(customer_id)
        out: Dict[type, List[Entity]] = {cls: [e for e in items if e.id in keep.get(cls, ())]
                                         for cls, items in data.items()}

        def referred(target: type) -> set:
            ids: set = set()
            for src, field_name, dst, is_list, _ in REFERENCES:
                if dst is target:
                    for e in out.get(src, []):
                        value = getattr(e, field_name)
                        ids.update(value or [] if is_list else [value] if value else [])
            return ids

        units = {u.id: u for u in data[BusinessUnit]}
        wanted: set = set()
        for uid in referred(BusinessUnit):
            current: Optional[str] = uid
            while current in units and current not in wanted:  # with the units above it
                wanted.add(current)
                current = getattr(units[current], "parent_id", None)
        out[BusinessUnit] = [u for u in data[BusinessUnit] if u.id in wanted]
        # an adjustment keeps the name its control had then, also when the control was renamed, unlinked
        # or deleted since. Only the customer's own controls are named; the effects are kept
        names = {c.id: getattr(c, "name", "") for c in out[Control]}
        out[Risk] = [self._without_internal_names(cast(Risk, r), names) for r in out[Risk]]
        people = referred(Person)  # after the units: their risk owners and delegates are included
        out[Person] = [p for p in data[Person] if p.id in people]
        return out

    @staticmethod
    def _without_internal_names(risk: Risk, names: Dict[str, str]) -> Risk:
        """A copy whose control adjustments only name (and identify) the controls in `names`."""
        shown: Dict[str, Any] = {}
        for cid, a in risk.method_adjustments.items():
            key = cid if cid in names else f"control-{len(shown) + 1}"
            shown[key] = {**a, "name": names.get(cid, "Other control")}
        return Risk.from_dict({**risk.to_dict(), "method_adjustments": shown})

    def export_customer_workbook(self, customer_id: str) -> bytes:
        """The workbook for a customer: only the columns in CUSTOMER_SHEETS. It cannot be imported."""
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        keep = self._customer_part(customer_id)
        classes = {cls for _, cls, _ in CUSTOMER_SHEETS}
        data = {cls: sorted((e for e in self.repo.list(cls) if e.id in keep[cls]), key=lambda e: getattr(e, "name", ""))
                for cls in classes}
        # only what is in the workbook can be referred to, and always by its name (never by its id)
        names = {cls: {e.id: getattr(e, "name", "") for e in items} for cls, items in data.items()}
        columns = {cls: {c.header: c for c in cols} for _, cls, cols in SHEETS}

        wb = Workbook()
        ws = wb.active
        ws.title = "Read me"
        notices = [n for n in (self.demo_notice(), self.sandbox_notice()) if n]
        for n, notice in enumerate(notices, 1):
            append_row(ws, [notice])
            ws[f"A{n}"].font = Font(bold=True, size=14, color="B45309")
        for line in (f"Information for {names[Customer][customer_id]}", f"Prepared {date.today().isoformat()}.",
                     f"Amounts are in {self.currency_code}.", "",
                     "Your agreement, and basic information about the services you receive, the suppliers",
                     "behind them, the risks to them and the controls on those risks.",
                     "Lists are separated by ';'."):
            append_row(ws, [line])
        ws.cell(row=len(notices) + 1, column=1).font = Font(bold=True, size=14)
        ws.column_dimensions["A"].width = 100
        excel_logo(ws, self.logo(), "B1")
        for title, cls, headers in CUSTOMER_SHEETS:
            ws = wb.create_sheet(title)
            cols = [columns[cls][h] for h in headers]
            assert all(c.ref is None or c.ref in classes for c in cols)
            append_row(ws, headers)
            for e in data[cls]:
                append_row(ws, [self._cell(e, c, names) for c in cols])
            for i, c in enumerate(cols, start=1):
                cell = ws.cell(row=1, column=i)
                cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1E3A5F")
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                ws.column_dimensions[get_column_letter(i)].width = c.width
            ws.freeze_panes = "B2"
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def export_excel(self, *, internal_analysis_for: Optional[str] = None) -> bytes:
        """
        All data as a workbook. With internal_analysis_for (a customer's id) only what is needed to
        analyse that customer separately: its services, the suppliers behind them, the risks to them
        and what belongs to those, plus the people and units the rows refer to, and the benchmarks.
        That part is INTERNAL (estimates, costs, people); export_customer_workbook is for the customer.
        """
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
        from openpyxl.worksheet.datavalidation import DataValidation

        data: Dict[type, List[Entity]] = {cls: sorted(self.repo.list(cls), key=lambda e: (getattr(e, "name", "") or "", e.id))
                for cls in DATA_TYPES}
        if internal_analysis_for:
            data = self._customer_data(internal_analysis_for, data)
        names = self._names(data)

        wb = Workbook()
        ws = wb.active
        ws.title = "Read me"
        notices = [n for n in (self.demo_notice(), self.sandbox_notice()) if n]
        for notice in notices:
            append_row(ws, [notice])
        if internal_analysis_for:
            append_row(ws, ["INTERNAL - do not send this workbook to the customer"])
        for line in README:
            append_row(ws, [line])
        append_row(ws, [f"Every amount in this workbook is in {self.currency_code}."])
        ws["A1"].font = Font(bold=True, size=14, color="B45309" if notices else None)
        for n in range(2, len(notices) + 1):
            ws[f"A{n}"].font = Font(bold=True, size=14, color="B45309")
        ws.column_dimensions["A"].width = 110
        excel_logo(ws, self.logo(), "B1")

        lists = wb.create_sheet("Lists")  # names for the drop-downs of single references
        lists.sheet_state = "hidden"
        list_ranges: Dict[type, str] = {}
        for i, cls in enumerate((BusinessUnit, Person, Risk, Control, Supplier, Service, Asset), start=1):
            values = sorted({names[cls][e.id] for e in data[cls]})
            letter = get_column_letter(i)
            lists.cell(row=1, column=i, value=cls.__name__)
            for r, v in enumerate(values, start=2):
                set_value(lists.cell(row=r, column=i), v)
            if values:
                list_ranges[cls] = f"Lists!${letter}$2:${letter}${len(values) + 1}"

        head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1E3A5F")
        for title, cls, cols in SHEETS:
            ws = wb.create_sheet(title)
            append_row(ws, ["ID"] + [c.header + (" *" if c.required else "") for c in cols])
            for e in data[cls]:
                append_row(ws, [e.id] + [self._cell(e, c, names) for c in cols])
            for i, width in enumerate([10] + [c.width for c in cols], start=1):
                cell = ws.cell(row=1, column=i)
                cell.font, cell.fill = head_font, head_fill
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                ws.column_dimensions[get_column_letter(i)].width = width
            ws.row_dimensions[1].height = 32
            ws.column_dimensions["A"].hidden = True   # the GUID: what the rows are matched on, never changed
            ws.freeze_panes = "C2"
            ws.auto_filter.ref = ws.dimensions
            last = max(ws.max_row, 2) + 500
            for i, c in enumerate(cols, start=2):
                letter = get_column_letter(i)
                formula = None
                if c.kind in ("enum", "spec_model"):
                    formula = '"' + ",".join(c.values) + '"'
                elif c.kind == "bool":
                    formula = '"yes,no"'
                elif c.kind == "ref" and c.ref in list_ranges:
                    formula = list_ranges[c.ref]
                if formula:
                    dv = DataValidation(type="list", formula1=formula, allow_blank=True,
                                        showErrorMessage=c.kind != "ref")
                    if c.kind == "ref":
                        dv.errorStyle = "information"  # an ID is fine too
                    ws.add_data_validation(dv)
                    dv.add(f"{letter}2:{letter}{last}")
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    @staticmethod
    def _names(data: Dict[type, List[Entity]]) -> Dict[type, Dict[str, str]]:
        """id -> the text written for a reference: the name, or the id where the name is not unique."""
        out: Dict[type, Dict[str, str]] = {}
        for cls, items in data.items():
            label = ((lambda e: f"{e.date} {e.id[:8]}") if cls is ControlEvent
                     else (lambda e: getattr(e, "name", None) or getattr(e, "title", None) or e.id))
            counts: Dict[str, int] = {}
            for e in items:
                counts[label(e)] = counts.get(label(e), 0) + 1
            out[cls] = {e.id: (label(e) if counts[label(e)] == 1 else e.id) for e in items}
        return out

    @staticmethod
    def _cell(e: Entity, c: Col, names: Dict[type, Dict[str, str]]) -> Any:
        v = getattr(e, c.field)
        if c.kind == "ref":
            return names[c.target].get(v, v) if v else None
        if c.kind == "refs":
            # only rows that are in the workbook (a customer's part leaves the rest out)
            return SEP.join(names[c.target][x] for x in v if x in names[c.target]) or None
        if c.kind == "list":
            return SEP.join(v) or None
        if c.kind == "bool":
            return "yes" if v else "no"
        if c.kind == "freq_rate":
            return v["rate"] if v and v.get("type") in ("poisson", "negbin") else None
        if c.kind == "freq_high":
            return round(rate_p90_of(v), 4) if v and v.get("type") == "negbin" else None
        if c.kind == "freq_p":
            return round(float(v["p"]) * 100, 6) if v and v.get("type") == "bernoulli" else None
        if c.kind == "spec_model":
            if not v:
                return None
            return MODEL_NAMES.get(v.get("dist")) or json.dumps(v)  # custom distributions keep their JSON
        if c.kind == "spec_value":
            return v.get(c.note) if v and v.get("dist") in SPEC_FIELDS else None
        if c.kind == "maybe":
            return None if v is None else ("yes" if v else "no")
        if c.kind == "percent":
            return None if v is None else round(v * 100, 6)
        if c.kind in ("json", "json_list"):
            return json.dumps(v, ensure_ascii=False) if v else None
        if c.kind == "time":
            return v.replace("T", " ") if v else None
        if c.kind == "levels":
            return SEP.join(f"{names[c.target].get(k, k)}={x:g}" for k, x in (v or {}).items()) or None
        if c.kind == "factors":
            return SEP.join(f"{names[c.target].get(k, k)}: " + ", ".join(f"{key} {x:g}" for key, x in f.items())
                            for k, f in (v or {}).items()) or None
        if c.kind == "points":
            return SEP.join(f"{p['loss']:g} @ {p['probability'] * 100:g}%" for p in v or []) or None
        if c.kind == "lines":
            return "\n".join(v or []) or None
        if c.kind == "owners":  # only what is in the workbook (a customer's part leaves the rest out)
            return SEP.join(f"{names[c.target][k]}: {names[Person][x]}" for k, x in (v or {}).items()
                            if k in names[c.target] and x in names[Person]) or None
        if c.kind == "nonmonetary":
            return SEP.join(f"{names[c.target][x['scale_id']]}: level {x['level']} @ {x['probability'] * 100:g}%"
                            for x in v or [] if x.get("scale_id") in names[c.target]) or None
        return v

    # -- import ------------------------------------------------------------------------------------

    def import_excel(self, content: bytes, replace: bool = False, dry_run: bool = False) -> Dict[str, Any]:
        """
        Reads a workbook made by export_excel (or written by hand in the same layout).
        Returns {"changes": {kind: {created, updated, unchanged, removed}}, "sheets": [...], "applied": bool}.
        Raises ValidationError listing the problems (sheet, row, column) if anything is wrong.
        """
        data, sheets = self._read_workbook(content, replace)
        changes = self._changes(data, replace)
        if dry_run:
            # the whole import, validation included, on a copy: nothing is stored
            from ..storage import MemoryRepository
            scratch = type(self)(MemoryRepository())
            scratch.import_data(self.export_data(), replace=True)
            # who may change what: as here, except that the copy has no history to see who recorded it
            scratch.owned = self.owned
            with scratch.context(actor=self.actor, reason=self.reason):
                scratch.import_data(data, replace=replace)
        else:
            self.import_data(data, replace=replace)
        return {"changes": changes, "sheets": sheets, "replace": replace, "applied": not dry_run}

    def _read_workbook(self, content: bytes, replace: bool) -> Tuple[Dict[str, Any], List[str]]:
        try:
            return self._read_sheets(xlsx.open_workbook(content), replace)
        except ValidationError:
            raise
        except ValueError as e:  # not a workbook, damaged, or too large
            raise ValidationError(f"The workbook could not be used: {e}") from e

    def _read_sheets(self, wb: Any, replace: bool) -> Tuple[Dict[str, Any], List[str]]:
        errors: List[str] = []
        rows_by_cls: Dict[type, List[Tuple[int, Dict[str, Any]]]] = {}
        present: List[str] = []
        for title, cls, cols in SHEETS:
            if title not in wb.sheetnames:
                continue
            present.append(title)
            ws = wb[title]
            it = xlsx.rows(ws)
            header = next(it, None) or ()
            index = {}
            for i, h in enumerate(header):
                key = (_text(h) or "").rstrip("*").strip().lower()
                index[key] = i
            for c in cols:
                if c.header.lower() not in index:
                    alias = next((a for a in c.aliases if a in index), None)
                    if alias is not None:
                        index[c.header.lower()] = index.pop(alias)
            if "id" not in index:
                errors.append(f"{title}: the first row must contain the column headers (ID, ...).")
                continue
            missing = [c.header for c in cols if c.required and c.header.lower() not in index]
            if missing:
                errors.append(f"{title}: missing column(s) {', '.join(missing)}.")
                continue
            rows = []
            for r, values in enumerate(it, start=2):
                if not values or all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
                    continue
                cells = {h: (values[i] if i < len(values) else None) for h, i in index.items()}
                rows.append((r, cells))
            rows_by_cls[cls] = rows
        if errors:
            raise ValidationError("The workbook could not be read:\n" + "\n".join(errors))

        stored: Dict[type, Dict[str, Entity]] = {cls: {e.id: e for e in self.repo.list(cls)} for cls in DATA_TYPES}
        ids: Dict[type, Dict[int, str]] = {}
        for cls, rows in rows_by_cls.items():
            ids[cls] = {r: (_text(cells.get("id")) or new_id()) for r, cells in rows}
            dupes = [i for i, n in Counter(ids[cls].values()).items() if n > 1]
            if dupes:
                errors.append(f"{SHEET_OF[cls]}: the same ID appears twice ({dupes[0]}).")

        # names that references can use: the workbook's rows, and stored entities the workbook keeps
        lookup: Dict[type, Dict[str, List[str]]] = {cls: {} for cls in DATA_TYPES}
        for cls in DATA_TYPES:
            known: Dict[str, Optional[str]] = {}
            if cls in rows_by_cls:
                name_col = "name" if cls is not ControlEvent else None
                for r, cells in rows_by_cls[cls]:
                    known[ids[cls][r]] = _text(cells.get(name_col)) if name_col else None
                if not replace:
                    for kept in stored[cls].values():
                        known.setdefault(kept.id, getattr(kept, "name", None))
            else:
                known = {kept.id: getattr(kept, "name", None) for kept in stored[cls].values()}
            for kid, name in known.items():
                lookup[cls].setdefault(kid, [kid])
                if name:
                    lookup[cls].setdefault(name.lower(), []).append(kid)

        def resolve(cls: type, text: str) -> str:
            hits = lookup[cls].get(text) or lookup[cls].get(text.lower()) or []
            hits = list(dict.fromkeys(hits))
            if not hits:
                raise ValueError(f"no {SHEET_OF[cls].lower().rstrip('s')} called '{text}'")
            if len(hits) > 1:
                raise ValueError(f"'{text}' is not unique; use the ID")
            return hits[0]

        out: Dict[str, Any] = {}
        for title, cls, cols in SHEETS:
            if cls not in rows_by_cls:
                continue
            items = []
            for r, cells in rows_by_cls[cls]:
                eid = ids[cls][r]
                base = stored[cls][eid].to_dict() if eid in stored[cls] else {}
                d = dict(base, id=eid)
                specs: Dict[str, Dict[str, Any]] = {}
                failed = set()
                for c in cols:
                    raw = cells.get(c.header.lower())
                    if c.header.lower() not in cells:
                        continue  # column not in this workbook: keep the stored value
                    try:
                        self._read_cell(d, specs, c, raw, resolve)
                    except (ValueError, TypeError) as e:
                        errors.append(f"{title} row {r}, {c.header}: {e}")
                        failed.add(c.field)
                for field, spec in specs.items():
                    try:
                        d[field] = self._finish_spec(spec)
                    except ValueError as e:
                        errors.append(f"{title} row {r}, {field.replace('_', ' ')}: {e}")
                for c in cols:
                    if c.required and c.field not in failed and d.get(c.field) in (None, "", []):
                        errors.append(f"{title} row {r}: {c.header} is required.")
                items.append(d)
            out[cls.collection] = items
            if len(errors) > MAX_ERRORS:
                break
        if errors:
            more = f"\n... and {len(errors) - MAX_ERRORS} more" if len(errors) > MAX_ERRORS else ""
            raise ValidationError("The workbook has errors:\n" + "\n".join(errors[:MAX_ERRORS]) + more)
        if replace:  # sheets that are not in the workbook are left as they are
            for cls in DATA_TYPES:
                if cls not in rows_by_cls:
                    out[cls.collection] = [e.to_dict() for e in stored[cls].values()]
        return out, present

    @staticmethod
    def _read_cell(d: Dict[str, Any], specs: Dict[str, Dict[str, Any]], c: Col, raw: Any,
                   resolve: Callable[[type, str], str]) -> None:
        if c.kind == "freq_high":
            v = _number(raw)
            if v is not None:
                specs.setdefault(c.field, {})["_high"] = v
            return
        if c.kind in ("freq_rate", "freq_p"):
            v = _number(raw)
            spec = specs.setdefault(c.field, {})
            spec["_freq"] = True
            if v is not None:
                if "type" in spec:
                    raise ValueError("fill either events per year or chance per year, not both")
                spec.update({"type": "poisson", "rate": v} if c.kind == "freq_rate"
                            else {"type": "bernoulli", "p": v / 100})
            return
        if c.kind == "spec_model":
            specs.setdefault(c.field, {})["_model"] = _text(raw)
            return
        if c.kind == "spec_value":
            v = _number(raw)
            if v is not None:
                specs.setdefault(c.field, {})[c.note] = v
            return
        if c.kind == "ref":
            t = _text(raw)
            d[c.field] = resolve(c.target, t) if t else None
        elif c.kind == "refs":
            d[c.field] = [resolve(c.target, t) for t in _split(raw)]
        elif c.kind == "list":
            values = _split(raw, comma=True)
            if c.values:
                values = [v.upper().replace(" ", "_") for v in values]
                bad = [v for v in values if v not in c.values]
                if bad:
                    raise ValueError(f"unknown value(s) {', '.join(bad)}; use {', '.join(c.values)}")
            d[c.field] = values
        elif c.kind == "enum":
            t = _text(raw)
            if t is None:
                return  # empty: the stored value (or for a new row the default) applies
            t = t.replace(" ", "_")
            t = next((v for v in c.values if v.lower() == t.lower()), t)  # the allowed spelling, any case
            if t not in c.values:
                raise ValueError(f"'{raw}' is not one of {', '.join(c.values)}")
            d[c.field] = t
        elif c.kind == "bool":
            d[c.field] = _bool(raw)
        elif c.kind == "number":
            v = _number(raw)
            if v is None and c.field in ("weight", "lifetime_years", "level", "uncertainty", "frequency_sensitivity",
                                         "impact_sensitivity"):
                return  # empty: the stored value or the default (1)
            d[c.field] = v
        elif c.kind == "int":
            v = _number(raw)
            if v is not None and not float(v).is_integer():
                raise ValueError("expected a whole number")
            if v is None and c.field in ("count",):
                return  # empty: the stored value or the default (1)
            d[c.field] = int(v) if v is not None else None
        elif c.kind == "date":
            d[c.field] = _date(raw)
        elif c.kind == "points":
            d[c.field] = _points(raw)
        elif c.kind == "levels":
            out: Dict[str, Any] = {}
            for part in _split(raw):
                name, _, value = part.rpartition("=")
                if not name or _number(value) is None:
                    raise ValueError(f"'{part}' should be 'driver=level', e.g. 'Economic climate=1.5'")
                out[resolve(c.target, name.strip())] = _number(value)
            d[c.field] = out
        elif c.kind == "lines":
            t = _text(raw)
            d[c.field] = [x.strip() for x in t.splitlines() if x.strip()] if t else []
        elif c.kind == "owners":
            owners: Dict[str, str] = {}
            for part in _split(raw):
                name, _, person = part.rpartition(":")
                if not name.strip() or not person.strip():
                    raise ValueError(f"'{part}' should be 'dimension: person', e.g. 'Function: Head of security'")
                owners[resolve(c.target, name.strip())] = resolve(Person, person.strip())
            d[c.field] = owners
        elif c.kind == "nonmonetary":
            entries = []
            for part in _split(raw):
                m = re.fullmatch(r"(.+?):\s*level\s*([0-9]+)\s*@\s*([0-9.,]+)\s*%", part.strip(), re.IGNORECASE)
                if not m:
                    raise ValueError(f"'{part}' should be 'scale: level 2 @ 10%' (the chance of it per event)")
                p = _number(m[3])
                entries.append({"scale_id": resolve(c.target, m[1].strip()), "level": int(m[2]),
                                "probability": None if p is None else p / 100})
            d[c.field] = entries
        elif c.kind == "factors":
            out = {}
            for part in _split(raw):
                name, _, rest = part.partition(":")
                f = {}
                for item in rest.split(","):
                    key, _, value = item.strip().partition(" ")
                    if key.lower() not in ("frequency", "impact") or _number(value) is None:
                        raise ValueError(f"'{part}' should be 'risk: frequency 2, impact 1.5'")
                    f[key.lower()] = _number(value)
                out[resolve(c.target, name.strip())] = f
            d[c.field] = out
        elif c.kind == "percent":
            v = _number(str(raw).replace("%", "") if isinstance(raw, str) else raw)
            d[c.field] = None if v is None else v / 100
        elif c.kind == "maybe":
            t = _text(raw)
            d[c.field] = None if t is None else _bool(t)
        elif c.kind == "json":
            t = _text(raw)
            try:  # an empty cell: nothing (None) for fields that are None by default, else {}
                d[c.field] = json.loads(t) if t else (None if c.field in NONE_WHEN_EMPTY else {})
            except json.JSONDecodeError:
                raise ValueError("not valid JSON; leave it empty or as downloaded") from None
        elif c.kind == "json_list":
            t = _text(raw)
            try:
                d[c.field] = json.loads(t) if t else []
            except json.JSONDecodeError:
                raise ValueError("not valid JSON; leave it empty or as downloaded") from None
            if not isinstance(d[c.field], list):
                raise ValueError("must be a JSON list")
        elif c.kind == "time":
            if isinstance(raw, datetime):
                d[c.field] = raw.strftime("%Y-%m-%dT%H:%M")
            else:
                t = _text(raw)
                d[c.field] = t.replace(" ", "T") if t else None
        else:
            d[c.field] = _text(raw)

    @staticmethod
    def _finish_spec(spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        high = spec.pop("_high", None)
        if spec.pop("_freq", False):
            if high is not None:
                if spec.get("type") != "poisson":
                    raise ValueError("the high estimate needs 'events per year'")
                if high < spec["rate"]:
                    raise ValueError("the high estimate is below the events per year")
                return negbin_from_range(spec["rate"], high)
            return spec or None
        model = spec.pop("_model", None)
        if not model:
            if spec:
                raise ValueError("numbers given but no model; choose lognormal, pert, triangular, uniform or fixed")
            return None
        if model.startswith("{"):
            return json.loads(model)  # a custom distribution written as JSON
        dist = MODELS.get(model.lower())
        if not dist:
            raise ValueError(f"unknown model '{model}'; use {', '.join(MODELS)}")
        needed = SPEC_FIELDS[dist]
        missing = [k for k in needed if k not in spec]
        if missing:
            labels = dict((key, label) for label, key in SPEC_COLUMNS)
            raise ValueError(f"{model} needs {', '.join(labels[k] for k in missing)}")
        return {"dist": dist, **{k: spec[k] for k in needed}}

    def _changes(self, data: Dict[str, Any], replace: bool) -> Dict[str, Dict[str, int]]:
        out = {}
        for cls in DATA_TYPES:
            key = cls.collection
            if key not in data:
                continue
            stored = {e.id: e for e in self.repo.list(cls)}
            c = {"created": 0, "updated": 0, "unchanged": 0, "removed": 0}
            incoming = set()
            for d in data[key]:
                incoming.add(d["id"])
                old = stored.get(d["id"])
                if old is None:
                    c["created"] += 1
                else:
                    new = cls.from_dict({**d, "created_at": old.created_at, "updated_at": old.updated_at})
                    if isinstance(new, Risk) and new.method and new.method != "quantitative":
                        # its frequency and loss follow from the method's inputs when it is stored,
                        # not from the (rounded) columns, so compare what would be stored
                        with contextlib.suppress(ValidationError):  # reported by the import itself
                            self._validate(new)
                    c["updated" if audit.diff(old, new) else "unchanged"] += 1
            if replace:
                c["removed"] = len(set(stored) - incoming)
            out[cls.kind] = c
        return out
