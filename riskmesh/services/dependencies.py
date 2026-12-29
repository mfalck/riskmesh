"""
What an item is linked to, directly and through others: a control's risks and the services and customers
behind them, a supplier's services, a customer's suppliers and the open findings on them.

Every link comes from a relation that is already registered, and has one direction: from what can fail or
tell us something, to what it touches. `affects` follows the links onwards, `behind` follows them back. The
two are never mixed, or everything would be linked to everything through a shared service. Relations that say
who or where (owner, business unit) are not dependencies, see NOT_LINKS.

A link says that two items are connected, not that one causes the other or how likely that is. No figure
depends on any of this.
"""

from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple, Type

from ..domain.errors import NotFoundError, ValidationError
from ..domain.models import (
    Appetite,
    ApplicabilityDecision,
    Asset,
    AssuranceReport,
    BusinessUnit,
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
    OrgNode,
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
    nested_ids,
)
from .core import ServiceCore

# (the type that holds the relation, field): (whether the link runs from the holder to what the field names,
# the words between them in the link's direction)
LINKS: Dict[Tuple[Type[Entity], str], Tuple[bool, str]] = {
    (Control, "risk_ids"): (True, "reduces"),
    (Control, "driver_id"): (True, "improves"),
    (Kri, "driver_id"): (True, "measures"),
    (Risk, "asset_ids"): (True, "can hit"),
    (Risk, "service_ids"): (True, "can disrupt"),
    (Risk, "objective_ids"): (True, "threatens"),
    (Risk, "supplier_ids"): (False, "is a source of"),
    (Risk, "threat_ids"): (False, "is a threat in"),
    (Risk, "weakness_ids"): (False, "is a weakness in"),
    (Threat, "actor_ids"): (False, "can carry out"),
    (Weakness, "asset_ids"): (True, "is found in"),
    (Supplier, "subcontractor_ids"): (False, "is a subcontractor of"),
    (Service, "asset_ids"): (False, "runs"),
    (Service, "supplier_ids"): (False, "supplies"),
    (Customer, "service_ids"): (False, "is used by"),
    (Objective, "service_ids"): (False, "delivers"),
    (Incident, "service_ids"): (True, "hit"),
    (Incident, "supplier_ids"): (True, "started at"),
    (Incident, "risk_id"): (True, "is an event of"),
    (RiskEvent, "risk_id"): (True, "is an event of"),
    (Finding, "control_id"): (True, "is about"),
    (Finding, "supplier_id"): (True, "is about"),
    (Finding, "service_id"): (True, "is about"),
    (Finding, "customer_id"): (True, "was reported to"),
    (AssuranceReport, "supplier_id"): (True, "is about"),
    (AssuranceReport, "service_ids"): (True, "covers"),
    (AssuranceReport, "cuecs"): (False, "is expected by"),     # our control, which the supplier's report counts on
    (InsurancePolicy, "risk_ids"): (True, "covers"),
    (RiskAcceptance, "risk_id"): (True, "accepts"),
    (Decision, "risk_ids"): (True, "is a decision about"),
    (Decision, "control_ids"): (True, "is carried out by"),
    (Decision, "supplier_ids"): (True, "is a decision about"),
    (Decision, "objective_ids"): (True, "is taken for"),
    (Decision, "kri_ids"): (True, "is watched by"),
}
DRIVES = "drives"      # a DriverEffect joins a driver and a risk: it is a link, not an item

