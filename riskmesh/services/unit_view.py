"""
The risks level by level through the organisation: for each unit its own and those of every unit below it, with the
expected loss before and after controls and how the controls that act on them stand. Only reads.

Expected losses add up from level to level, so they are given for every unit at once. A bad year does not: units
rarely have theirs in the same year, so the P90 and P99 of a unit are worked out for that unit alone (unit_bad_year)
and never added up. There is no score for the strength of the controls either: an average would hide the one that does
not work. Instead each control counts as one that works, works partly, does not work, or that nobody has shown to work.
"""

from collections import defaultdict
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from ..domain import analytic, heatmap
from ..domain.models import BusinessUnit, Control, ControlEvent, DriverEffect, Risk
from .control_assurance import EFFECTIVE, INEFFECTIVE, PARTLY, credit
from .core import ServiceCore

# how a control stands, worst first
FAILS, NOT_SHOWN, WORKS_PARTLY, WORKS = "fails", "not_shown", "partly", "works"
STANDING = (FAILS, NOT_SHOWN, WORKS_PARTLY, WORKS)
_FROM_STATE = {EFFECTIVE: WORKS, PARTLY: WORKS_PARTLY, INEFFECTIVE: FAILS}
_FROM_TEST = {"PASSED": WORKS, "PARTIAL": WORKS_PARTLY, "FAILED": FAILS}


def standing(control: Control, test: Optional[ControlEvent]) -> Dict[str, Any]:
    """AssuranceMesh's conclusion where there is one, else the latest test. `basis`: the state or the test's result."""
    if control.assurance:
        state = str(control.assurance["state"])
        return {"standing": _FROM_STATE.get(state, NOT_SHOWN), "basis": state, "why": list(control.assurance["why"]),
                "date": control.assurance.get("as_of")}
    if test is None:
        return {"standing": NOT_SHOWN, "basis": "NOT_TESTED", "why": [], "date": None}
    return {"standing": _FROM_TEST[test.status], "basis": test.status, "why": [], "date": test.date}


