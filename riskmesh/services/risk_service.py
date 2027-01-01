"""
Business tier. All rules live in this package, each area in a module of its own
that RiskService inherits from: among them validation.py, transfer.py (backup and
import), audit_verification.py, quantification.py, model_card.py and runs.py. Here
are the register's own entities (units, assets, persons, risks, controls and their
events), the overviews, and what makes a write one transaction with an audit trail.

It depends only on the `Repository` interface, so it works unchanged with
the JSON, SQL and Neo4j backends, and it knows nothing about HTTP or GUIs.
"""

import functools
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..domain import analytic, decisions, methods, risk_model
from ..domain import events as risk_events
from ..domain.consequences import Severity
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import (
    DATA_TYPES,
    ApiToken,
    Asset,
    AuditEntry,
    BusinessUnit,
    Control,
    ControlEvent,
    CurrencySetting,
    DatasetInfo,
    Person,
    Risk,
    RiskEvent,
    User,
)
from .acceptance import ACCEPTANCE_WRITE_METHODS, RiskTreatment
from .accountability import ACCOUNTABILITY_WRITE_METHODS, Accountability
from .anchors import ANCHOR_WRITE_METHODS, AnchorAdmin
from .assurance import ASSURANCE_WRITE_METHODS, AssuranceReports
from .audit_verification import AuditVerification
from .branding import Branding
from .closing import CLOSING_WRITE_METHODS, Closing
from .core import ScoringScale, _is_optional, _now, _package_version, build_hash  # noqa: F401
from .currency import Currencies
from .customer_access import CUSTOMER_ACCESS_ADMIN, CUSTOMER_ACCESS_WRITE_METHODS, CustomerAccess
from .customer_report import CustomerReport
from .decision_log import DECISION_LOG_WRITE_METHODS, DecisionLog
from .decisions import DECISION_WRITE_METHODS, Decisions
from .dependencies import Dependencies
from .dora import DoraExtract
from .drivers import DRIVER_WRITE_METHODS, Drivers
from .effectiveness import EFFECTIVENESS_WRITE_METHODS, Effectiveness
from .evidence import EVIDENCE_WRITE_METHODS, Evidence
from .excel import ExcelExchange
from .frameworks import FRAMEWORK_WRITE_METHODS, ControlFrameworks
from .incidents import INCIDENT_WRITE_METHODS, Incidents
from .insurance import INSURANCE_WRITE_METHODS, Insurance
from .kri_outlook import KriOutlook
from .kris import KRI_WRITE_METHODS, KrisFindings
from .management_report import ManagementReport
from .model_card import ModelCard
from .objectives import OBJECTIVE_WRITE_METHODS, Objectives
from .organisation import ORGANISATION_WRITE_METHODS, Organisation
from .patterns import Patterns
from .portfolio import PORTFOLIO_WRITE_METHODS, Portfolio
from .projection import Horizon
from .quantification import Quantification
from .questions import Questions
from .reference import REFERENCE_WRITE_METHODS, ReferenceData
from .register import REGISTER_WRITE_METHODS, RiskRegister
from .reporting import REPORTING_WRITE_METHODS, Reporting
from .role_dashboard import RoleDashboard
from .runs import RUN_WRITE_METHODS, AnalysisRuns
from .sandboxes import SANDBOX_WRITE_METHODS, Promotion, Sandboxes
from .scenarios import SCENARIO_WRITE_METHODS, Scenarios
from .shared_weakness import SHARED_WRITE_METHODS, SharedWeaknesses
from .sheet_import import SHEET_IMPORT_WRITE_METHODS, SheetImport
from .significance import Significance
from .soundness import Soundness
from .third_party import THIRD_PARTY_WRITE_METHODS, ThirdParty
from .threats import THREAT_WRITE_METHODS, Threats
from .tour import Tour
from .transfer import TRANSFER_WRITE_METHODS, DataTransfer
from .unit_view import UnitView
from .users import USER_WRITE_METHODS, UserAdmin, token_state
from .validation import CONTROL_TEST_SCORE, RECORDED_RESULTS, Validation  # noqa: F401