# Relations that are deliberately no dependency: owners and other people, places in the organisation, archived
# files, what is only a setting or a figure, and what another relation already says. tests/test_dependencies.py
# fails when a new relation is in neither table.
NOT_LINKS: Set[Tuple[Type[Entity], str]] = {
    (BusinessUnit, "parent_id"), (BusinessUnit, "risk_owner_id"), (BusinessUnit, "delegate_ids"),
    (BusinessUnit, "dimension_node_ids"), (OrgNode, "dimension_id"), (OrgNode, "parent_id"), (OrgNode, "owner_id"),
    (Asset, "business_unit_id"), (Risk, "business_unit_id"), (Risk, "owner_id"), (Risk, "dimension_node_ids"),
    (Risk, "structure_owner_ids"), (Risk, "non_monetary"), (Control, "business_unit_id"), (Control, "owner_id"),
    (ApplicabilityDecision, "decided_by_id"), (ApplicabilityDecision, "risk_ids"), (InsurancePolicy, "owner_id"),
    (RiskAcceptance, "accepted_by_id"), (RiskAcceptance, "customer_id"), (Supplier, "owner_id"),
    (Service, "business_unit_id"), (Service, "owner_id"), (Customer, "account_owner_id"), (Driver, "owner_id"),
    (Service, "redundant_supplier_ids"), (Service, "redundancy_groups"),    # read by _firm
    (DriverEffect, "driver_id"), (DriverEffect, "risk_id"),                 # DRIVES
    (ControlEvent, "control_id"),                                           # shown on the control, see _attention
    (Scenario, "outage_supplier_id"), (Scenario, "outage_service_id"),
    (Correlation, "risk_a_id"), (Correlation, "risk_b_id"), (Appetite, "business_unit_id"), (Appetite, "owner_id"),
    (Incident, "owner_id"), (Objective, "business_unit_id"), (Objective, "owner_id"),
    (Observation, "business_unit_id"), (Observation, "supplier_id"), (Observation, "risk_id"),
    (Finding, "business_unit_id"), (Finding, "owner_id"), (Finding, "import_file_id"),
    (Finding, "test_id"),                                                   # the test is shown on the control
    (AssuranceReport, "subservice_supplier_ids"), (AssuranceReport, "import_file_id"),
    (Kri, "business_unit_id"), (Kri, "owner_id"), (KriReading, "kri_id"),
    (Weakness, "business_unit_id"), (Weakness, "owner_id"),
    (Decision, "business_unit_id"), (Decision, "owner_id"), (Decision, "decided_by_id"), (Decision, "replaces_id"),
    (Decision, "figures"),
    (SharedWeakness, "control_ids"), (SharedWeakness, "supplier_id"),       # shown with the correlations
}

# the types that are items, in the order they are listed
ITEM_TYPES: Tuple[Type[Entity], ...] = (
    Control, Supplier, Service, Customer, Risk, Objective, Asset, Finding, Incident, AssuranceReport, Threat,
    Weakness, ThreatActor, Driver, Kri, RiskEvent, RiskAcceptance, InsurancePolicy, Decision)
ITEM_KINDS = tuple(t.kind for t in ITEM_TYPES)

OPEN_FINDING = ("OPEN", "IN_PROGRESS")
SERIOUS = ("CRITICAL", "HIGH")
FAILED = ("TEST_FAILED", "SERIOUS_FINDING", "REPORT_OPINION")      # what puts an item on the list of troubles

NOTE = "A link says that two items are connected, not that one causes the other."


class _Index:
    """The items and the links between them, as they are now."""

    def __init__(self) -> None:
        self.items: Dict[str, Entity] = {}
        self.onward: Dict[str, Dict[str, str]] = defaultdict(dict)      # id -> {id it touches: the words}
        self.back: Dict[str, Dict[str, str]] = defaultdict(dict)
        self.attention: Dict[str, List[str]] = defaultdict(list)

    def link(self, source: Optional[str], target: Optional[str], words: str) -> None:
        if source and target and source in self.items and target in self.items:
            self.onward[source].setdefault(target, words)
            self.back[target].setdefault(source, words)

    def name(self, item_id: str) -> str:
        e: Any = self.items[item_id]
        if isinstance(e, RiskAcceptance):
            return f"{e.accepted_by}, {e.accepted_on}"
        return str(getattr(e, "name", None) or getattr(e, "title", None) or item_id)


