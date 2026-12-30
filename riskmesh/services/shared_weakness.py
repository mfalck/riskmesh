"""
Shared weaknesses between controls (domain/shared.py): which controls tend to fail together, to what degree and
why. Stated by a person; the degree is a judgement. The estimates in the register stay as they are: what the
controls share is put on where the risks enter the calculations, so it is gone again when it is deleted.
"""

from collections import defaultdict
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from ..domain import analytic, risk_model
from ..domain import shared as sh
from ..domain.calibration import same_spec
from ..domain.consequences import Severity
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import Control, Risk, SharedWeakness, Supplier
from .control_assurance import credit
from .core import ServiceCore

NOTE = ("The degree is a judgement, not a measurement: 0 is controls that fail independently, 1 is controls that "
        "always fail together, so that only the strongest counts.")


class SharedWeaknesses(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _graph(self) -> Dict[str, Any]: ...
        def engine_risk(self, risk: Risk, g: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        @staticmethod
        def _effect(c: Control) -> Tuple[float, float]: ...
        @staticmethod
        def _has_direct(c: Control) -> bool: ...

    def _validate_shared(self, e: Any) -> bool:
        if not isinstance(e, SharedWeakness):
            return False
        self._name(e, "Shared weakness")
        e.control_ids = list(dict.fromkeys(e.control_ids or []))
        if isinstance(e.degree, bool) or not isinstance(e.degree, (int, float)) or not 0 < e.degree <= 1:
            raise ValidationError("degree must be above 0 and at most 1 (1: the controls always fail together).")
        e.reason = str(e.reason or "").strip()
        if not e.reason:
            raise ValidationError("Say why the controls share a weakness, e.g. that the same supplier operates both.")
        return True

    def _check_shared(self, e: SharedWeakness) -> None:
        """What needs the other data. A deleted control may leave a group with one, which then does nothing."""
        ids = set(e.control_ids or [])
        if len(ids) < 2:
            raise ValidationError("A shared weakness needs at least two controls.")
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