class UnitView(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _open_units(self) -> List[BusinessUnit]: ...
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def latest_control_tests(self) -> Dict[str, ControlEvent]: ...
        def unproven_effects(self, unit_id: Optional[str] = None, totals: bool = True) -> Dict[str, Any]: ...
        def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                       full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]: ...
        def simulation_report(self, n_trials: int = 50_000, seed: Optional[int] = 42, residual: bool = True,
                              unit_id: Optional[str] = None, engine: str = "analytic",
                              vary_drivers: bool = False) -> Dict[str, Any]: ...

    def risks_by_unit(self) -> Dict[str, Any]:
        """
        {"units", "risks", "controls"}. `units`: a row per open unit by id, and one under None for the whole
        organisation, each with `children` (ids, largest expected loss first), `below` (its own id and those under it), `own_risks`, `risks` (with
        those below), `loss_before`, `loss_after`, `own_loss` (after controls), `controls` (how many of each standing),
        `risk_ids` and `control_ids`. `risks` and `controls`: what those ids are. The losses are the expected loss a
        year, less what a customer's yearly penalty cap takes off where the risks together reach it.
        """
        units = {u.id: u for u in self._open_units()}
        risks = {r.id: r for r in self.repo.list(Risk)}
        engine = self.engine_risks(list(risks.values())) if risks else {}
        before, after = ({p["id"]: float(p["expected_annual_loss"]) for p in heatmap.build(engine, residual)["points"]}
                         for residual in (False, True))
        controls, acting = self._acting_controls(risks)
        capped = any(i.get("annual_cap") is not None for i in analytic.term_index(engine, True)[1].values())

        def loss(ids: List[str], residual: bool) -> float:
            total = sum((after if residual else before)[i] for i in ids)
            if capped:
                total -= sum(c["reduction"] for c in analytic.annual_caps({i: engine[i] for i in ids}, residual))
            return total

        own: Dict[Optional[str], List[str]] = defaultdict(list)
        for r in risks.values():
            own[r.business_unit_id if r.business_unit_id in units else None].append(r.id)
        children: Dict[Optional[str], List[str]] = defaultdict(list)
        for u in units.values():
            children[u.parent_id if u.parent_id in units else None].append(u.id)

        rows: Dict[Optional[str], Dict[str, Any]] = {}
        order: List[Optional[str]] = [None]
        for uid in order:                # grows while it is walked: a unit always before those under it
            order.extend(children[uid])
        for uid in reversed(order):
            below = [rows[c] for c in children[uid]]
            ids = own[uid] + [i for row in below for i in row["risk_ids"]]
            acts: Set[str] = {c for i in ids for c in acting.get(i, ())}
            count = dict.fromkeys(STANDING, 0)
            for c in acts:
                count[controls[c]["standing"]] += 1
            unit = units.get(uid or "")
            rows[uid] = {
                "id": uid, "name": unit.name if unit else "All organisations", "number": unit.number if unit else None,
                "parent_id": unit.parent_id if unit and unit.parent_id in units else None,
                "organization_type": unit.organization_type if unit else None,
                "own_risks": len(own[uid]), "risks": len(ids), "risk_ids": ids,
                "below": [*([uid] if uid else []), *(b for row in below for b in row["below"])],
                "loss_before": loss(ids, False), "loss_after": loss(ids, True), "own_loss": loss(own[uid], True),
                "controls": count, "control_ids": sorted(acts, key=lambda c: controls[c]["name"].lower()),
                "without_controls": sum(1 for i in ids if not acting.get(i))}
            rows[uid]["children"] = sorted(children[uid], key=lambda c: (-rows[c]["loss_after"], rows[c]["name"].lower()))
        return {"units": rows, "controls": controls,
                "risks": {i: {"id": i, "name": r.name, "category": r.category, "business_unit_id": r.business_unit_id,
                              "loss_before": before[i], "loss_after": after[i], "control_ids": sorted(acting.get(i, ()))}
                          for i, r in risks.items()}}

    def _acting_controls(self, risks: Dict[str, Risk]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Set[str]]]:
        """The implemented controls and how they stand, and per risk those that act on it: directly, or by a driver."""
        tests = self.latest_control_tests()
        driven: Dict[str, Set[str]] = defaultdict(set)
        for e in self.repo.list(DriverEffect):
            driven[e.driver_id].add(e.risk_id)
        controls: Dict[str, Dict[str, Any]] = {}
        acting: Dict[str, Set[str]] = defaultdict(set)
        for c in self.repo.list(Control):
            if c.implementation_status != "IMPLEMENTED":
                continue
            on = {r for r in [*c.risk_ids, *driven.get(c.driver_id or "", ())] if r in risks}
            controls[c.id] = {"id": c.id, "name": c.name, "risk_ids": sorted(on), "counts": bool(credit(c)),
                              **standing(c, tests.get(c.id))}
            for r in on:
                acting[r].add(c.id)
        return controls, acting

    def unit_bad_year(self, unit_id: Optional[str] = None, full: Optional[bool] = None) -> Dict[str, Any]:
        """
        The yearly loss of a unit and those below it (None: all) before and after controls: mean, P50, P90 and P99 of
        the risks together, which is less than the units' own figures added up. `limits`: the loss limits set on this
        very unit, against the figures after controls. `if_they_work`: how much lower the expected loss would be if
        the controls that AssuranceMesh does not conclude to work did, None when there are none. `note`: what the
        calculation leaves out.
        """
        if not self._scoped_risks(unit_id):
            return {"before": None, "after": None, "limits": [], "if_they_work": None, "note": None}
        engine, note, vary = self.engine_for("interactive", unit_id, full)
        out: Dict[str, Any] = {"note": note}
        for key, residual in (("before", False), ("after", True)):
            report = self.simulation_report(residual=residual, unit_id=unit_id, engine=engine, vary_drivers=vary)
            out[key] = {k: float(report["total"][k]) for k in ("mean", "p50", "p90", "p99")}
        out["limits"] = [{"name": a["name"], "breached": a["breached"], "points": a["points"]}
                         for a in report.get("appetite") or [] if a["business_unit_id"] == unit_id]
        works = self.unproven_effects(unit_id, totals=False)["if_they_work"]
        out["if_they_work"] = works["lower"] if works else None
        return out