class RiskService(AnalysisRuns, ModelCard, Quantification, Validation, AuditVerification, DataTransfer,
                  Currencies, UserAdmin, AnchorAdmin, Closing, Reporting, ThirdParty, Portfolio, Incidents, DoraExtract, Evidence,
                  Objectives, Threats, Decisions, Insurance, Drivers,
                  Scenarios, CustomerReport, RoleDashboard, ManagementReport, Significance, ExcelExchange, KrisFindings,
                  ReferenceData, Organisation, Accountability, Tour, Sandboxes, Promotion, Branding, SheetImport, KriOutlook,
                  Patterns, ControlFrameworks, AssuranceReports, Horizon, RiskTreatment, DecisionLog, Dependencies,
                  RiskRegister, CustomerAccess, Questions, SharedWeaknesses, Effectiveness,
                  Soundness, UnitView):

    def as_one_change(self, work: Callable[[], Any]) -> Any:
        """Runs work (calls of this service) as one write: all of it or nothing, stored once at the end."""
        return work()

    def reset_all(self) -> None:
        """
        Deletes all risk data, runs and the audit log (demo/testing); the chain
        starts again. Users and their tokens are kept (otherwise nobody could log
        in afterwards) and are recorded at the start of the new chain.
        """
        users, tokens = self.repo.list(User), self.repo.list(ApiToken)
        self.repo.clear()
        self._head = None
        self._last_audit_ts = None
        self._settings_noted = False   # the new chain starts without them
        for t in tokens:
            self.repo.save(t)
        for u in users:
            self._save(u, "CREATE", details=f"{u.username} (kept when the data was reset)", stamp=False)
        for t in tokens:
            if t.token_type == "api":   # an API key the log does not know is an error (check_tokens)
                self._audit("TOKEN", t.kind, t.id, f"API token '{t.name}' (kept when the data was reset)",
                            state=token_state(t))

    # =====================================================================
    # Example data: marked as such wherever it goes (riskmesh demo)
    # =====================================================================

    def dataset_info(self) -> Optional[DatasetInfo]:
        """What the data is, if it is an example: None for real data."""
        found = self.repo.list(DatasetInfo)
        return found[0] if found else None

    @property
    def is_demo(self) -> bool:
        info = self.dataset_info()
        return bool(info and info.demo)

    def demo_notice(self) -> Optional[str]:
        """The line every client and report shows on example data; None for real data."""
        info = self.dataset_info()
        if not (info and info.demo):
            return None
        return (f"DEMO DATA - {info.title}: an invented organisation, not real figures"
                + (f" (dates relative to {info.loaded_on})" if info.loaded_on else ""))

    def check_can_load_example(self) -> None:
        """
        Example data replaces everything, so it is only loaded where nothing real can be lost: in a
        workspace without data, or one that already holds example data.
        """
        if self.is_sandbox:
            raise ConflictError("Example data is not loaded into a sandbox: load it in a workspace of its own.")
        if self.is_demo:
            return
        if any(self.repo.list(cls) for cls in DATA_TYPES if cls not in (DatasetInfo, CurrencySetting)):
            raise ConflictError(
                "This workspace holds data that is not example data, and loading an example would delete it. "
                "Load the example in a workspace of its own: add one to the configuration, e.g. "
                "[workspaces.demo] with its own storage, and use `riskmesh -w demo demo`.")

    def mark_dataset(self, name: str, title: str, loaded_on: Optional[str] = None,
                     description: Optional[str] = None) -> DatasetInfo:
        """Marks the data as an example. Only for data that was just loaded by `riskmesh demo`."""
        for old in self.repo.list(DatasetInfo):
            self._delete(DatasetInfo, old.id)
        return self._create(DatasetInfo, name=name, title=title, demo=True, loaded_on=loaded_on,
                            description=description)

    # =====================================================================
    # Business units
    # =====================================================================

    def _descendant_ids(self, unit_id: str, units: Optional[List[BusinessUnit]] = None) -> List[str]:
        """unit_id and all units below it."""
        children: Dict[Optional[str], List[str]] = defaultdict(list)
        for bu in units if units is not None else self.repo.list(BusinessUnit):
            children[bu.parent_id].append(bu.id)
        out, stack = [], [unit_id]
        while stack:
            current = stack.pop()
            if current not in out:
                out.append(current)
                stack.extend(children.get(current, []))
        return out

    def _open_units(self) -> List[BusinessUnit]:
        return [u for u in self.repo.list(BusinessUnit) if not u.closed_on]

    def _check_unit_rules(self, bu: BusinessUnit) -> None:
        for other in self.repo.list(BusinessUnit, name=bu.name.strip() if bu.name else bu.name):
            if other.id != bu.id and not other.closed_on and not bu.closed_on:
                raise ConflictError(f"Business unit with name '{bu.name}' already exists.")
        code = (bu.code or "").strip().casefold()
        if code and not bu.closed_on:   # a closed unit's org. number can be given to a new one; the GUID tells them apart
            other = next((o for o in self.repo.list(BusinessUnit) if o.id != bu.id and not o.closed_on
                          and (o.code or "").strip().casefold() == code), None)
            if other:
                raise ConflictError(f"The org. number '{bu.code}' is already used by '{other.name}'.")
        if bu.parent_id and bu.parent_id in self._descendant_ids(bu.id):
            raise ValidationError("A business unit cannot be placed below itself.")

    def create_business_unit(self, name: str, description: Optional[str] = None,
                             parent_id: Optional[str] = None, effective_date: Optional[str] = None,
                             **optional: Any) -> BusinessUnit:
        """effective_date: when the unit came into being, if that was earlier than today."""
        self._not_by_hand(optional)
        bu = BusinessUnit(name=name, description=description, parent_id=parent_id, **optional)
        self._validate(bu)
        self._check_unit_rules(bu)
        self._number_units([bu], self.repo.list(BusinessUnit))
        created = self._create(BusinessUnit, **{k: v for k, v in bu.to_dict().items()
                                                if k not in ("created_at", "updated_at")})
        self._sync_history(effective_date)
        return created

    @staticmethod
    def _not_by_hand(fields: Dict[str, Any]) -> None:
        if fields.get("number") is not None:
            raise ValidationError("RiskMesh gives each unit its permanent number; use `code` for your own.")
        if fields.get("closed_on") is not None:
            raise ValidationError("Close a unit with close_business_unit (or split or merge it).")

    def get_business_unit(self, unit_id: str) -> BusinessUnit:
        return self._require(BusinessUnit, unit_id, "Business unit")

    def list_business_units(self, include_closed: bool = False) -> List[BusinessUnit]:
        units = self.repo.list(BusinessUnit) if include_closed else self._open_units()
        return sorted(units, key=lambda b: b.name)

    def update_business_unit(self, unit_id: str, effective_date: Optional[str] = None,
                             **changes: Any) -> BusinessUnit:
        """effective_date: when a new name, parent etc. took effect, if that was earlier than today."""
        candidate = self.get_business_unit(unit_id)
        if set(changes) & {"number", "closed_on"}:
            raise ValidationError("A unit's number never changes, and it is closed with close_business_unit.")
        if candidate.closed_on and set(changes) - {"description"}:
            raise ConflictError(f"'{candidate.name}' was closed on {candidate.closed_on}; reopen it to change it.")
        if candidate.number is None:  # from before numbers existed
            self._number_units([candidate], self.repo.list(BusinessUnit))
            changes["number"] = candidate.number
        for k, v in changes.items():
            if hasattr(candidate, k):
                setattr(candidate, k, v)
        if "name" in changes:
            self._validate(candidate)
        self._lei(candidate)
        self._check_unit_rules(candidate)
        updated = self._update(BusinessUnit, unit_id, changes)
        self._sync_history(effective_date)
        return updated

    def delete_business_unit(self, unit_id: str, cascade: bool = False) -> List[str]:
        """
        Deletes a unit with everything that belongs to it (assets, risks,
        controls, events). If it has child units, `cascade=True` is required
        and the whole subtree is deleted. Returns the deleted unit IDs.
        For mistakes: a unit that really existed is closed, split or merged
        instead. Its number is not reused and its history is kept either way.
        """
        self.get_business_unit(unit_id)
        units = self._descendant_ids(unit_id)
        if len(units) > 1 and not cascade:
            raise ConflictError("Business unit has child units; delete with cascade=True.")
        for uid in reversed(units):  # children first
            self._delete_unit_appetites(uid)
            self._delete_unit_objectives(uid)
            self._delete_observations_at("business_unit_id", uid)
            self._delete(BusinessUnit, uid)
        self._sync_history()
        return units

    def assign_risk_owner(self, unit_id: str, person_id: Optional[str]) -> BusinessUnit:
        """Sets (or with person_id=None clears) the risk owner."""
        return self.update_business_unit(unit_id, risk_owner_id=person_id)

    def add_delegate(self, unit_id: str, person_id: str) -> BusinessUnit:
        bu = self.get_business_unit(unit_id)
        self._require(Person, person_id, "Person")
        if person_id in bu.delegate_ids:
            return bu
        return self._update(BusinessUnit, unit_id, {"delegate_ids": bu.delegate_ids + [person_id]})

    def remove_delegate(self, unit_id: str, person_id: str) -> BusinessUnit:
        bu = self.get_business_unit(unit_id)
        if person_id not in bu.delegate_ids:
            return bu
        return self._update(BusinessUnit, unit_id, {"delegate_ids": [d for d in bu.delegate_ids if d != person_id]})

    def organisation_tree(self) -> List[Dict[str, Any]]:
        """Nested hierarchy of the units that are not closed: [{id, name, ..., children: [...]}, ...]."""
        units = self._open_units()
        known = {u.id for u in units}
        nodes = {u.id: {**u.to_dict(), "children": []} for u in units}
        roots = []
        for u in sorted(units, key=lambda x: x.name):
            if u.parent_id in known:
                nodes[u.parent_id]["children"].append(nodes[u.id])
            else:
                roots.append(nodes[u.id])
        return roots

    # =====================================================================
    # Assets and persons
    # =====================================================================

    def create_asset(self, unit_id: str, name: str, asset_type: str, description: Optional[str] = None,
                     criticality: Optional[str] = None, **optional: Any) -> Asset:
        self.get_business_unit(unit_id)
        return self._create(Asset, name=name, asset_type=asset_type, business_unit_id=unit_id,
                            description=description, criticality=criticality, **optional)

    def get_asset(self, asset_id: str) -> Asset:
        return self._require(Asset, asset_id, "Asset")

    def list_assets(self, unit_id: Optional[str] = None) -> List[Asset]:
        filters = {"business_unit_id": unit_id} if unit_id else {}
        return sorted(self.repo.list(Asset, **filters), key=lambda a: a.name)

    def update_asset(self, asset_id: str, **changes: Any) -> Asset:
        return self._update(Asset, asset_id, changes)

    def delete_asset(self, asset_id: str) -> None:
        self._delete(Asset, asset_id)

    def create_person(self, name: str, title: Optional[str] = None, email: Optional[str] = None) -> Person:
        return self._create(Person, name=name, title=title, email=email)

    def get_person(self, person_id: str) -> Person:
        return self._require(Person, person_id, "Person")

    def list_persons(self) -> List[Person]:
        return sorted(self.repo.list(Person), key=lambda p: p.name)

    def update_person(self, person_id: str, **changes: Any) -> Person:
        return self._update(Person, person_id, changes)

    def delete_person(self, person_id: str) -> None:
        """Deletes a person; they are removed as risk owner, delegate and owner of risks/controls."""
        self._delete(Person, person_id)

    # =====================================================================
    # Risks
    # =====================================================================

    def create_risk(self, unit_id: str, name: str, frequency: Optional[Dict[str, Any]] = None,
                    impact: Optional[Dict[str, Any]] = None, **optional: Any) -> Risk:
        """Optional: description, category, asset_ids, owner_id, residual_frequency, residual_impact,
        service_ids, supplier_ids; or method + method_inputs instead of frequency/impact."""
        if (optional.get("method") or methods.QUANTITATIVE) != methods.QUANTITATIVE:
            if optional.get("method_adjustments"):
                raise ValidationError("Control adjustments are made when a control is implemented.")
            given = {"frequency": frequency, "impact": impact, **optional}
            self._no_lost_estimates({f: given.get(f) for f in self.ESTIMATES if given.get(f)}, None)
        self._use_current_method(optional.get("method"), optional)
        return self._create(Risk, name=name, business_unit_id=unit_id, frequency=frequency, impact=impact,
                            **optional)

    def get_risk(self, risk_id: str) -> Risk:
        return self._require(Risk, risk_id, "Risk")

    def list_risks(self, unit_id: Optional[str] = None, category: Optional[str] = None,
                   include_children: bool = False) -> List[Risk]:
        risks = self.repo.list(Risk, **({"category": category} if category else {}))
        if unit_id:
            units = set(self._descendant_ids(unit_id) if include_children else [unit_id])
            risks = [r for r in risks if r.business_unit_id in units]
        return sorted(risks, key=lambda r: r.name)

    def update_risk(self, risk_id: str, **changes: Any) -> Risk:
        stored = self.get_risk(risk_id)
        if stored.events and changes.get("events") is None:
            changes.pop("events", None)
            self._estimates_to_events(stored, changes)
        if "method" in changes or "method_inputs" in changes:
            self._use_current_method(changes.get("method"), changes, stored)
        source = stored.sheet_source or {}
        if (source.get("from_score") and "sheet_source" not in changes
                and any(f in changes for f in ("method", "method_inputs", *self.ESTIMATES))):
            # assessed in RiskMesh: no longer only a score converted on the scale
            changes["sheet_source"] = {**source, "from_score": False, "assessed_on": date.today().isoformat()}
        key = (changes["method"] or methods.QUANTITATIVE) if "method" in changes else stored.method
        if key and key != methods.QUANTITATIVE:
            given = {f: changes.pop(f) for f in self.ESTIMATES if f in changes}
            self._no_lost_estimates(given, stored)
            self._check_adjustment_change(changes, stored, key)
        elif changes.get("method_adjustments"):
            raise ValidationError("Control adjustments are only for risks assessed with a method; "
                                  "change the estimates instead.")
        return self._update(Risk, risk_id, changes)

    ESTIMATES = ("frequency", "impact", "residual_frequency", "residual_impact")

    @staticmethod
    def _estimates_to_events(stored: Risk, changes: Dict[str, Any]) -> None:
        """
        A risk with events has its estimates derived from them. Unchanged estimates (a form that sends
        them back) are dropped; new figures after controls (e.g. from implementing a control) are
        spread over the events; anything else is refused, because it would be lost.
        """
        given = {f: changes.pop(f) for f in RiskService.ESTIMATES if f in changes}
        changed = {f: v for f, v in given.items() if v != getattr(stored, f)}
        if "frequency" in changed or "impact" in changed:
            raise ValidationError(f"'{stored.name}' has events: change the frequency and loss of its events, "
                                  "or remove the events to enter the risk's own estimates.")
        if changed:
            try:
                changes["events"] = risk_events.apply_residual(stored.events, changed.get("residual_frequency"),
                                                               changed.get("residual_impact"))
            except (ValueError, KeyError, TypeError) as ex:
                raise ValidationError(f"'{stored.name}': {ex}") from ex

    @staticmethod
    def _no_lost_estimates(given: Dict[str, Any], stored: Optional[Risk]) -> None:
        """
        A method derives these from its inputs each time the risk is stored, so a change to them
        would be lost. It is refused; a form that sends them back unchanged is fine.
        """
        changed = [f for f, v in given.items() if stored is None or v != getattr(stored, f)]
        if changed:
            raise ValidationError(
                f"{', '.join(changed)} cannot be set on a risk assessed with a method: they follow from the "
                "method's inputs. Change the inputs, or change the method to 'quantitative' to enter estimates.")

    @staticmethod
    def _same_assessment(key: Optional[str], inputs: Any, stored: Risk) -> bool:
        """True when these inputs say the same as the stored ones (apart from the method's version)."""
        if key != stored.method:
            return False
        try:
            m = methods.get(str(key))
            a, b = (m.validate({k: v for k, v in (x or {}).items() if k != "method_version"})
                    for x in (inputs, stored.method_inputs))
        except (ValueError, AttributeError):
            return False  # _validate reports what is wrong
        return a == b

    def _check_adjustment_change(self, changes: Dict[str, Any], stored: Risk, key: str) -> None:
        """
        Adjustments come from implementing controls; by hand they can only be removed. A new
        assessment may already take the controls into account, so then it must be decided
        whether they still apply: otherwise they could be counted twice, or lost.
        """
        if "method_adjustments" in changes:
            wanted = changes["method_adjustments"] or {}
            if not isinstance(wanted, dict) or any(stored.method_adjustments.get(c) != a for c, a in wanted.items()):
                raise ValidationError("Control adjustments can only be removed here; they are made when a "
                                      "control is implemented.")
            changes["method_adjustments"] = wanted
            return
        active = [a.get("name") or c for c, a in stored.method_adjustments.items() if not a.get("included")]
        if active and not self._same_assessment(key, changes.get("method_inputs", stored.method_inputs), stored):
            raise ValidationError(
                f"The figures after controls also include: {', '.join(active)}. Decide whether the new assessment "
                "already takes them into account: send method_adjustments with those that still apply on top of "
                "it (as they are stored), or {} if none do.")

    @staticmethod
    def _use_current_method(method: Optional[str], data: Dict[str, Any], stored: Optional[Risk] = None) -> None:
        """
        New assessments use the current version of a method. A stored assessment keeps the version
        it was made with when its inputs are changed, so a small correction does not also change
        the model under it; only a version whose figures were wrong (outdated) moves to the current
        one. Upgrading on purpose is update_assessment_method.
        """
        key = method or (stored.method if stored else None)
        inputs = data.get("method_inputs")
        if stored is not None and stored.method == key and isinstance(inputs, dict) and inputs.get("method_version") \
                and stored.method_inputs.get("method_version") \
                and str(inputs["method_version"]) != str(stored.method_inputs["method_version"]):
            raise ValidationError(
                f"The assessment of '{stored.name}' was made with version {stored.method_inputs['method_version']} of "
                "its method. Another version can give other figures, so it is not changed along with the inputs: use "
                f"'riskmesh methods --update \"{stored.name}\"' (POST /risks/<id>/update-method), with the reason.")
        if not key or key == methods.QUANTITATIVE or not isinstance(inputs, dict):
            return
        try:
            m = methods.get(key)
            kept = stored.method_inputs.get("method_version") if stored is not None and stored.method == key else None
            if kept and stored is not None and "method_version" not in inputs and not m.outdated(stored.method_inputs):
                data["method_inputs"] = {**inputs, "method_version": kept}
                return
            if not m.outdated(inputs) and not (stored and stored.method == key and m.outdated(stored.method_inputs)):
                return
            if stored is not None and stored.method == key and m.outdated(stored.method_inputs):
                same = m.validate({**inputs, "method_version": stored.method_inputs.get("method_version")})
                if same == m.validate(stored.method_inputs):
                    data["method_inputs"] = dict(stored.method_inputs)
                    return
        except ValueError:
            pass  # _validate reports what is wrong
        data["method_inputs"] = {k: v for k, v in inputs.items() if k != "method_version"}

    def outdated_assessments(self, every: bool = False) -> List[Dict[str, Any]]:
        """
        Risks assessed with an earlier version of a method whose figures have since been
        corrected, with the figures as they are and as the current version gives them. Each is
        the risk's own annual loss, before drivers and outages. Nothing is changed. every: also
        those made with an earlier version that is not wrong, only replaced (`reason` is then None).
        """
        out = []
        for risk in self.list_risks():
            if not risk.method or risk.method == methods.QUANTITATIVE:
                continue
            try:
                m = methods.get(risk.method)
                why = m.outdated(risk.method_inputs)
                version = risk.method_inputs.get("method_version")
                if not why and not (every and version and str(version) != str(m.version)):
                    continue
                inputs = m.validate(m.upgraded(risk.method_inputs))
                new = decisions.adjust_specs(m.to_specs(inputs, self.scoring), risk.method_adjustments)
            except ValueError:  # e.g. a plugin that is not installed
                continue
            now = {f: getattr(risk, f) for f in new}
            row: Dict[str, Any] = {"id": risk.id, "name": risk.name, "business_unit_id": risk.business_unit_id,
                                   "method": risk.method, "version": risk.method_inputs.get("method_version"),
                                   "current_version": m.version, "reason": why, "residual": None}
            row["inherent"] = {"now": self._own_figures(now, ""), "updated": self._own_figures(new, "")}
            if new.get("residual_frequency") or new.get("residual_impact"):
                row["residual"] = {"now": self._own_figures(now, "residual_"),
                                   "updated": self._own_figures(new, "residual_")}
            out.append(row)
        return out

    @staticmethod
    def _own_figures(specs: Dict[str, Any], prefix: str) -> Dict[str, float]:
        freq = specs.get(prefix + "frequency") or specs["frequency"]
        impact = specs.get(prefix + "impact") or specs["impact"]
        stats = analytic.aggregate([(freq, impact)]).statistics()
        return {f: stats[f] for f in ("mean", "p50", "p80", "p90", "p99")}

    def update_assessment_method(self, risk_id: str) -> Risk:
        """
        Recalculates one risk with the current version of its method; recorded with the old and new figures.
        A version that is not known to be wrong is only replaced for a reason.
        """
        row = next((r for r in self.outdated_assessments(every=True) if r["id"] == risk_id), None)
        if row is None:
            self.get_risk(risk_id)
            raise ValidationError("This risk already uses the current version of its method.")
        if not row["reason"]:
            self._need_reason(f"Version {row['version']} of the {row['method']} method is not wrong, only replaced, and "
                              "another version can give other figures")
        part = row["residual"] or row["inherent"]
        basis = (f"{row['method']} method version {row['version']} -> {row['current_version']}: expected annual loss "
                 f"{part['now']['mean']:,.0f} -> {part['updated']['mean']:,.0f}, "
                 f"P99 {part['now']['p99']:,.0f} -> {part['updated']['p99']:,.0f}")
        risk = self.get_risk(risk_id)
        inputs = methods.get(risk.method).upgraded(risk.method_inputs)
        with self.context(reason=f"{self.reason} - {basis}" if self.reason else basis):
            return self._update(Risk, risk_id, {"method_inputs": inputs})

    def delete_risk(self, risk_id: str) -> None:
        """Deletes the risk and its events, and unlinks it from controls."""
        self._delete(Risk, risk_id)

    def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Derived 1-5 scores and key figures, inherent and residual (incl. outage consequences)."""
        s = self.scoring
        if risk.outage_hours or risk.residual_outage_hours:
            graph = graph or self._graph()
        e = self.engine_risk(risk, graph)  # incl. consequences and the drivers' levels

        def severity(residual: bool):
            sev = Severity.from_risk(e, residual)
            return sev if sev.has_consequences else sev.impact
        inherent = risk_model.risk_scores(e["frequency"], severity(False), s.likelihood_bands, s.impact_bands)
        residual = risk_model.risk_scores(e.get("residual_frequency") or e["frequency"], severity(True),
                                          s.likelihood_bands, s.impact_bands)
        return {"inherent": inherent, "residual": residual}

    def risk_view(self, risk: Risk, controls_by_risk: Optional[Dict[str, List[str]]] = None,
                  graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """A risk as presented to clients: stored fields + derived scores + linked controls."""
        if controls_by_risk is None:
            controls_by_risk = self._controls_by_risk()
        summary = outdated = None
        if risk.method and risk.method != methods.QUANTITATIVE:
            try:
                m = methods.get(risk.method)
                outdated = m.outdated(risk.method_inputs)
                summary = m.summary(risk.method_inputs)
            except (ValueError, KeyError):
                summary = None
        return {**risk.to_dict(), "method_summary": summary, "method_outdated": outdated, "scores": self.risk_scores(risk, graph),
                "control_ids": controls_by_risk.get(risk.id, [])}

    def _controls_by_risk(self) -> Dict[str, List[str]]:
        out: Dict[str, List[str]] = defaultdict(list)
        for c in self.repo.list(Control):
            for rid in c.risk_ids:
                out[rid].append(c.id)
        return out

    def list_risk_views(self, **filters: Any) -> List[Dict[str, Any]]:
        cbr = self._controls_by_risk()
        risks = self.list_risks(**filters)
        graph = self._graph() if any(r.outage_hours or r.residual_outage_hours for r in risks) else None
        return [self.risk_view(r, cbr, graph) for r in risks]

    # =====================================================================
    # Controls
    # =====================================================================

    def create_control(self, unit_id: str, name: str, **optional: Any) -> Control:
        """Optional: description, control_type, implementation_status,
        effectiveness_rating, owner_id, risk_ids, event_ids (events of those risks it acts on), in_place."""
        self._check_event_ids(optional.get("event_ids"), optional.get("risk_ids") or [], name)
        return self._create(Control, name=name, business_unit_id=unit_id, **optional)

    def _check_event_ids(self, event_ids: Any, risk_ids: List[str], name: str) -> None:
        """The events a control is given must be events of its risks."""
        if not event_ids:
            return
        if not isinstance(event_ids, list):
            raise ValidationError("event_ids must be a list.")
        known = {ev["id"] for rid in risk_ids for ev in getattr(self.repo.get(Risk, rid), "events", None) or []}
        names = {ev["name"]: ev["id"] for rid in risk_ids
                 for ev in getattr(self.repo.get(Risk, rid), "events", None) or []}
        for i, x in enumerate(event_ids):
            if x not in known and x in names:  # an event's name is fine too
                event_ids[i] = names[x]
        unknown = [x for x in event_ids if x not in known]
        if unknown:
            raise ValidationError(f"Control '{name}': {str(unknown[0])[:80]!r} is not an event of its risks.")

    def get_control(self, control_id: str) -> Control:
        return self._require(Control, control_id, "Control")

    def list_controls(self, unit_id: Optional[str] = None, risk_id: Optional[str] = None) -> List[Control]:
        controls = self.repo.list(Control, **({"business_unit_id": unit_id} if unit_id else {}))
        if risk_id:
            controls = [c for c in controls if risk_id in c.risk_ids]
        return sorted(controls, key=lambda c: c.name)

    def update_control(self, control_id: str, **changes: Any) -> Control:
        """
        A control whose effect implement_control built into its risks takes them along: no longer
        implemented, its effect is taken out; a new failure rate or reduction moves them.
        """
        before = Control.from_dict(self.get_control(control_id).to_dict())
        if changes.get("event_ids") or "risk_ids" in changes:
            if changes.get("event_ids"):
                changes["event_ids"] = list(changes["event_ids"])
            self._check_event_ids(changes.get("event_ids", before.event_ids) if changes.get("event_ids") else None,
                                  changes.get("risk_ids", before.risk_ids) or [], before.name)
        after = self._follow_control(before, self._update(Control, control_id, changes))
        # a failure rate says how much a partly effective control works (services/control_assurance.py)
        return self._assure(after) if after.assurance and "failure_rate" in changes else after

    def delete_control(self, control_id: str) -> None:
        """Deletes the control and its test events, and takes an effect built into its risks out again."""
        before = Control.from_dict(self.get_control(control_id).to_dict())
        if before.built_in and before.implementation_status == "IMPLEMENTED":
            gone = Control.from_dict({**before.to_dict(), "implementation_status": "RETIRED"})
            self._follow_control(before, gone)
        self._delete(Control, control_id)

    def latest_control_tests(self) -> Dict[str, ControlEvent]:
        """
        The test that says how each control stands: the latest one. A control in several places has a latest test in
        each, and what was tested (its design, its operation) has its own: the worst of them counts, so that one
        passed at one supplier does not hide one that failed at another. A test that names no place is about all.
        """
        def when(ev: ControlEvent) -> Tuple[str, str]:
            return ev.date, ev.created_at or ""
        done: Dict[str, List[ControlEvent]] = {}
        for ev in self.repo.list(ControlEvent):
            if ev.status != "IN_PROGRESS":
                done.setdefault(ev.control_id, []).append(ev)
        latest: Dict[str, ControlEvent] = {}
        for control_id, events in done.items():
            events = [e for e in events if not e.place_retired] or events
            newest: Dict[Tuple[Optional[str], str], ControlEvent] = {}
            places: List[Optional[str]] = [*{e.place_id for e in events if e.place_id}] or [None]
            for place in places:
                for e in events:
                    key = place, e.dimension or "OPERATING_EFFECTIVENESS"
                    if e.place_id in (None, place) and (key not in newest or when(e) > when(newest[key])):
                        newest[key] = e
            worst = min(CONTROL_TEST_SCORE[e.status] for e in newest.values())
            latest[control_id] = max((e for e in newest.values() if CONTROL_TEST_SCORE[e.status] == worst), key=when)
        return latest

    # =====================================================================
    # Risk events and control events
    # =====================================================================

    def create_risk_event(self, risk_id: str, name: str, date: str, **optional: Any) -> RiskEvent:
        """Optional: event_type, status, description, impact_description, financial_impact."""
        return self._create(RiskEvent, risk_id=risk_id, name=name, date=date, **optional)

    def get_risk_event(self, event_id: str) -> RiskEvent:
        return self._require(RiskEvent, event_id, "Risk event")

    def list_risk_events(self, risk_id: Optional[str] = None, unit_id: Optional[str] = None) -> List[RiskEvent]:
        events = self.repo.list(RiskEvent, **({"risk_id": risk_id} if risk_id else {}))
        if unit_id:
            risk_ids = {r.id for r in self.list_risks(unit_id, include_children=True)}
            events = [e for e in events if e.risk_id in risk_ids]
        return sorted(events, key=lambda e: e.date, reverse=True)

    def update_risk_event(self, event_id: str, **changes: Any) -> RiskEvent:
        return self._update(RiskEvent, event_id, changes)

    def delete_risk_event(self, event_id: str) -> None:
        self._delete(RiskEvent, event_id)

    def create_control_event(self, control_id: str, date: str, **optional: Any) -> ControlEvent:
        """Optional: event_type, status, description."""
        return self._create(ControlEvent, control_id=control_id, date=date, **optional)

    def get_control_event(self, event_id: str) -> ControlEvent:
        return self._require(ControlEvent, event_id, "Control event")

    def list_control_events(self, control_id: Optional[str] = None, unit_id: Optional[str] = None,
                            status: Optional[str] = None) -> List[ControlEvent]:
        filters = {k: v for k, v in (("control_id", control_id), ("status", status)) if v}
        events = self.repo.list(ControlEvent, **filters)
        if unit_id:
            units = set(self._descendant_ids(unit_id))
            control_ids = {c.id for c in self.repo.list(Control) if c.business_unit_id in units}
            events = [e for e in events if e.control_id in control_ids]
        return sorted(events, key=lambda e: e.date, reverse=True)

    def update_control_event(self, event_id: str, **changes: Any) -> ControlEvent:
        """
        A recorded result (passed, failed, partial) is evidence: changing it needs a reason, and with
        segregation of duties someone other than who recorded it (see duties.py).
        """
        return self._update(ControlEvent, event_id, changes)

    def delete_control_event(self, event_id: str) -> None:
        self._delete(ControlEvent, event_id)

    # =====================================================================
    # Audit log
    # =====================================================================

    def list_audit(self, limit: int = 1000, entity_type: Optional[str] = None,
                   action: Optional[str] = None, entity_id: Optional[str] = None, user: Optional[str] = None,
                   since: Optional[str] = None, until: Optional[str] = None) -> List[AuditEntry]:
        """
        Newest first. With entity_id: the full history of one entity. `user`: part of the name is enough;
        `since` and `until`: days (UTC), both included.
        """
        for name, day in (("since", since), ("until", until)):
            if day:
                self._date(day, name)
        filters = {k: v for k, v in (("entity_type", entity_type), ("action", action),
                                     ("entity_id", entity_id)) if v}
        entries = sorted((e for e in self.repo.list(AuditEntry, **filters)
                          if (not user or user.strip().casefold() in e.user_id.casefold())
                          and (not since or e.timestamp[:10] >= since[:10])
                          and (not until or e.timestamp[:10] <= until[:10])), key=lambda a: a.seq, reverse=True)
        return entries[:max(1, min(limit, 10_000))]

    # =====================================================================
    # Overviews for dashboards
    # =====================================================================

    def control_test_counts(self) -> Dict[str, int]:
        """The implemented controls by their latest completed test."""
        tests = self.latest_control_tests()
        out = {"PASSED": 0, "PARTIAL": 0, "FAILED": 0, "NOT_TESTED": 0}
        for c in self.repo.list(Control):
            if c.implementation_status == "IMPLEMENTED":
                out[tests[c.id].status if c.id in tests else "NOT_TESTED"] += 1
        return out

    def control_effectiveness(self) -> Optional[float]:
        """
        0-100. Based on the latest completed test of each tested control
        (PASSED=1, PARTIAL=0.5, FAILED=0); if no control has been tested,
        on the average effectiveness_rating of implemented controls.
        None when there is nothing to base it on.
        """
        tests = self.latest_control_tests()
        if tests:
            return 100 * sum(CONTROL_TEST_SCORE[t.status] for t in tests.values()) / len(tests)
        ratings = [c.effectiveness_rating for c in self.repo.list(Control)
                   if c.implementation_status == "IMPLEMENTED" and c.effectiveness_rating]
        return 100 * sum(ratings) / (5 * len(ratings)) if ratings else None

    @staticmethod
    def _month_keys(months: int, today: Optional[date] = None) -> List[str]:
        today = today or datetime.now(timezone.utc).date()
        keys, y, m = [], today.year, today.month
        for _ in range(months):
            keys.append(f"{y:04d}-{m:02d}")
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        return list(reversed(keys))

    def dashboard_summary(self, months: int = 6) -> Dict[str, Any]:
        """Simulation-free figures for an overview page."""
        risks = self.repo.list(Risk)
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        controls = self.repo.list(Control)
        graph = self._graph()
        views = {r.id: self.risk_scores(r, graph) for r in risks}
        inherent_scores = [v["inherent"]["score"] for v in views.values()]
        residual_scores = [v["residual"]["score"] for v in views.values()]
        mitigated = {rid for c in controls for rid in c.risk_ids}

        severity = Counter(v["inherent"]["level"] for v in views.values())
        per_unit_count = Counter(r.business_unit_id for r in risks)
        per_unit_eal: Dict[str, float] = defaultdict(float)
        for r in risks:
            per_unit_eal[r.business_unit_id] += views[r.id]["residual"]["expected_annual_loss"]

        keys = self._month_keys(months)
        created = Counter((r.created_at or "")[:7] for r in risks)
        before_window = sum(n for k, n in created.items() if k and k < keys[0])
        cumulative, running = [], before_window
        for k in keys:
            running += created.get(k, 0)
            cumulative.append(running)
        prev = cumulative[-2] if len(cumulative) > 1 else 0
        trend_pct = (cumulative[-1] - prev) / prev * 100 if prev else 0.0

        effectiveness = self.control_effectiveness()
        return {
            "counts": {
                "business_units": len(units),
                "assets": len(self.repo.list(Asset)),
                "persons": len(self.repo.list(Person)),
                "risks": len(risks),
                "controls": len(controls),
                "controls_implemented": sum(1 for c in controls if c.implementation_status == "IMPLEMENTED"),
                "risks_with_controls": sum(1 for r in risks if r.id in mitigated),
                "risks_without_controls": sum(1 for r in risks if r.id not in mitigated),
                "high_priority_risks": sum(1 for s in inherent_scores if s >= 9),
                "open_risk_events": sum(1 for e in self.repo.list(RiskEvent) if e.status != "CLOSED"),
                "units_without_risk_owner": sum(1 for u in units.values() if not u.risk_owner_id),
            },
            "average_inherent_score": sum(inherent_scores) / len(inherent_scores) if risks else 0.0,
            "average_residual_score": sum(residual_scores) / len(residual_scores) if risks else 0.0,
            "control_effectiveness": effectiveness,
            "control_tests": self.control_test_counts(),
            "risks_by_category": dict(Counter(r.category or "uncategorised" for r in risks).most_common()),
            "risks_by_severity": [{"level": lvl, "count": severity.get(lvl, 0)}
                                  for lvl in reversed(risk_model.SEVERITY_LEVELS)],
            "risk_trend": [{"month": k, "new": created.get(k, 0), "total": t} for k, t in zip(keys, cumulative)],
            "risk_trend_pct": trend_pct,
            "top_units_by_risk_count": [
                {"id": uid, "name": units[uid].name if uid in units else None, "count": n}
                for uid, n in per_unit_count.most_common(5)
            ],
            "expected_annual_loss_total": sum(per_unit_eal.values()),
            "top_risks": [
                {"id": r.id, "name": r.name, "expected_annual_loss": views[r.id]["residual"]["expected_annual_loss"]}
                for r in sorted(risks, key=lambda r: views[r.id]["residual"]["expected_annual_loss"],
                                reverse=True)[:5]
            ],
            "expected_annual_loss_by_unit": [
                {"id": uid, "name": units[uid].name if uid in units else None, "expected_annual_loss": v}
                for uid, v in sorted(per_unit_eal.items(), key=lambda kv: kv[1], reverse=True)
            ],
        }

    def unit_risk_summary(self) -> List[Dict[str, Any]]:
        """Per business unit: risk count, average scores, high risks, EAL (own risks only)."""
        risks_by_unit: Dict[str, List[Risk]] = defaultdict(list)
        for r in self.repo.list(Risk):
            risks_by_unit[r.business_unit_id].append(r)
        out = []
        graph = self._graph()
        for u in self.list_business_units():
            scores = [self.risk_scores(r, graph) for r in risks_by_unit.get(u.id, [])]
            n = len(scores)
            out.append({
                "id": u.id, "number": u.number, "name": u.name, "code": u.code, "parent_id": u.parent_id,
                "organization_type": u.organization_type, "description": u.description,
                "risk_count": n,
                "average_inherent_score": sum(s["inherent"]["score"] for s in scores) / n if n else 0.0,
                "average_residual_score": sum(s["residual"]["score"] for s in scores) / n if n else 0.0,
                "high_risk_count": sum(1 for s in scores if s["inherent"]["score"] >= 9),
                "expected_annual_loss": sum(s["residual"]["expected_annual_loss"] for s in scores),
            })
        return out


# ---------------------------------------------------------------------------
# Write operations run in one storage transaction holding the write lock.
# The audit chain head is re-read under the lock, so several processes (API
# workers, GUI, CLI) on the same database append to one linear chain, and a
# failed operation leaves neither half-saved data nor a dangling audit entry.
# ---------------------------------------------------------------------------

WRITE_METHODS = (
    "create_business_unit", "update_business_unit", "delete_business_unit", "assign_risk_owner",
    "add_delegate", "remove_delegate", "create_asset", "update_asset", "delete_asset",
    "create_person", "update_person", "delete_person", "create_risk", "update_risk", "delete_risk",
    "update_assessment_method",
    "create_control", "update_control", "delete_control", "create_risk_event", "update_risk_event",
    "delete_risk_event", "create_control_event", "update_control_event", "delete_control_event",
    "reset_all", "as_one_change", "mark_dataset",
) + (RUN_WRITE_METHODS + TRANSFER_WRITE_METHODS
     + USER_WRITE_METHODS + ANCHOR_WRITE_METHODS + REPORTING_WRITE_METHODS + CLOSING_WRITE_METHODS
     + THIRD_PARTY_WRITE_METHODS
     + PORTFOLIO_WRITE_METHODS + INCIDENT_WRITE_METHODS
     + EVIDENCE_WRITE_METHODS + OBJECTIVE_WRITE_METHODS + THREAT_WRITE_METHODS
     + DECISION_WRITE_METHODS + INSURANCE_WRITE_METHODS + DRIVER_WRITE_METHODS
     + SCENARIO_WRITE_METHODS + KRI_WRITE_METHODS + REFERENCE_WRITE_METHODS
     + ORGANISATION_WRITE_METHODS + ACCOUNTABILITY_WRITE_METHODS + SANDBOX_WRITE_METHODS
     + SHEET_IMPORT_WRITE_METHODS + FRAMEWORK_WRITE_METHODS + ASSURANCE_WRITE_METHODS
     + ACCEPTANCE_WRITE_METHODS + DECISION_LOG_WRITE_METHODS + SHARED_WRITE_METHODS
     + REGISTER_WRITE_METHODS + CUSTOMER_ACCESS_WRITE_METHODS + EFFECTIVENESS_WRITE_METHODS)


# What needs more than the editor's role, as in the API: users, tokens and anchors, closing and reopening
# periods, releasing to customers, and replacing or removing everything. Storing an analysis only needs to see the data.
ADMIN_WRITES = frozenset(USER_WRITE_METHODS + ANCHOR_WRITE_METHODS + REPORTING_WRITE_METHODS + CLOSING_WRITE_METHODS
                         + CUSTOMER_ACCESS_ADMIN + ("reset_all", "mark_dataset", "rebuild_vulnerabilities"))
VIEWER_WRITES = frozenset(("_store_run", "record_analysis_request", "_record_register"))


def _role_for(method: str, args: tuple, kwargs: Dict[str, Any]) -> str:
    """The role a write needs when someone is signed in (ServiceCore.role)."""
    if method == "import_data":  # (data, replace=True): replacing deletes what is not in the file
        return "admin" if kwargs.get("replace", args[1] if len(args) > 1 else True) else "editor"
    return "admin" if method in ADMIN_WRITES else "viewer" if method in VIEWER_WRITES else "editor"


def _write(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if self.role is not None:
            self.need_role(_role_for(method.__name__, args, kwargs))
        if self._tx_depth:  # already inside a write (nested call)
            self._check_writable(method.__name__, nested=True)  # e.g. inside as_one_change
            return method(self, *args, **kwargs)
        self._check_writable(method.__name__)  # a sandbox: never some writes, and none once it is read-only
        with self.repo.transaction():
            self._tx_depth += 1
            self._head = None  # another process may have appended: re-read under the lock
            noted = self._settings_noted
            try:
                self._note_settings()
                return method(self, *args, **kwargs)
            except BaseException:
                self._settings_noted = noted
                self._head = None  # the transaction is rolled back, so is our view of the chain
                raise
            finally:
                self._tx_depth -= 1
    return wrapper


for _name in WRITE_METHODS:
    setattr(RiskService, _name, _write(getattr(RiskService, _name)))