class Dependencies(ServiceCore):
    """Mixin for RiskService (uses repo, _graph, risk_scores). Reads only."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _graph(self) -> Dict[str, Any]: ...
        def _saved_by(self, supplier_ids: Iterable[str], g: Dict[str, Any]) -> List[str]: ...
        def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        def latest_control_tests(self) -> Dict[str, ControlEvent]: ...

    # -- the links -------------------------------------------------------------------------------

    def _dependency_index(self) -> _Index:
        index = _Index()
        for cls in ITEM_TYPES:
            for e in self.repo.list(cls):
                index.items[e.id] = e
        for e in list(index.items.values()):
            for (cls, name), (onward, words) in LINKS.items():
                if not isinstance(e, cls):
                    continue
                value = getattr(e, name)
                if name == "cuecs":
                    value = nested_ids(value, "control_ids")
                for other in value if isinstance(value, list) else [value]:
                    if onward:
                        index.link(e.id, other, words)
                    else:
                        index.link(other, e.id, words)
        for effect in self.repo.list(DriverEffect):
            index.link(effect.driver_id, effect.risk_id, DRIVES)
        self._attention(index)
        return index

    def _attention(self, index: _Index) -> None:
        """What is known to be wrong with an item, as codes."""
        tests = self.latest_control_tests()
        latest: Dict[str, AssuranceReport] = {}
        for e in index.items.values():
            if isinstance(e, Control):
                if e.implementation_status != "IMPLEMENTED":
                    index.attention[e.id].append("NOT_IMPLEMENTED")
                test = tests.get(e.id)
                if test is not None and test.status in ("FAILED", "PARTIAL"):
                    index.attention[e.id].append(f"TEST_{test.status}")
            elif isinstance(e, Finding) and e.status in OPEN_FINDING:
                index.attention[e.id].append("OPEN")
                if e.severity in SERIOUS:
                    for about in (e.control_id, e.supplier_id):
                        if about and about in index.items and "SERIOUS_FINDING" not in index.attention[about]:
                            index.attention[about].append("SERIOUS_FINDING")
            elif isinstance(e, Incident) and e.status in ("OPEN", "CONTAINED"):
                index.attention[e.id].append("OPEN")
            elif isinstance(e, AssuranceReport) and e.status != "draft":
                if e.opinion and e.opinion != "unqualified":
                    index.attention[e.id].append("REPORT_OPINION")
                current = latest.get(e.supplier_id)
                if current is None or self._report_age(e) > self._report_age(current):
                    latest[e.supplier_id] = e
        for supplier_id, report in latest.items():      # an earlier report's opinion no longer counts
            if "REPORT_OPINION" in index.attention[report.id]:
                index.attention[supplier_id].append("REPORT_OPINION")

    @staticmethod
    def _report_age(r: AssuranceReport) -> Tuple[str, str]:
        return (r.period_end or r.issued_on or "", r.issued_on or "")

    # -- walking them ----------------------------------------------------------------------------

    @staticmethod
    def _walk(index: _Index, start: str, links: Dict[str, Dict[str, str]]) -> Dict[str, List[str]]:
        """Every item reached from start with the ids on a shortest way to it (start first), nearest first."""
        ways: Dict[str, List[str]] = {start: [start]}
        queue = deque([start])
        while queue:
            at = queue.popleft()
            for other in sorted(links.get(at, ()), key=lambda i: (index.name(i).lower(), i)):
                if other not in ways:
                    ways[other] = [*ways[at], other]
                    queue.append(other)
        del ways[start]
        return ways

    def _firm(self, index: _Index, start: str, g: Dict[str, Any]) -> Set[str]:
        """
        What start touches by a way that no backup supplier covers. What fails is the first supplier on the
        way (and all who use it), or every supplier an incident names: suppliers that back each other up do
        not when they all use the one that fails, or are all down.
        """
        first = index.items[start]
        down: FrozenSet[str] = frozenset(first.supplier_ids) if isinstance(first, Incident) else frozenset()
        saved: Dict[FrozenSet[str], Set[str]] = {}
        seen = {(start, down)}
        queue = deque(seen)
        while queue:
            at, down = queue.popleft()
            supplier = isinstance(index.items[at], Supplier)
            if supplier and not down:
                down = frozenset([at])
            if supplier and down not in saved:
                saved[down] = set(self._saved_by(down, g))
            for other in index.onward.get(at, ()):
                if supplier and other in saved[down]:
                    continue
                if (other, down) not in seen:
                    seen.add((other, down))
                    queue.append((other, down))
        return {i for i, _ in seen}

    @staticmethod
    def _may_be_backed_up(index: _Index, way: List[str]) -> bool:
        """Whether the way goes from a supplier to a service that has backups at all."""
        for a, b in zip(way, way[1:]):
            service = index.items[b]
            if isinstance(index.items[a], Supplier) and isinstance(service, Service) \
                    and (service.redundant_supplier_ids or service.redundancy_groups):
                return True
        return False

    def _dependency_row(self, index: _Index, item_id: str, way: List[str], backed_up: bool,
                        g: Dict[str, Any]) -> Dict[str, Any]:
        """One linked item; `way` runs in the links' direction."""
        e = index.items[item_id]
        steps = [{"from": index.name(a), "from_id": a, "words": index.onward[a][b], "to": index.name(b), "to_id": b}
                 for a, b in zip(way, way[1:])]
        return {"id": item_id, "kind": e.kind, "name": index.name(item_id), "distance": len(steps),
                "direct": len(steps) == 1, "path": steps, "backed_up": backed_up,
                "attention": list(index.attention.get(item_id, ())),
                "expected_annual_loss": self._loss(e, g) if isinstance(e, Risk) else None}

    def _loss(self, risk: Risk, g: Dict[str, Any]) -> float:
        return float(self.risk_scores(risk, g)["residual"]["expected_annual_loss"] or 0.0)

    # -- the questions ---------------------------------------------------------------------------

    def dependency_items(self, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        """The items one can ask about: id, kind and name."""
        if kind is not None and kind not in ITEM_KINDS:
            raise ValidationError(f"Unknown kind '{kind}'. Use one of: {', '.join(ITEM_KINDS)}.")
        index = _Index()
        out: List[Dict[str, Any]] = []
        for cls in ITEM_TYPES:
            if kind in (None, cls.kind):
                found = self.repo.list(cls)
                index.items.update({e.id: e for e in found})
                out += sorted(({"id": e.id, "kind": e.kind, "name": index.name(e.id)} for e in found),
                              key=lambda r: (r["name"].lower(), r["id"]))
        return out

    def dependencies(self, item_id: str, max_distance: Optional[int] = None) -> Dict[str, Any]:
        """
        What an item touches (`affects`) and what stands behind it (`behind`), nearest first. Each row has its
        distance (1 = direct) and a shortest path, read in the links' direction, and `backed_up` when every
        way from the one to the other goes through a supplier the service has a working backup for.
        """
        if max_distance is not None and max_distance < 1:
            raise ValidationError("The distance is at least 1.")
        index = self._dependency_index()
        if item_id not in index.items:
            raise NotFoundError(f"No item with id '{item_id}' to follow links from.")
        g = self._graph()
        firm = self._firm(index, item_id, g)
        affects = [self._dependency_row(index, i, way, i not in firm, g)
                   for i, way in self._walk(index, item_id, index.onward).items()
                   if max_distance is None or len(way) - 1 <= max_distance]
        behind = []
        for i, way in self._walk(index, item_id, index.back).items():
            if max_distance is None or len(way) - 1 <= max_distance:
                way = way[::-1]
                backed_up = self._may_be_backed_up(index, way) and item_id not in self._firm(index, i, g)
                behind.append(self._dependency_row(index, i, way, backed_up, g))
        e = index.items[item_id]
        return {"item": {"id": item_id, "kind": e.kind, "name": index.name(item_id),
                         "attention": list(index.attention.get(item_id, ())),
                         "expected_annual_loss": self._loss(e, g) if isinstance(e, Risk) else None},
                "affects": self._in_order(affects), "behind": self._in_order(behind), "note": NOTE}

    @staticmethod
    def _in_order(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return sorted(rows, key=lambda r: (r["distance"], ITEM_KINDS.index(r["kind"]),
                                           -(r["expected_annual_loss"] or 0.0), r["name"].lower(), r["id"]))

    def dependency_troubles(self) -> Dict[str, Any]:
        """
        The controls and suppliers known to have failed at something (the latest test failed, an open finding
        that is high or critical, a latest assurance report without a clean opinion) with what each touches;
        and the risks that no implemented control reduces. The loss is that of the risks linked to the item, as
        estimated: not what the failure costs.
        """
        index = self._dependency_index()
        g = self._graph()
        losses = {i: self._loss(e, g) for i, e in index.items.items() if isinstance(e, Risk)}
        troubles: List[Dict[str, Any]] = []
        for i, e in index.items.items():
            why = [c for c in index.attention.get(i, ()) if c in FAILED]
            if not why or not isinstance(e, (Control, Supplier)):
                continue
            if isinstance(e, Control) and e.implementation_status == "RETIRED":
                continue
            reached = self._firm(index, i, g) - {i}
            risks, services, customers = ([x for x in reached if isinstance(index.items[x], cls)]
                                          for cls in (Risk, Service, Customer))
            troubles.append({"id": i, "kind": e.kind, "name": index.name(i), "attention": why,
                             "risks": len(risks), "services": len(services), "customers": len(customers),
                             "expected_annual_loss": sum(losses[x] for x in risks)})
        troubles.sort(key=lambda r: (-r["expected_annual_loss"], -r["customers"], r["name"].lower()))
        reduced = {r for e in index.items.values() if isinstance(e, Control)
                   and e.implementation_status == "IMPLEMENTED" for r in e.risk_ids}
        bare: List[Dict[str, Any]] = [{"id": i, "name": index.name(i), "expected_annual_loss": loss}
                for i, loss in losses.items() if i not in reduced]
        return {"troubles": troubles, "note": NOTE,
                "risks_without_control": sorted(bare, key=lambda r: (-r["expected_annual_loss"], r["name"].lower()))}
