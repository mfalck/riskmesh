"""
Shared weaknesses between controls (domain/shared.py): which controls tend to fail together, to what degree and
why. Stated by a person; the degree is a judgement. The estimates in the register stay as they are: what the
controls share is put on where the risks enter the calculations, so it is gone again when it is deleted.
"""

import math
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from ..domain import analytic, risk_model
from ..domain import common_failure as cf
from ..domain import shared as sh
from ..domain.calibration import same_spec
from ..domain.consequences import Severity
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import Control, Driver, Risk, SharedWeakness, Supplier
from .control_assurance import credit
from .core import ServiceCore
from .decisions import _already_in

NOTE = ("The degree is a judgement, not a measurement: 0 is controls that fail independently, 1 is controls that "
        "always fail together, so that only the strongest counts.")


FAILURE_NOTE = ("In a year it happens, none of these controls helps on any risk, for the whole year. The estimates after "
                "controls are taken to be for a year when the controls work, so the failures come on top. A control's failure "
                "rate and a loss fitted to what happened may hold some of it already; what a control does through a driver is "
                "not included.")


class SharedWeaknesses(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _graph(self) -> Dict[str, Any]: ...
        def engine_risk(self, risk: Risk, g: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        @staticmethod
        def _effect(c: Control) -> Tuple[float, float]: ...
        @staticmethod
        def _has_direct(c: Control) -> bool: ...
        def _counts_in(self, c: Control, drivers: Dict[str, Driver], uncounted: Set[Tuple[str, str]]
                       ) -> Tuple[List[str], Optional[str]]: ...
        def uncounted_controls(self) -> List[Dict[str, Any]]: ...
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def _open_units(self) -> List[Any]: ...
        def correlation_pairs(self, risk_ids: Any = None) -> List[Tuple[str, str, float]]: ...
        def _remembered(self, kind: str, params: Dict[str, Any], unit_id: Optional[str], calculate: Any) -> Any: ...
        def _totals_alike(self, cases: Any, units: Dict[str, Dict[str, Any]], residual: bool, n_trials: int, seed: int
                          ) -> Tuple[List[Dict[str, float]], str]: ...

    def _validate_shared(self, e: Any) -> bool:
        if not isinstance(e, SharedWeakness):
            return False
        self._name(e, "Shared weakness")
        e.control_ids = list(dict.fromkeys(e.control_ids or []))
        if e.chance is not None:
            if isinstance(e.chance, bool) or not isinstance(e.chance, (int, float)) or not 0 < e.chance < 1:
                raise ValidationError("chance must be above 0 and below 1 (0.05: about one year in 20).")
            e.chance = float(e.chance)
        degree = e.degree if not isinstance(e.degree, bool) and isinstance(e.degree, (int, float)) else -1
        if not (0 < degree <= 1 or (degree == 0 and e.chance is not None)):
            raise ValidationError("degree must be above 0 and at most 1 (1: the controls always fail together).")
        e.reason = str(e.reason or "").strip()
        if not e.reason:
            raise ValidationError("Say why the controls share a weakness, e.g. that the same supplier operates both.")
        return True

    def _check_shared(self, e: SharedWeakness) -> None:
        """What needs the other data. A deleted control may leave a group with one, which then does nothing."""
        ids = set(e.control_ids or [])
        if len(ids) < 2 and (not ids or e.chance is None):
            raise ValidationError("A shared weakness needs at least two controls, or one and the chance that it fails "
                                  "in a year.")
        for other in self.repo.list(SharedWeakness):
            both = ids & set(other.control_ids)
            if other.id != e.id and both:
                c = self.repo.get(Control, sorted(both)[0])
                raise ConflictError(f"'{c.name if c else sorted(both)[0]}' is already in the shared weakness "
                                    f"'{other.name}'. A control can be in one: add the controls to that one instead.")

    def create_shared_weakness(self, name: str, control_ids: Sequence[str], degree: float, reason: str,
                               **optional: Any) -> SharedWeakness:
        given = {"name": name, "control_ids": list(control_ids), "degree": degree, "reason": reason, **optional}
        self._check_shared(SharedWeakness(**{k: v for k, v in given.items() if k in SharedWeakness.__dataclass_fields__}))
        return self._create(SharedWeakness, **given)

    def get_shared_weakness(self, weakness_id: str) -> SharedWeakness:
        return self._require(SharedWeakness, weakness_id, "Shared weakness")

    def list_shared_weaknesses(self) -> List[SharedWeakness]:
        return sorted(self.repo.list(SharedWeakness), key=lambda w: w.name.lower())

    def update_shared_weakness(self, weakness_id: str, **changes: Any) -> SharedWeakness:
        current = self.get_shared_weakness(weakness_id)
        self._check_shared(SharedWeakness.from_dict({**current.to_dict(), **changes}))
        return self._update(SharedWeakness, weakness_id, changes)

    def delete_shared_weakness(self, weakness_id: str) -> None:
        self._delete(SharedWeakness, weakness_id)

    # -- what the calculations use -------------------------------------------------------------------

    def _shared_links(self, leave_out: FrozenSet[str] = frozenset(), degree: Optional[float] = None
                      ) -> Dict[str, Dict[str, Any]]:
        """
        risk id -> what its controls share (domain/shared.py), only for risks where two or more of a group's
        controls act. `leave_out`: weaknesses not counted; `degree`: another degree for all (to compare).
        """
        groups = [w for w in sorted(self.repo.list(SharedWeakness), key=lambda w: w.id) if w.id not in leave_out]
        if not groups:
            return {}
        controls = {c.id: c for c in self.repo.list(Control)
                    if c.implementation_status != "RETIRED" and credit(c) and self._has_direct(c)}
        out: Dict[str, Dict[str, Any]] = {}
        taken: set = set()     # imported data could name a control twice: the first one counts
        for w in groups:
            mine = [controls[i] for i in w.control_ids if i in controls and i not in taken]
            taken.update(w.control_ids)
            on = defaultdict(list)
            for c in mine:
                for rid in c.risk_ids:
                    on[rid].append(c)
            for rid, acting in on.items():
                if len(acting) < 2:
                    continue
                s = out.setdefault(rid, {"groups": [], "effects": {}, "on": {}, "present": []})
                s["groups"].append({"id": w.id, "degree": float(w.degree if degree is None else degree),
                                    "controls": sorted(c.id for c in acting)})
                for c in acting:
                    s["effects"][c.id] = list(self._effect(c))
                    s["on"][c.id] = list(c.event_ids)
                    if c.implementation_status == "IMPLEMENTED":
                        s["present"].append(c.id)
        for s in out.values():
            s["present"].sort()
        return out

    def _failure_links(self, leave_out: FrozenSet[str] = frozenset()) -> Dict[str, Dict[str, Any]]:
        """risk id -> the years when its controls fail together (domain/common_failure.py), for weaknesses with a chance."""
        weaknesses = [w for w in sorted(self.repo.list(SharedWeakness), key=lambda w: w.id)
                      if w.chance and w.id not in leave_out]
        if not weaknesses:
            return {}
        controls = {c.id: c for c in self.repo.list(Control)
                    if c.implementation_status != "RETIRED" and credit(c) and self._has_direct(c)}
        uncounted = {(r["risk_id"], c["id"]) for r in self.uncounted_controls() if not r["said"] for c in r["controls"]}
        risks = {r.id: r for r in self.repo.list(Risk)}
        out: Dict[str, Dict[str, Any]] = {}
        taken: set = set()
        for w in weaknesses:
            mine = [controls[i] for i in w.control_ids if i in controls and i not in taken]
            taken.update(w.control_ids)
            groups: Dict[str, Dict[str, Any]] = {}
            for c in mine:
                in_figures = self._counts_in(c, {}, uncounted)[0] if c.implementation_status == "IMPLEMENTED" else []
                how = {"effect": list(self._effect(c)), "failure_rate": c.failure_rate or 0.0,
                       "events": list((c.built_in or {}).get("event_ids") or c.event_ids)}
                for rid in dict.fromkeys([*c.risk_ids, *in_figures]):
                    if rid not in risks:
                        continue
                    g = groups.setdefault(rid, {"id": w.id, "chance": w.chance, "controls": {}, "present": []})
                    g["controls"][c.id] = how
                    if rid in in_figures:
                        g["present"] = sorted([*g["present"], c.id])
            for rid, g in groups.items():
                out.setdefault(rid, {"groups": [], "bounded": not risks[rid].estimates_after_controls})["groups"].append(g)
        already = _already_in(list(controls.values()))
        for rid, x in out.items():     # the estimate before controls has these in it too: it is no upper limit
            if already.get(rid, set()) & {c for g in x["groups"] for c in g["present"]}:
                x["bounded"] = False
        return out

    def _built_into(self, risk: Risk) -> FrozenSet[str]:
        """The implemented controls whose effects the risk's figures after controls are built from."""
        with_method = bool(risk.method and risk.method != "quantitative")
        out = set()
        for c in self.repo.list(Control):
            if c.implementation_status != "IMPLEMENTED":
                continue
            if with_method:
                a = (risk.method_adjustments or {}).get(c.id)
                if a and not a.get("included"):
                    out.add(c.id)
            elif risk.id in ((c.built_in or {}).get("risk_ids") or []):
                out.add(c.id)
        return frozenset(out)

    @staticmethod
    def _from_data(risk: Risk) -> List[str]:
        """The figures after controls that come from what happened: they already hold what the controls share."""
        kept = (risk.calibration_review or {}).get("priors") or {}
        d = risk.to_dict()
        return [what for what, f in (("frequency", "residual_frequency"), ("loss", "residual_impact"))
                if f in kept and same_spec(kept[f].get("applied"), d.get(f))]

    def _apply_shared(self, d: Dict[str, Any], risk: Risk, shared: Dict[str, Any]) -> Dict[str, Any]:
        """
        The engine risk with what its controls share. An estimate after controls that a person made with the
        controls in mind is left as it is; only the effects RiskMesh built in are combined anew.
        """
        d = {**d, "shared": shared}
        counted = self._built_into(risk) & set(shared["present"])
        return sh.moved(d, set(), set(counted), self._from_data(risk)) if len(counted) > 1 else d

    def _shared_counted(self, risks: Sequence[Risk]) -> int:
        """How many shared weaknesses change the figures after controls of these risks."""
        links = self._shared_links()
        return len({g["id"] for r in risks if r.id in links for built in [self._built_into(r)]
                    for g in links[r.id]["groups"] if len(set(g["controls"]) & built) > 1})

    # -- the figures with and without it ---------------------------------------------------------------

    def _with_links(self, links: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        g = {**self._graph(), "shared_links": links}
        return {r.id: self.engine_risk(r, g) for r in self.repo.list(Risk)}

    def shared_weakness_report(self) -> Dict[str, Any]:
        """
        Each shared weakness with the controls it joins, whether each is counted, and per risk the expected loss a
        year as stated, with independent controls, and if they always failed together. And the total's mean, P90
        and P99 the same three ways (risks added up as independent). Only reads.
        """
        def loss(r: Dict[str, Any]) -> float:
            freq = r.get("residual_frequency") or r["frequency"]
            return risk_model.expected_annual_loss(freq, Severity.from_risk(r, True))

        def total(state: Dict[str, Dict[str, Any]]) -> Dict[str, float]:
            dist = analytic.aggregate([analytic._specs(r, True) for r in state.values()])
            return {"mean": sum(loss(r) for r in state.values()), "p90": dist.quantile(0.9), "p99": dist.quantile(0.99)}
        weaknesses = self.list_shared_weaknesses()
        risks = {r.id: r for r in self.repo.list(Risk)}
        controls = {c.id: c for c in self.repo.list(Control)}
        if not weaknesses or not risks:
            return {"weaknesses": [self._shared_row(w, controls, risks, {}, {}, {}, {}) for w in weaknesses],
                    "total": None, "note": NOTE}
        links = self._shared_links()
        stated, apart, together = (self._with_links(x) for x in (links, {}, self._shared_links(degree=1.0)))
        losses = [{rid: loss(state[rid]) for rid in links} for state in (stated, apart, together)]
        return {"weaknesses": [self._shared_row(w, controls, risks, links, *losses) for w in weaknesses],
                "total": {"stated": total(stated), "independent": total(apart), "together": total(together)},
                "note": NOTE}

    def common_failure_report(self, n_trials: int = 100_000, seed: int = 42) -> Dict[str, Any]:
        """
        For each weakness with a chance: the risks it hits with their loss in an ordinary year and in a year it
        happens, and the total's mean, P90 and P99 with that failure only (`with_only`), drivers and correlations
        included. `all`: without any of them and with all. Remembered while the data is unchanged; nothing is stored.
        """
        if not 1_000 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 1,000 and 1,000,000.")
        return self._remembered("common failures", {"n_trials": n_trials, "seed": seed}, None,
                                lambda: self._common_failures(n_trials, seed))

    def _common_failures(self, n_trials: int, seed: int) -> Dict[str, Any]:
        weaknesses = [w for w in self.list_shared_weaknesses() if w.chance]
        risks = self._scoped_risks(None)
        out: Dict[str, Any] = {"weaknesses": [], "all": None, "source": None, "note": FAILURE_NOTE}
        if not weaknesses or not risks:
            return out
        g = self._graph()
        with_all = {r.id: self.engine_risk(r, g) for r in risks}

        def without(ids: FrozenSet[str]) -> Dict[str, Dict[str, Any]]:
            left = {**g, "failure_links": self._failure_links(ids)}
            return {r.id: self.engine_risk(r, left) for r in risks}
        none = without(frozenset(w.id for w in weaknesses))
        hit = [w for w in weaknesses if any(x["id"] == cf.PREFIX + w.id for r in with_all.values() for x in cf.links(r, True))]
        pairs = self.correlation_pairs([r.id for r in risks])
        totals: List[Dict[str, float]] = []
        if hit:
            states = [with_all, none] + ([without(frozenset(x.id for x in weaknesses if x is not w)) for w in hit] if len(hit) > 1 else [])
            totals, out["source"] = self._totals_alike([(s, pairs) for s in states],
                                                       {u.id: u.to_dict() for u in self._open_units()}, True, n_trials, seed)
            out["all"] = {"without": totals[1], "with": totals[0]}
        controls = {c.id: c for c in self.repo.list(Control)}
        for w in weaknesses:
            rows: List[Dict[str, Any]] = []
            for r in risks:
                link = next((x for x in cf.links(with_all[r.id], True) if x["id"] == cf.PREFIX + w.id), None)
                if link is None:
                    continue
                n = none[r.id]
                loss = risk_model.expected_annual_loss(n.get("residual_frequency") or n["frequency"], Severity.from_risk(n, True))
                present = next(x["present"] for x in with_all[r.id]["failures"]["groups"] if x["id"] == w.id)
                rows.append({"id": r.id, "name": r.name, "controls": [controls[c].name for c in present],
                             "loss": loss, "loss_when_failed": loss * math.exp(link["f"] + link["i"]),
                             "from_data": bool(self._from_data(r))})
            rows.sort(key=lambda x: x["loss"] - x["loss_when_failed"])
            out["weaknesses"].append({
                "id": w.id, "name": w.name, "chance": w.chance, "once_in_years": 1.0 / float(w.chance or 1.0), "risks": rows,
                "loss_when_failed": sum(x["loss_when_failed"] - x["loss"] for x in rows),
                "with_only": None if w not in hit else totals[2 + hit.index(w)] if len(hit) > 1 else totals[0]})
        return out

    def _shared_row(self, w: SharedWeakness, controls: Dict[str, Control], risks: Dict[str, Risk],
                    links: Dict[str, Dict[str, Any]], stated: Dict[str, float], apart: Dict[str, float],
                    together: Dict[str, float]) -> Dict[str, Any]:
        mine = [controls[i] for i in w.control_ids if i in controls]
        rows: List[Dict[str, Any]] = []
        for rid, s in links.items():
            g = next((g for g in s["groups"] if g["id"] == w.id), None)
            if g is None:
                continue
            built = self._built_into(risks[rid])
            effects = [s["effects"][i] for i in g["controls"]]
            why = ""
            here = [controls[i] for i in g["controls"]]
            if any(c.implementation_status != "IMPLEMENTED" for c in here):
                why = "not all implemented: counted in what the planned ones are worth"
            elif len(set(g["controls"]) & built) < 2:
                why = "the estimate after controls was made by hand: it is left as it is"
            elif self._from_data(risks[rid]):
                why = "the estimate after controls is from what happened: it is left as it is"
            elif not any(sum(1 for e in effects if e[k] > 0) > 1 for k in (0, 1)):
                why = "one reduces the frequency and another the loss: they are combined as before"
            rows.append({"id": rid, "name": risks[rid].name, "controls": [c.name for c in here], "note": why,
                         "effect": [round(sh.combined([e[k] for e in effects], g["degree"]), 6) for k in (0, 1)],
                         "effect_independent": [round(sh.combined([e[k] for e in effects], 0.0), 6) for k in (0, 1)],
                         "loss": stated[rid], "loss_independent": apart[rid], "loss_together": together[rid]})
        rows.sort(key=lambda r: apart[r["id"]] - stated[r["id"]])
        supplier = self.repo.get(Supplier, w.supplier_id) if w.supplier_id else None
        return {**w.to_dict(), "supplier": supplier.name if supplier else None,
                "controls": [{"id": c.id, "name": c.name, "status": c.implementation_status,
                              "has_effect": self._has_direct(c)} for c in mine],
                "risks": rows, "added_loss": sum(stated[r["id"]] - apart[r["id"]] for r in rows)}


SHARED_WRITE_METHODS = ("create_shared_weakness", "update_shared_weakness", "delete_shared_weakness")
