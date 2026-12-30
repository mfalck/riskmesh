"""
What an entity must fulfil before it is stored, whichever way it comes in (a form, the API, an import): the register's
own entities here, the others in the areas they belong to. What needs the other units is in _check_unit_rules and the
import (transfer.py).
"""

import math
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import decisions, methods, risk_model
from ..domain import events as risk_events
from ..domain.errors import ValidationError
from ..domain.models import (
    CONTROL_EVENT_STATUSES,
    CONTROL_EVENT_TYPES,
    CONTROL_TYPES,
    IMPLEMENTATION_STATUSES,
    ORGANIZATION_TYPES,
    RISK_EVENT_STATUSES,
    RISK_EVENT_TYPES,
    TEST_DIMENSIONS,
    Asset,
    BusinessUnit,
    ConsequenceScale,
    Control,
    ControlEvent,
    CurrencySetting,
    Entity,
    OrgDimension,
    OrgNode,
    Person,
    Risk,
    RiskEvent,
)
from .core import ServiceCore

CONTROL_TEST_SCORE = {"PASSED": 1.0, "PARTIAL": 0.5, "FAILED": 0.0}
RECORDED_RESULTS = tuple(CONTROL_TEST_SCORE)   # a control test's result: evidence once recorded


def _finite(e: Entity) -> None:
    """NaN and infinity cannot be calculated with, compared or sent as JSON: refused in every field, at any depth."""
    waiting: List[Tuple[str, Any]] = [(f, v) for f, v in e.to_dict().items()]
    while waiting:
        where, value = waiting.pop()
        if isinstance(value, float) and not math.isfinite(value):
            raise ValidationError(f"{type(e).__name__} {where}: numbers must be finite (not {value}).")
        if isinstance(value, dict):
            waiting.extend((f"{where}.{k}", v) for k, v in value.items())
        elif isinstance(value, (list, tuple)):
            waiting.extend((f"{where}[{i}]", v) for i, v in enumerate(value))


def _no_numbers_as_text(value: Any, name: str) -> None:
    """Refuses "1e3" or "1.000" in an estimate: as text, what was meant is a guess (a thousand or one?)."""
    if isinstance(value, dict):
        for k, v in value.items():
            if k not in ("name", "id", "note", "description", "method_version"):
                _no_numbers_as_text(v, f"{name}.{k}")
    elif isinstance(value, (list, tuple)):
        for v in value:
            _no_numbers_as_text(v, name)
    elif isinstance(value, str):
        try:
            float(value)
        except ValueError:
            return
        raise ValidationError(f"{name}: {value[:40]!r} is text; give it as a number (without quotes).")


