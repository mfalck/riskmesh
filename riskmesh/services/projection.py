"""
The multi-year projection on the stored data (docs/HORIZON.md): the risks of a scope, the arrival of
the threats they follow and the controls with the years they work from, handed to
domain/projection.py. Nothing is stored and no one-year figure changes.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from ..domain import analytic, horizon
from ..domain import projection as proj
from ..domain.errors import ValidationError
from ..domain.models import Control, Risk, Threat
from .control_assurance import credit
from .core import ServiceCore


class Horizon(ServiceCore):

    if TYPE_CHECKING:
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def _scoped_engine(self, risks: List[Risk], scope: Optional[str]) -> Dict[str, Dict[str, Any]]: ...
        @staticmethod
        def _effect(c: Control) -> Any: ...
        @staticmethod
        def _has_direct(c: Control) -> bool: ...
        def arrival_threat(self, risk: Risk) -> Optional[Threat]: ...

    def _projection_inputs(self, unit_id: Optional[str]) -> Dict[str, Any]:
        """The engine risks of the scope, the threats' arrivals, which one each risk follows, the controls."""
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to project.")
        engine = self._scoped_engine(risks, unit_id)
        follows: Dict[str, Optional[str]] = {}
        threats: Dict[str, Threat] = {}
        for r in risks:
            if r.id not in engine:
                continue
            engine[r.id]["horizon"] = r.horizon
            if horizon.needs_arrival(r.horizon):
                threat = self.arrival_threat(r)
                if threat is None:
                    raise ValidationError(f"The risk '{r.name}' depends on the arrival of a threat, but none of "
                                          "its threats has an arrival. Give one of them an arrival, or remove "
                                          "the risk's horizon inputs.")
                follows[r.id] = threat.id
                threats[threat.id] = threat
            else:
                follows[r.id] = None
        controls = []
        for c in self.repo.list(Control):
            if c.implementation_status == "RETIRED" or not credit(c) or not set(c.risk_ids) & set(engine):
                continue
            exposure = c.stops_exposure or c.exposure_confidentiality_years is not None
            if not (self._has_direct(c) or exposure):
                continue
            controls.append({"id": c.id, "name": c.name, "risk_ids": list(c.risk_ids),
                             "event_ids": list(c.event_ids),
                             "effect": self._effect(c) if self._has_direct(c) else (0.0, 0.0),
                             "failure": c.failure_rate or 0.0,
                             "implemented": c.implementation_status == "IMPLEMENTED",
                             "from_year": c.horizon_from_year, "stops_exposure": c.stops_exposure,
                             "exposure_confidentiality_years": c.exposure_confidentiality_years})
        arrivals = {tid: threats[tid].arrival for tid in set(follows.values()) if tid is not None}
        return {"risks": {rid: engine[rid] for rid in follows}, "arrivals": arrivals, "follows": follows,
                "controls": controls, "names": {r.id: r.name for r in risks},
                "threat_names": {tid: threats[tid].name for tid in arrivals}}

    def horizon_projection(self, years: int = proj.DEFAULT_YEARS, rate: Optional[float] = None,
                           unit_id: Optional[str] = None, first_year: Optional[int] = None,
                           progress: Optional[Callable[[int, str], None]] = None) -> Dict[str, Any]:
        """
        The loss of each year of a horizon and of the horizon as a whole, exact (see domain/projection.py):
        per year the expected loss with and without controls, P90 and P99 and the chance that each
        threat has arrived; over the horizon the total and its present value. The discount rate is a
        real rate and must be given (there is no hidden default). The first year is the coming year.
        """
        if isinstance(years, bool) or not isinstance(years, int) or not 1 <= years <= horizon.MAX_HORIZON:
            raise ValidationError(f"years must be a whole number from 1 to {horizon.MAX_HORIZON}.")
        if rate is None or isinstance(rate, bool) or not isinstance(rate, (int, float)):
            raise ValidationError("Give the discount rate: a real rate such as 0.04 for 4% (0 for none).")
        first = first_year if first_year is not None else date.today().year + 1
        if isinstance(first, bool) or not isinstance(first, int) or not horizon.MIN_YEAR <= first <= horizon.MAX_YEAR:
            raise ValidationError(f"first_year must be a year from {horizon.MIN_YEAR} to {horizon.MAX_YEAR}.")
        inputs = self._projection_inputs(unit_id)
        groups = len(set(inputs["follows"].values()))

        def tick(done: int) -> None:
            if progress is not None:
                progress(min(99, int(100 * done / max(1, groups * (years + 1)))), "projecting")
        try:
            out = proj.project(inputs["risks"], inputs["arrivals"], inputs["follows"], inputs["controls"],
                               first, years, float(rate), tick)
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e
        except ValueError as e:
            raise ValidationError(str(e)) from e
        with_inputs = sorted(inputs["names"][rid] for rid, r in inputs["risks"].items() if r.get("horizon"))
        out["unit_id"] = unit_id
        out["threats"] = [{"id": tid, "name": inputs["threat_names"][tid], "arrival": a,
                           "median_year": horizon.median_year(a)} for tid, a in sorted(inputs["arrivals"].items())]
        out["risks"] = {"count": len(inputs["risks"]), "with_horizon": with_inputs}
        out["notes"] = _notes(out, inputs)
        return out


def _notes(out: Dict[str, Any], inputs: Dict[str, Any]) -> List[str]:
    notes = []
    n, own = out["risks"]["count"], len(out["risks"]["with_horizon"])
    if own < n:
        notes.append(f"{n - own} of {n} risks have no horizon inputs: each year is today's year again "
                     "(with the controls that work then).")
    if inputs["arrivals"]:
        names = ", ".join(t["name"] for t in out["threats"])
        notes.append(f"The years of loss follow the estimated arrival of {names}: an estimate with its source, "
                     "not a forecast. Change it to see how much the result rests on it.")
    notes.append("Risks are added up as independent within each year once the arrival is given; correlations "
                 "and drivers between them are left out. Amounts are in today's prices, before insurance.")
    if out["rate"]:
        notes.append(f"Present value at a real discount rate of {out['rate']:.1%}; the first year counts in full.")
    return notes