class Validation(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _check_risk_accountability(self, risk: Risk, scales: Optional[Dict[str, ConsequenceScale]] = None,
                                       dimensions: Optional[Dict[str, OrgDimension]] = None) -> None: ...
        @staticmethod
        def _effect(c: Control) -> Tuple[float, float]: ...
        @staticmethod
        def _lei(entity) -> None: ...
        def _validate_acceptance(self, e: Any) -> bool: ...
        def _validate_accountability(self, e) -> bool: ...
        def _validate_assurance(self, e: Entity) -> bool: ...
        def _validate_control_economics(self, c: Control) -> None: ...
        def _validate_currency(self, e: CurrencySetting) -> None: ...
        def _validate_decision(self, e: Any) -> bool: ...
        def _validate_driver(self, e) -> bool: ...
        def _validate_evidence(self, e) -> bool: ...
        def _validate_frameworks(self, e: Entity) -> bool: ...
        def _validate_incident(self, e) -> bool: ...
        def _validate_insurance(self, e) -> bool: ...
        def _validate_kri(self, e) -> bool: ...
        def _validate_objective(self, e) -> bool: ...
        def _validate_organisation(self, e: Entity) -> bool: ...
        def _validate_portfolio(self, e) -> bool: ...
        def _validate_scenario(self, e) -> bool: ...
        def _validate_shared(self, e: Any) -> bool: ...
        def _validate_third_party(self, e) -> None: ...
        def _validate_threat(self, e) -> bool: ...
        def _validate_threat_links(self, e) -> None: ...
        def _validate_treatment(self, risk: Risk) -> None: ...

    def _validate(self, e: Entity) -> None:
        _finite(e)
        if isinstance(e, Risk):
            for name in ("frequency", "impact", "residual_frequency", "residual_impact", "events", "method_inputs"):
                _no_numbers_as_text(getattr(e, name), name)
        if isinstance(e, CurrencySetting):
            self._validate_currency(e)
        elif isinstance(e, BusinessUnit):
            self._name(e, "Business unit")
            self._enum(e.organization_type, ORGANIZATION_TYPES, "organization_type")
            e.delegate_ids = list(dict.fromkeys(e.delegate_ids or []))
            e.dimension_node_ids = sorted(set(e.dimension_node_ids or []))
            if e.closed_on is not None:
                self._date(e.closed_on, "closed_on")
                e.closed_on = str(e.closed_on)[:10]
            self._lei(e)
        elif isinstance(e, Asset):
            self._name(e, "Asset")
            if not e.asset_type:
                raise ValidationError("Asset type cannot be empty.")
            self._non_negative(e.value, "value")
        elif isinstance(e, Person):
            self._name(e, "Person")
        elif isinstance(e, Risk):
            self._name(e, "Risk")
            e.asset_ids = list(dict.fromkeys(e.asset_ids or []))
            e.service_ids = list(dict.fromkeys(e.service_ids or []))
            e.supplier_ids = list(dict.fromkeys(e.supplier_ids or []))
            e.objective_ids = list(dict.fromkeys(e.objective_ids or []))
            self._validate_threat_links(e)
            e.dimension_node_ids = sorted(set(e.dimension_node_ids or []))
            self._check_placement(e, {n.id: n for n in self.repo.list(OrgNode)})  # an import checks it again
            self._check_risk_accountability(e)  # an import checks it again
            if e.events:
                if e.method and e.method != methods.QUANTITATIVE:
                    raise ValidationError(f"Risk '{e.name}': events under a risk are for risks with estimates "
                                          "entered directly, not for one assessed with a method.")
                try:
                    e.events = risk_events.check(e.events)
                    if e.estimates_after_controls:
                        e.events = self._before_controls(e)
                    for f, spec in risk_events.derive(e.events).items():
                        setattr(e, f, spec)
                except (ValueError, TypeError, KeyError, ArithmeticError) as ex:
                    raise ValidationError(f"Risk '{e.name}': {ex}") from ex
            else:
                e.events = []
                if e.estimates_after_controls:
                    raise ValidationError(f"Risk '{e.name}': estimates of today, with the figures before controls "
                                          "derived, are for risks with events (one event is fine).")
            if e.method and e.method != methods.QUANTITATIVE:
                try:
                    m = methods.get(e.method)
                    inputs = m.validate(e.method_inputs or {})
                except ValueError as ex:
                    raise ValidationError(f"Risk '{e.name}': {ex}") from ex
                # a method that keeps earlier versions returns the version the assessment was made with
                e.method_inputs = {"method_version": m.version, **inputs}
                try:
                    e.method_adjustments = decisions.check_adjustments(e.method_adjustments)
                    specs = decisions.adjust_specs(m.to_specs(inputs, self.scoring), e.method_adjustments)
                except ValueError as ex:
                    raise ValidationError(f"Risk '{e.name}': {ex}") from ex
                for f, spec in specs.items():
                    setattr(e, f, spec)
            else:
                # the estimates are entered directly; they already contain what was adjusted before
                e.method, e.method_inputs, e.method_adjustments = methods.QUANTITATIVE, {}, {}
                if not e.frequency or not e.impact:
                    raise ValidationError(f"Risk '{e.name}': give a frequency and an impact, or an assessment method.")
            e.evidence_categories = list(dict.fromkeys(str(c).strip() for c in e.evidence_categories or []
                                                       if str(c).strip()))
            e.scenario_ids = list(dict.fromkeys(str(c).strip() for c in e.scenario_ids or [] if str(c).strip()))
            from ..domain.uncertainty import SOURCES
            from .sheet_import import check_source
            check_source(e.sheet_source)
            self._validate_treatment(e)
            if e.estimate_source is not None and e.estimate_source not in SOURCES:
                raise ValidationError(f"Risk '{e.name}': the source of the estimates must be one of "
                                      f"{', '.join(SOURCES)}.")
            if not isinstance(e.estimate_uncertainty or {}, dict) or not set(e.estimate_uncertainty or {}) <= {
                    "frequency", "loss"}:
                raise ValidationError(f"Risk '{e.name}': the uncertainty is given as frequency and loss factors.")
            for what, k in list((e.estimate_uncertainty or {}).items()):
                if isinstance(k, bool) or not isinstance(k, (int, float)) or not 1 < k <= 20:
                    raise ValidationError(f"Risk '{e.name}': the {what} factor of uncertainty must be above 1 and "
                                          "at most 20 (2: between half and twice the estimate).")
            e.estimate_uncertainty = {k: float(v) for k, v in (e.estimate_uncertainty or {}).items()}
            e.estimate_basis = (str(e.estimate_basis).strip() or None) if e.estimate_basis is not None else None
            if e.estimate_basis and len(e.estimate_basis) > 200:
                raise ValidationError(f"Risk '{e.name}': the basis of the estimates is at most 200 characters.")
            try:
                e.frequency = risk_model.normalise_frequency(e.frequency) or e.frequency
                e.residual_frequency = risk_model.normalise_frequency(e.residual_frequency)
                risk_model.validate_frequency(e.frequency)
                risk_model.check_impact(e.impact)
                if e.residual_frequency:
                    risk_model.validate_frequency(e.residual_frequency)
                if e.residual_impact:
                    risk_model.check_impact(e.residual_impact)
                for label, spec in (("outage_hours", e.outage_hours),
                                    ("residual_outage_hours", e.residual_outage_hours)):
                    if spec:
                        risk_model.check_impact(spec)
                        dist = risk_model.build_impact_distribution(spec)
                        low = float(spec["value"]) if dist is None else float(dist.ppf(0.001))
                        if low < 0:
                            raise ValueError(f"{label} cannot be negative")
                share = e.outage_share
                if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < float(share) <= 1:
                    raise ValueError("outage_share is the share of the events that take services down: above 0 "
                                     "and at most 1")
                e.outage_share = float(share)
            except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError) as ex:
                raise ValidationError(f"Risk '{e.name}': {ex}") from ex
        elif isinstance(e, Control):
            self._name(e, "Control")
            self._enum(e.control_type, CONTROL_TYPES, "control_type")
            self._enum(e.implementation_status, IMPLEMENTATION_STATUSES, "implementation_status")
            if e.effectiveness_rating is not None and e.effectiveness_rating not in (1, 2, 3, 4, 5):
                raise ValidationError("effectiveness_rating must be 1-5.")
            self._validate_control_economics(e)
            e.risk_ids = list(dict.fromkeys(e.risk_ids or []))
            # ids of events the risks no longer have are ignored when the effect is applied (events.chosen)
            e.event_ids = list(dict.fromkeys(str(i) for i in e.event_ids or []))
            from ..domain.kri import iso_control
            e.iso_refs = list(dict.fromkeys(r for r in (iso_control(x) for x in e.iso_refs or []) if r))
            self._validate_threat_links(e)
        elif isinstance(e, RiskEvent):
            self._name(e, "Risk event")
            self._enum(e.event_type, RISK_EVENT_TYPES, "event_type")
            self._enum(e.status, RISK_EVENT_STATUSES, "status")
            self._date(e.date, "date")
            self._non_negative(e.financial_impact, "financial_impact")
        elif isinstance(e, ControlEvent):
            self._enum(e.event_type, CONTROL_EVENT_TYPES, "event_type")
            self._enum(e.status, CONTROL_EVENT_STATUSES, "status")
            self._date(e.date, "date")
            if e.status in RECORDED_RESULTS and str(e.date)[:10] > date.today().isoformat():
                raise ValidationError(f"A result ({e.status}) cannot be dated in the future ({e.date}); a test that "
                                      "is planned is IN_PROGRESS.")
            for name in ("sample_size", "exceptions"):
                n = getattr(e, name)
                if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 0):
                    raise ValidationError(f"{name} must be a whole number, 0 or more.")
            if e.sample_size is not None and (e.exceptions or 0) > e.sample_size:
                raise ValidationError("A test cannot have more exceptions than items in its sample.")
            if e.dimension is not None:
                self._enum(e.dimension, TEST_DIMENSIONS, "dimension")
        elif not (self._validate_portfolio(e) or self._validate_incident(e) or self._validate_evidence(e)
                     or self._validate_objective(e) or self._validate_insurance(e) or self._validate_acceptance(e)
                     or self._validate_decision(e) or self._validate_threat(e) or self._validate_driver(e)
                     or self._validate_shared(e)
                     or self._validate_scenario(e) or self._validate_kri(e)
                     or self._validate_organisation(e) or self._validate_accountability(e)
                     or self._validate_frameworks(e) or self._validate_assurance(e)):
            self._validate_third_party(e)
        # Unit name uniqueness and hierarchy cycles need the repository:
        # see _check_unit_rules and import_data.

    @staticmethod
    def _check_placement(risk: Risk, nodes: Dict[str, Any]) -> None:
        """A risk has at most one place in each dimension (unknown values are refused elsewhere)."""
        seen: Dict[str, str] = {}
        for node_id in risk.dimension_node_ids:
            node = nodes.get(node_id)
            if node is None:
                continue
            if node.dimension_id in seen:
                raise ValidationError(f"Risk '{risk.name}' can have only one place in each dimension, not both "
                                      f"'{nodes[seen[node.dimension_id]].name}' and '{node.name}'.")
            seen[node.dimension_id] = node_id

    def _before_controls(self, risk: Risk) -> List[Dict[str, Any]]:
        """
        The events of a risk estimated as it is today: their estimates become the figures after controls,
        and the figures before are those divided by the effects of the implemented controls on each event
        (an event's frequency or loss given without figures after controls is taken as today's).
        """
        controls = [c for c in self.repo.list(Control) if risk.id in c.risk_ids
                    and c.implementation_status == "IMPLEMENTED" and (c.frequency_reduction or c.impact_reduction)]
        # (one that AssuranceMesh does not conclude to work has no effect, so nothing is added back for it)
        out = []
        for e in risk.events:
            e = dict(e)
            e["residual_frequency"] = e.get("residual_frequency") or e["frequency"]
            e["residual_impact"] = e.get("residual_impact") or e["impact"]
            kf, before = 1.0, e["residual_impact"]
            for c in controls:
                if e["id"] in risk_events.chosen(risk.events, c.event_ids):
                    fr, ir = self._effect(c)
                    kf = kf * (1 - fr)
                    before = decisions.change_loss(before, ir, remove=True, control=c.id) or before
            e["frequency"] = decisions.scale_frequency(e["residual_frequency"], 1 / kf)
            # (an event's consequences stay as they were given: the parts of today's loss)
            e["impact"] = before
            out.append(e)
        return out
