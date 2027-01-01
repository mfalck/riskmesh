"""
Decision insight: what each control is worth, and which planned controls to
fund within a budget.

Value of a control = the expected annual loss it removes from the risks it
mitigates (see domain/decisions.py for how its effect is applied), compared
with its annualised cost (annual cost + implementation cost spread over its
lifetime). Its effect on the tail is the change in P99 of the total.

The investment plan picks planned (and in-progress) controls greedily by
expected loss removed per unit of cost, each time on top of those already
picked, so two controls on the same risk are not counted twice; it stops at
the budget (cost in the first year: implementation plus annual cost). It then
shows the total, the appetite and the objectives before and after. Choosing uses the
exact analytic engine, which treats risks as independent; the plan's own
figures before and after are simulated with the same draws and with the
drivers and correlations when the risks depend on each other, and each
appetite says whether it is kept, uncertain or breached when the
uncertainty of the estimates is counted.
"""

import json
import math
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

import numpy as np

from ..domain import analytic, common_failure, risk_model
from ..domain import decisions as dec
from ..domain import insurance as ins
from ..domain.calibration import same_spec
from ..domain.consequences import Severity
from ..domain.errors import ValidationError
from ..domain.methods import QUANTITATIVE
from ..domain.models import AuditEntry, BusinessUnit, Control, Driver, Risk
from .control_assurance import OVERRIDE, credit
from .core import ServiceCore

ACTIVE = ("PLANNED", "IN_PROGRESS", "IMPLEMENTED")
CANDIDATES = ("PLANNED", "IN_PROGRESS")
FRONT_SETS = 60    # sets carried on when there are too many controls to try every combination
SEARCH_ITEMS = 8   # controls and policies of which every combination is tried for the appetite (256 sets)
EXPLAINED_WITHIN = 0.05  # an explanation of an estimate after controls holds while its figures are within 5%


def _eal(risk: Dict[str, Any]) -> float:
    freq = risk.get("residual_frequency") or risk["frequency"]
    return risk_model.expected_annual_loss(freq, Severity.from_risk(risk, True))


def _front(sets: List[Any]) -> List[Any]:
    """The sets that no other beats: by rising cost (first), each with a higher net benefit (second) than those before."""
    out: List[Any] = []
    for s in sorted(sets, key=lambda s: (s[0], -s[1], len(s[4]))):
        if not out or s[1] > out[-1][1] + 1e-6:
            out.append(s)
    return out


CAP_TRIALS, CAP_SEED = 100_000, 42   # when an annual penalty cap matters, which takes a simulation
PLAN_DRAWS = 50          # of the uncertainty of the estimates after the plan: enough to tell the three apart
UNCERTAIN_SHARE = 0.05   # an appetite kept at the estimates but breached in this share of the draws is uncertain


def _caps_off(risks: Dict[str, Dict[str, Any]]) -> float:
    """What the customers' annual penalty caps take off the expected loss of these risks together."""
    return sum(c["reduction"] for c in analytic.annual_caps(risks))


def _analyse(risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]], appetites: List[Dict[str, Any]],
             objectives: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The report on these risks after controls: exact, or simulated when an annual penalty cap matters."""
    if analytic.binding_caps(risks):
        return risk_model.run_simulation(risks, units, CAP_TRIALS, CAP_SEED, True).report(
            appetites=appetites, objectives=objectives)
    return analytic.analyse(risks, units, residual=True, appetites=appetites, objectives=objectives)


def _total_p99(risks: Dict[str, Dict[str, Any]]) -> float:
    if analytic.binding_caps(risks):
        losses = risk_model.run_simulation(risks, {}, CAP_TRIALS, CAP_SEED, True).risk_losses
        return float(np.quantile(np.sum(list(losses.values()), axis=0), 0.99))
    dist = analytic.aggregate([analytic._specs(r, True) for r in risks.values()])
    return dist.quantile(0.99)


def _already_in(controls: List[Control]) -> Dict[str, Set[str]]:
    """
    By risk: the implemented controls its one estimate was made with, before another control's effect was built
    in on top (built_in["already_in"]). Its figures before that control are after these.
    """
    out: Dict[str, Set[str]] = {}
    for c in controls:
        for rid, ids in ((c.built_in or {}).get("already_in") or {}).items():
            out.setdefault(rid, set()).update(ids)
    return out


def _limit_to_residual(valued: List[Dict[str, Any]], risks: Dict[str, Dict[str, Any]],
                       already: Dict[str, Set[str]]) -> None:
    """
    The implemented controls together cannot be worth more on a risk than the difference between its loss
    before controls and its estimate after them: that estimate is what they are taken out of. When they add
    up to more (the estimate after controls leaves some of them out, see residual_consistency), each one's
    value on that risk is scaled down in proportion, and the control says so. Planned controls are valued
    on top of the estimate and are not limited. A risk without an estimate after controls is not limited
    either: its one estimate was made with the controls in place. In place.
    """
    on: Dict[str, float] = {}
    # a control through a driver moves the driver's level, not the estimate after controls: not limited
    direct = [v for v in valued if v["status"] == "IMPLEMENTED" and not v.get("driver")]
    for v in direct:
        for r in v["risks"]:
            if v["id"] not in already.get(r["id"], ()):   # what is in the estimate before controls too is no part of it
                on[r["id"]] = on.get(r["id"], 0.0) + r["eal_without"] - r["eal_with"]
    factor: Dict[str, float] = {}
    for rid, total in on.items():
        r = risks.get(rid)
        # without an estimate after controls, the estimate was made with the controls in place: nothing to limit
        if r is None or total <= 0 or not (r.get("residual_frequency") or r.get("residual_impact")):
            continue
        gap = max(risk_model.expected_annual_loss(r["frequency"], Severity.from_risk(r, False)) - _eal(r), 0.0)
        if total > gap * (1 + 1e-9) + 1e-6:
            factor[rid] = gap / total
    for v in direct:
        limited = [r for r in v["risks"] if r["id"] in factor and v["id"] not in already.get(r["id"], ())]
        if not limited:
            continue
        cut = sum((1 - factor[r["id"]]) * (r["eal_without"] - r["eal_with"]) for r in limited)
        v["benefit_unlimited"] = v["benefit"]
        v["benefit"] -= cut
        v["net_benefit"] = v["benefit"] - v["annualised_cost"]
        cost = v["annualised_cost"]
        v["rosi"] = v["net_benefit"] / cost if cost > 0 else None
        v["benefit_per_cost"] = v["benefit"] / cost if cost > 0 else None
        v["limited_by_residual"] = [r["name"] for r in limited]
        v["limit_note"] = ("Its value is limited to what the estimate after controls says the controls remove from "
                           f"{', '.join(r['name'] for r in limited)}: their effects add up to more (see the residual "
                           "check).")
        v["_limited"] = [r["id"] for r in limited]


def _limit_p99(valued: List[Dict[str, Any]], risks: Dict[str, Dict[str, Any]]) -> None:
    """
    Without a control whose value was limited, the P99 is at most the one with its limited risks as they are
    before controls: no control can take out more than all of them together. In place.
    """
    caps: Dict[Tuple[str, ...], float] = {}
    for v in valued:
        ids = tuple(sorted(v.pop("_limited", ())))
        if not ids or v.get("p99_without") is None:
            continue
        if ids not in caps:
            caps[ids] = _total_p99({**risks, **{i: _before_controls(risks[i]) for i in ids}})
        limit = max(caps[ids], v["p99_with"])
        if v["p99_without"] <= limit:
            v["limit_note"] += " What it takes off the P99 is within that, and is not scaled down."
            continue
        v["p99_without_unlimited"], v["p99_without"] = v["p99_without"], limit
        cut = limit - v["p99_with"]
        v["cost_per_p99_reduction"] = max(v["annualised_cost"] - v["benefit"], 0.0) / cut if cut > 0 else None
        v["limit_note"] += " So is what it takes off the P99."


def _before_controls(risk: Dict[str, Any]) -> Dict[str, Any]:
    """An engine risk whose figures after controls are those before them."""
    return {**risk, "residual_frequency": risk["frequency"], "residual_impact": risk["impact"],
            "residual_outage_hours": risk.get("outage_hours")}


class Decisions(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        copula: Any
        def correlation_pairs(self, risk_ids: List[str]) -> List[Tuple[str, str, float]]: ...
        def _calibrated_interval(self, risk_id: str) -> Optional[Tuple[float, float]]: ...
        def _state_at(self, levels: Optional[Dict[str, float]] = None) -> Dict[str, Dict[str, Any]]: ...
        def appetites_for(self, unit_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
        def objective_specs(self, risk_ids=None) -> List[Dict[str, Any]]: ...
        def _graph(self) -> Dict[str, Any]: ...
        def consequence_terms(self, risk: Risk, g: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]: ...
        def update_control(self, control_id: str, **changes: Any) -> Control: ...
        def _assure(self, c: Control) -> Control: ...
        def update_driver(self, driver_id: str, **changes: Any) -> Driver: ...
        def update_risk(self, risk_id: str, **changes: Any) -> Risk: ...
        def policy_specs(self, risk_ids=None, status: str = "IN_FORCE") -> List[Dict[str, Any]]: ...
        def insurance_values(self, residual: bool = True,
                             state: Optional[Dict[str, Dict[str, Any]]] = None,
                             in_force: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]: ...
        def _programme(self, engine: Dict[str, Dict[str, Any]], policies: List[Dict[str, Any]], residual: bool,
                       appetites: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]: ...


    def _validate_control_economics(self, c: Control) -> None:
        for f in ("implementation_cost", "annual_cost"):
            self._non_negative(getattr(c, f), f)
        for f in ("frequency_reduction", "impact_reduction"):
            v = getattr(c, f)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 0.99):
                raise ValidationError(f"{f} must be a share from 0 to 0.99 (e.g. 0.3 for 30%).")
        v = c.failure_rate
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1):
            raise ValidationError("failure_rate must be a share from 0 to 1 (e.g. 0.1 for 10%).")
        for f in ("detection_hours", "response_hours"):
            v = getattr(c, f)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 8760):
                raise ValidationError(f"{f} must be from 0 to 8,760 hours.")
        v = c.in_place
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1):
            raise ValidationError("in_place must be a share from 0 to 1 (e.g. 0.5 when half of it is in place).")
        v = c.driver_reduction
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 0.9):
            raise ValidationError("driver_reduction must be a share from 0 to 0.9 (e.g. 0.3 lowers the level by 30%).")
        if v and not c.driver_id:
            raise ValidationError("Choose the driver the control improves.")
        if isinstance(c.lifetime_years, bool) or not isinstance(c.lifetime_years, (int, float)) or c.lifetime_years <= 0:
            raise ValidationError("lifetime_years must be positive.")

    @staticmethod
    def _effect(c: Control) -> Tuple[float, float]:
        """
        (frequency, loss) reduction of a control, for the share of the time it works. Of a control that is
        partly in place (not yet implemented), only the rest: today's estimates already include the part
        in place, so the full effect (1 - e) is reached from (1 - e * in_place). Nothing of one that
        AssuranceMesh does not conclude to work (services/control_assurance.py).
        """
        works = (1.0 - (c.failure_rate or 0.0)) * credit(c)
        full = (c.frequency_reduction or 0.0) * works, (c.impact_reduction or 0.0) * works
        share = c.in_place or 0.0
        if c.implementation_status == "IMPLEMENTED" or share <= 0:
            return full
        rest = tuple(1.0 - (1.0 - e) / (1.0 - e * share) for e in full)
        return rest[0], rest[1]

    @staticmethod
    def _with_effect(risk: Dict[str, Any], c: Control, effect: Tuple[float, float], remove: bool = False
                     ) -> Dict[str, Any]:
        """An engine risk with a control's average effect added or taken out; where it fails, the loss is whole."""
        return dec.apply_effect(risk, *effect, remove=remove, event_ids=c.event_ids, failure=c.failure_rate or 0.0,
                                control=c.id)

    @staticmethod
    def _has_direct(c: Control) -> bool:
        return bool((c.frequency_reduction or c.impact_reduction) and c.risk_ids)

    @staticmethod
    def _driver_part(c: Control, drivers: Dict[str, Driver]):
        """(driver id, level multiplier) when the control improves a driver."""
        if not credit(c) and (c.built_in.get("driver_out") or not c.built_in.get("driver")):
            return None                 # it does not count, and the level does not have it
        if c.driver_id and c.driver_reduction and c.driver_id in drivers:
            return c.driver_id, 1.0 - c.driver_reduction
        return None

    def _has_effect(self, c: Control, drivers: Optional[Dict[str, Driver]] = None) -> bool:
        drivers = drivers if drivers is not None else {d.id: d for d in self.repo.list(Driver)}
        return self._has_direct(c) or self._driver_part(c, drivers) is not None

    def _ctx_state(self, levels: Dict[str, float], added: List[Control]) -> Dict[str, Dict[str, Any]]:
        """The risks with these driver levels and the direct effects of the added controls."""
        state = self._state_at(levels)
        for c in added:
            if self._has_direct(c):
                for rid in c.risk_ids:
                    if rid in state:
                        state[rid] = self._with_effect(state[rid], c, self._effect(c))
        return state

    def _new_ctx(self) -> Dict[str, Any]:
        drivers = {d.id: d for d in self.repo.list(Driver)}
        return {"levels": {}, "added": [], "drivers": drivers, "state": self._ctx_state({}, [])}

    def _value(self, c: Control, ctx: Dict[str, Any], tail: bool = True, base_p99: Any = None) -> Dict[str, Any]:
        """
        The control's value on the given state: adds a planned control, removes an implemented one.
        Its direct effect works on its own risks; its driver effect on every risk the driver drives.
        """
        implemented = c.implementation_status == "IMPLEMENTED"
        state = ctx["state"]
        dp = self._driver_part(c, ctx["drivers"])
        if dp:
            did, k = dp
            levels = dict(ctx["levels"])
            current = levels.get(did, ctx["drivers"][did].level)
            levels[did] = min(max(current / k if implemented else current * k, 0.05), 20.0)
            other = self._ctx_state(levels, ctx["added"])
        else:
            other = dict(state)
        if self._has_direct(c):
            for rid in c.risk_ids:
                if rid in other:
                    other[rid] = self._with_effect(other[rid], c, self._effect(c), remove=implemented)
        without, with_ = (other, state) if implemented else (state, other)
        ids = [rid for rid in state if rid in other and abs(_eal(without[rid]) - _eal(with_[rid])) > 1e-6]
        # what an annual cap would have taken off anyway is not saved
        benefit = (sum(_eal(without[rid]) - _eal(with_[rid]) for rid in ids)
                   - (_caps_off(without) - _caps_off(with_) if ids else 0.0))
        cost = dec.annualised_cost(c.implementation_cost, c.annual_cost, c.lifetime_years)
        out = {
            "id": c.id, "name": c.name, "status": c.implementation_status, "risk_count": len(ids),
            "risks": [{"id": rid, "name": state[rid]["name"], "eal_without": _eal(without[rid]),
                       "eal_with": _eal(with_[rid])} for rid in ids],
            "frequency_reduction": c.frequency_reduction, "impact_reduction": c.impact_reduction,
            "failure_rate": c.failure_rate, "in_place": c.in_place, "event_ids": list(c.event_ids),
            "driver": ({"id": dp[0], "name": ctx["drivers"][dp[0]].name, "reduction": c.driver_reduction}
                       if dp else None),
            # how often one of its risks happens without it, by the estimates
            "frequency_without": sum(dec.events_a_year(without[rid]) for rid in ids),
            "implementation_cost": c.implementation_cost, "annual_cost": c.annual_cost,
            "lifetime_years": c.lifetime_years, "annualised_cost": cost,
            "benefit": benefit, "net_benefit": benefit - cost,
            "rosi": (benefit - cost) / cost if cost > 0 else None,
            "benefit_per_cost": benefit / cost if cost > 0 else None,
            "payback_years": (c.implementation_cost or 0) / (benefit - (c.annual_cost or 0))
            if benefit > (c.annual_cost or 0) and c.implementation_cost else None,
            "_other": other,
        }
        if implemented and self._has_direct(c):
            kf = 1.0 - self._effect(c)[0]
            certain = [state[rid]["name"] for rid in c.risk_ids if rid in state and not state[rid].get("events")
                       for f in [state[rid].get("residual_frequency") or state[rid]["frequency"]]
                       if f["type"] == "bernoulli" and float(f["p"]) > kf]
            if certain:
                out["probability_note"] = (
                    f"Without it, {', '.join(certain)} would happen more than once a year, but the estimate allows one "
                    "event a year at most: its value is a lower bound. Give the risk a rate instead of a probability.")
        if tail and ids:
            # one side is the current state, whose P99 the caller computed once
            current = base_p99 if base_p99 is not None else _total_p99(state)
            p_other = _total_p99(other)
            out["p99_without"], out["p99_with"] = (p_other, current) if implemented else (current, p_other)
            cut = (p_other - current) if implemented else (current - p_other)
            # comparable with a policy's (services/insurance.py): what a krone off the bad year costs net
            out["cost_per_p99_reduction"] = max(cost - benefit, 0.0) / cut if cut > 0 else None
        return out

    def control_values(self, tail: bool = True) -> Dict[str, Any]:
        """Every active control with an effect, valued; and those not yet quantified."""
        ctx = self._new_ctx()
        risks = ctx["state"]
        ctx.update(policies=self.policy_specs(list(risks)), recovered={})
        drivers = ctx["drivers"]
        controls = [c for c in self.repo.list(Control) if c.implementation_status in ACTIVE]
        base = _total_p99(risks) if (tail and risks) else None
        valued = []
        for c in controls:
            if self._has_effect(c, drivers):
                v = self._value(c, ctx, tail, base)
                v["priced"] = c.implementation_cost is not None or c.annual_cost is not None
                other = v.pop("_other")
                # what the insurance in force would have paid is not saved by the control
                moved = {r["id"] for r in v["risks"]}
                paid = sum(self._recovered(p, ctx, other) - self._recovered(p, ctx, risks)
                           for p in ctx["policies"] if moved & set(p["risk_ids"]))
                v["_insured"] = paid if c.implementation_status == "IMPLEMENTED" else -paid
                valued.append(v)
        _limit_to_residual(valued, risks, _already_in(controls))
        _limit_p99(valued, risks)
        for v in valued:
            v["benefit_after_insurance"] = v["benefit"] - v.pop("_insured")
            v["net_after_insurance"] = v["benefit_after_insurance"] - v["annualised_cost"]
            # what it saves follows how often its risks happen, so the frequency at which it just pays is known
            # exactly (with several risks: when all of them happen more or less often in the same proportion)
            often = v["frequency_without"]
            v["needed_frequency"] = dec.needed_frequency(v["annualised_cost"], v["benefit"] / often) if often else None
        valued.sort(key=lambda v: v["net_benefit"], reverse=True)
        contradicted = self.contradicted_residuals()
        self._mark_contradicted(valued, contradicted)

        def gaps(c: Control) -> List[str]:
            direct = bool(c.frequency_reduction or c.impact_reduction)
            via_driver = self._driver_part(c, drivers) is not None
            out = []
            if not (direct or via_driver):
                out.append("effect")
            if c.implementation_cost is None and c.annual_cost is None:
                out.append("cost")
            if direct and not c.risk_ids and not via_driver:
                out.append("risks")
            return out
        missing = sorted(({"id": c.id, "name": c.name, "status": c.implementation_status, "missing": gaps(c)}
                          for c in controls), key=lambda x: str(x["name"]))
        out = {"controls": valued, "not_quantified": [m for m in missing if m["missing"]],
               "total_p99": base if base is not None else (_total_p99(risks) if risks else 0.0),
               # the figures rest on these estimates after controls although the controls contradict them
               "contradicted_residuals": sorted(contradicted.values(), key=lambda r: -r["after_controls"]),
               "uncounted": [r for r in self.uncounted_controls() if not r["said"]]}
        if tail and risks and (self.policy_specs(list(risks)) or self.policy_specs(list(risks), "PROPOSED")):
            # insurance as the alternative to a control: what it recovers and does to the tail, for its premium
            out["insurance"] = self.insurance_values(state=risks)
        return out

    def value_of_information(self, effect_factor: float = 2.0, remaining: float = 0.5) -> Dict[str, Any]:
        """
        Which estimate is worth improving, because knowing it better could change whether a planned control pays
        for itself (see domain/information.py). Each planned or started control is judged on its own, on top of
        what is in place today and before insurance. `effect_factor`: how uncertain a control's stated effect is
        (its odds divided by and times this, with 90% probability); `remaining`: the part of an estimate's
        uncertainty that a study is thought to leave (0.5: half). Nothing is stored.
        """
        from ..domain import information, uncertainty
        for name, v, least, most in (("effect_factor", effect_factor, 1.01, 100), ("remaining", remaining, 0, 0.99)):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not least <= v <= most:
                raise ValidationError(f"{name} must be from {least:g} to {most:g}.")
        ctx = self._new_ctx()
        state = ctx["state"]
        controls, unpriced, no_effect = [], [], []
        for c in self.repo.list(Control):
            if c.implementation_status not in CANDIDATES:
                continue
            if c.implementation_cost is None and c.annual_cost is None:
                unpriced.append(c.name)
                continue
            worth = self._value(c, ctx, tail=False) if self._has_effect(c, ctx["drivers"]) else None
            if worth is None or worth["benefit"] <= 0:
                no_effect.append(c.name)
                continue
            # what an annual penalty cap takes off is spread over the risks in proportion
            k = worth["benefit"] / sum(r["eal_without"] - r["eal_with"] for r in worth["risks"])
            controls.append({"id": c.id, "name": c.name, "cost": worth["annualised_cost"],
                             "lifetime_years": c.lifetime_years,
                             "savings": {r["id"]: ((r["eal_without"] - r["eal_with"]) * k, r["eal_without"])
                                         for r in worth["risks"]}})
        used = sorted({rid for c in controls for rid in c["savings"]})
        risks: Dict[str, Dict[str, Any]] = {}
        for rid in used:
            r = state[rid]
            freq = r.get("residual_frequency") or r["frequency"]
            one_a_year = freq["type"] == "bernoulli" and not r.get("events") and float(freq["p"]) > 0
            risks[rid] = {"name": r["name"], "estimate_basis": r.get("estimate_basis"),
                          "cap": 1.0 / float(freq["p"]) if one_a_year else None}
        factors = {rid: uncertainty.factors(state[rid], self._calibrated_interval(rid)) for rid in used}
        out = information.value(controls, risks, factors, float(effect_factor), float(remaining))
        effects = {c["id"]: sum(s for s, _ in c["savings"].values()) / sum(w for _, w in c["savings"].values())
                   for c in controls}
        for e in out["estimates"]:
            if e["what"] == "effect":
                e["estimate"] = effects[e["id"]]
            else:
                often = dec.events_a_year(state[e["id"]])
                e["estimate"] = often if e["what"] == "frequency" else _eal(state[e["id"]]) / often if often else 0.0
            for d in e["controls"]:
                turn = d["turns_at"]
                d["turns_at_value"] = (None if turn is None else information.moved_effect(e["estimate"], turn)
                                       if e["what"] == "effect" else e["estimate"] * turn)
        notes = []
        differ = [d["name"] for d in out["decisions"] if d["choice"] != d["choice_at_estimates"]]
        if differ:
            notes.append(f"Paying for themselves on average, but not at the estimates: {', '.join(differ)}. A loss can be "
                         "far larger than estimated but not less than nothing, so the average is above the estimate."
                         if all(d["choice"] == "FUND" for d in out["decisions"] if d["name"] in differ) else
                         f"The choice on average is another than at the estimates: {', '.join(differ)}.")
        if differ:
            notes.append("Decisions, the investment plan and Best sets use the estimates as they are, so they can say the "
                         "opposite of this page about these. Neither is wrong: what a better estimate shows decides it.")
        if unpriced:
            notes.append(f"Left out, as they have no cost: {', '.join(sorted(unpriced))}.")
        if no_effect:
            notes.append(f"Left out, as they have no effect on a risk now: {', '.join(sorted(no_effect))}.")
        if self.policy_specs(used):
            notes.append("Insurance is not counted: what the insurer would have paid is part of the savings here.")
        if self.contradicted_residuals():
            notes.append("Some implemented controls contradict the estimate after controls: see Decisions.")
        return {**out, "notes": notes, "note":
                "Each control is judged on its own, by what it saves a year against its cost. One that is wanted for "
                "the bad years, the appetite or a legal duty can be right at a net cost. An estimate worth 0 can still "
                "be wrong; it only does not change a choice here."}

    def needed_frequency(self, annual_cost: float, loss: float, effect: float = 1.0) -> Dict[str, Any]:
        """
        How often an event must happen before a yearly cost pays for itself, without an estimate of how often it
        does: annual_cost over what the investment saves each time (loss x effect, the share of it that is removed).
        """
        for name, value in (("annual_cost", annual_cost), ("loss", loss), ("effect", effect)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValidationError(f"{name} must be a number above 0.")
        if effect > 1:
            raise ValidationError("effect must be a share from 0 to 1 (e.g. 0.8 for 80%).")
        needed = dec.needed_frequency(annual_cost, loss * effect)
        if needed is None:
            raise ValidationError("The investment saves nothing.")
        return {"annual_cost": annual_cost, "loss": loss, "effect": effect, "saved_per_event": loss * effect,
                "events_a_year": needed, "years_between": 1 / needed, "chance_a_year": 1 - math.exp(-needed),
                "text": dec.how_often(needed)}

    def _net_appetites(self, risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]],
                       policies: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The appetites checked against the losses net of these policies; a unit's with the terms on its own risks."""
        out = []
        scopes: Dict[Optional[str], List[Dict[str, Any]]] = {}
        for a in self.appetites_for(None):
            scopes.setdefault(a.get("business_unit_id"), []).append(a)
        for unit_id, appetites in scopes.items():
            here = risks
            if unit_id:
                below = set(analytic._descendants(units, unit_id)) | {unit_id}
                here = {rid: r for rid, r in risks.items() if r.get("business_unit_id") in below}
            covers = [{**p, "risk_ids": [r for r in p["risk_ids"] if r in here]} for p in policies]
            block = self._programme(here, [p for p in covers if p["risk_ids"]], True,
                                    [{**a, "business_unit_id": None} for a in appetites])
            out += block["appetite"]
        return out

    def _appetite_excess(self, risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]],
                         policies: Optional[List[Dict[str, Any]]] = None) -> float:
        """
        How far the risks are outside the appetites and the objectives' tolerances: the sum of the worst ratio of
        each above 1. With `policies` (also an empty list) the losses are taken net of them for the appetites; an
        objective is judged on the loss before insurance, as in the reports.
        """
        goals = [o for o in self.objective_specs() if o.get("tolerance_probability") is not None]
        appetites = self.appetites_for(None) if policies is None else []
        report = _analyse(risks, units, appetites, goals) if appetites or goals else {}
        found = report.get("appetite", []) if policies is None else self._net_appetites(risks, units, policies)
        ratios = [a.get("worst_ratio") or 0.0 for a in found]
        ratios += [o["tolerance"]["actual"] / max(o["tolerance"]["probability"], 1e-9)
                   for o in report.get("objectives", []) if o["tolerance"]]
        return float(sum(max(r - 1.0, 0.0) for r in ratios))

    def _recovered(self, policy: Dict[str, Any], ctx: Dict[str, Any], state: Dict[str, Dict[str, Any]]) -> float:
        """What a policy recovers in an average year of these risks (kept in ctx: a plan asks for it many times)."""
        risks = {rid: state[rid] for rid in policy["risk_ids"] if rid in state}
        key = policy["id"], json.dumps(risks, sort_keys=True, default=str)
        if key not in ctx["recovered"]:
            specs = {rid: analytic._specs(r, True) for rid, r in risks.items()}
            try:
                if analytic.binding_caps(risks):
                    raise ins.NeedsSimulation("an annual penalty cap matters")
                ctx["recovered"][key] = ins.analytic_policy(specs, policy, analytic.annual_loss)[1].mean
            except (ins.NeedsSimulation, analytic.AccuracyError):
                done = self._programme(risks, [policy], True)
                ctx["recovered"][key] = done["policies"][0]["recovered"]["mean"]
        return float(ctx["recovered"][key])

    def _candidate(self, item: Any, ctx: Dict[str, Any], net: bool) -> Dict[str, Any]:
        """
        What a control, or a proposed policy (a dict), is worth on top of what the plan has chosen, and the plan's
        state with it ("_next"). net: a control's saving is what is left of it when the insurer's part is taken
        off, so controls and insurance are compared on the same loss: the organisation's own.
        """
        if isinstance(item, Control):
            v = self._value(item, ctx, tail=False)
            nxt = {**ctx, "state": v.pop("_other"), "levels": dict(ctx["levels"]), "added": list(ctx["added"])}
            dp = self._driver_part(item, ctx["drivers"])
            if dp:
                current = ctx["levels"].get(dp[0], ctx["drivers"][dp[0]].level)
                nxt["levels"][dp[0]] = min(max(current * dp[1], 0.05), 20.0)
            if self._has_direct(item):
                nxt["added"].append(item)
            v.update(kind="control", first_year_cost=(item.implementation_cost or 0) + (item.annual_cost or 0),
                     replaces=[])
            if net:
                moved = {r["id"] for r in v["risks"]}
                v["benefit"] -= sum(self._recovered(p, ctx, ctx["state"]) - self._recovered(p, ctx, nxt["state"])
                                    for p in ctx["policies"] if moved & set(p["risk_ids"]))
        else:
            kept = [q for q in ctx["policies"] if not set(q["risk_ids"]) & set(item["risk_ids"])]
            gone = [q for q in ctx["policies"] if q not in kept]
            nxt = {**ctx, "policies": [*kept, item]}
            premium = float(item["premium"] or 0.0) - sum(float(q["premium"] or 0.0) for q in gone)
            v = {"kind": "insurance", "id": item["id"], "name": item["name"], "driver": None,
                 "risks": [{"id": rid, "name": ctx["state"][rid]["name"]} for rid in item["risk_ids"]],
                 "benefit": self._recovered(item, ctx, ctx["state"]) - sum(self._recovered(q, ctx, ctx["state"])
                                                                           for q in gone),
                 "annualised_cost": premium, "first_year_cost": max(premium, 0.0), "replaces": [q["name"] for q in gone]}
        cost = v["annualised_cost"]
        v["net_benefit"] = v["benefit"] - cost
        v["rosi"] = v["net_benefit"] / cost if cost > 0 else None
        v["benefit_per_cost"] = v["benefit"] / cost if cost > 0 else None
        v["_next"] = nxt
        return v

    def investment_plan(self, budget: float, include_in_progress: bool = True,
                        allow_net_loss: bool = False, for_appetite: bool = False,
                        include_insurance: bool = False) -> Dict[str, Any]:
        """
        Which planned controls to fund within `budget` (first-year cost), and what that changes. Each step
        takes the control that saves the most a year, net of its annualised cost, per krone of the budget it
        uses. A control that costs more a year than it saves is not chosen (unless allow_net_loss: it may
        still be wanted for the tail or the appetite, which is then the reason to choose it by hand). What
        is left out says why: over the budget (and what budget it would need) or a net loss.
        for_appetite: when the controls that pay for themselves leave an appetite breached, the rest of the
        budget goes to the controls that bring the risks closest to the appetites (and the objectives' tolerances,
        which count the same way) per krone, even at a net cost,
        until it is kept or nothing helps; those steps say so (reason "appetite").
        include_insurance: the proposed policies can be chosen too. Then everything is judged on the loss that is
        left after insurance: a control does not save what the insurer would have paid, and the appetites are
        checked net. A policy takes the place of the cover in force on the same risks and costs the change in
        premium; two proposals for the same risk are not both chosen.
        The effects of the controls are estimates: each step says what share of its saving it needs to pay for
        itself (`break_even`), and `half_effect` what the plan gives if the controls only do half of what they
        are thought to.
        """
        if budget is None or budget < 0:
            raise ValidationError("budget must be 0 or more.")
        statuses = CANDIDATES if include_in_progress else ("PLANNED",)
        net = include_insurance
        ctx = self._new_ctx()
        before = ctx["state"]
        ctx.update(policies=self.policy_specs(list(before)), recovered={})
        in_force = ctx["policies"]
        pool: List[Any] = [c for c in self.repo.list(Control)
                           if c.implementation_status in statuses and self._has_effect(c, ctx["drivers"])]
        if net:
            pool += self.policy_specs(list(before), "PROPOSED")
        units = {u.id: u.to_dict() for u in self.repo.list(BusinessUnit) if not u.closed_on}

        def excess_of(c: Dict[str, Any]) -> float:
            return self._appetite_excess(c["state"], units, c["policies"] if net else None)
        chosen: List[Any] = []
        spent, steps, left_out = 0.0, [], []

        start = ctx
        dropped: List[Any] = []   # proposals that cover the same risks as one that was chosen

        def take(item: Any, v: Dict[str, Any], reason: str) -> None:
            nonlocal ctx, spent
            ctx = v["_next"]
            pool.remove(item)
            chosen.append(item)
            spent += v["first_year_cost"]
            steps.append({**{k: v[k] for k in ("id", "name", "kind", "first_year_cost", "annualised_cost", "benefit",
                                               "net_benefit", "benefit_per_cost", "risks", "replaces")},
                          "cumulative_cost": spent, "via_driver": v["driver"]["name"] if v["driver"] else None,
                          # the share of its saving a control must deliver to pay for itself (above 1: it does not)
                          "break_even": max(v["annualised_cost"], 0.0) / v["benefit"] if v["kind"] == "control" else None,
                          "reason": reason})
            if isinstance(item, Control):
                return
            for other in [x for x in pool if not isinstance(x, Control) and set(x["risk_ids"]) & set(item["risk_ids"])]:
                pool.remove(other)
                dropped.append(other)
                left_out.append({"id": other["id"], "name": other["name"], "kind": "insurance",
                                 "first_year_cost": float(other["premium"] or 0.0), "benefit": None,
                                 "net_benefit": None, "rosi": None, "budget_needed": None,
                                 "reason": f"covers the same risks as '{item['name']}'"})
        while True:
            best: Optional[Tuple[Tuple[float, float], Any, Dict[str, Any]]] = None
            for item in pool:
                v = self._candidate(item, ctx, net)
                if spent + v["first_year_cost"] > budget + 1e-9:
                    continue
                if v["benefit"] <= 0 or (v["net_benefit"] <= 0 and not (allow_net_loss and v["kind"] == "control")):
                    continue
                score = (v["net_benefit"] / v["first_year_cost"] if v["first_year_cost"] > 0 else float("inf"),
                         v["net_benefit"])
                if best is None or score > best[0]:
                    best = (score, item, v)
            if best is None:
                break
            take(best[1], best[2], "net benefit")
        # the choice above takes one at a time; with few enough to try every set, the best one within the budget is taken
        tried_all = len(pool) + len(chosen) + len(dropped) <= SEARCH_ITEMS
        if tried_all and not allow_net_loss and pool:
            everything = [*chosen, *pool, *dropped]
            sets = self._all_sets(everything, start, net)
            most = max((s for s in sets if s[0] <= budget + 1e-9), key=lambda s: (s[1], -s[0]))
            if most[1] > sum(s["net_benefit"] for s in steps) + 1e-6:
                pool, chosen, steps, spent, ctx = everything, [], [], 0.0, start
                left_out.clear()
                dropped.clear()
                rest = [everything[j] for j in most[2]]
                while rest:
                    ranked = [(self._candidate(x, ctx, net), x) for x in rest]
                    v, item = max(ranked, key=lambda f: (f[0]["net_benefit"] / f[0]["first_year_cost"]
                                                         if f[0]["first_year_cost"] > 0 else math.inf))
                    take(item, v, "net benefit")
                    rest.remove(item)
        search: Optional[Dict[str, Any]] = None
        if for_appetite and before and excess_of(ctx) > 1e-9:
            search = self._search_for_appetite([*chosen, *pool, *dropped], start, budget, net, excess_of)
            if search["chosen"] is not None:   # the best set that keeps them takes the place of the first choice
                pool, chosen, steps, spent, ctx = [*chosen, *pool, *dropped], [], [], 0.0, start
                left_out.clear()
                wanted = list(search["chosen"])
                while wanted:
                    found = [(self._candidate(x, ctx, net), x) for x in wanted]
                    v, item = max(found, key=lambda f: (f[0]["net_benefit"] / f[0]["first_year_cost"]
                                                        if f[0]["first_year_cost"] > 0 else math.inf))
                    take(item, v, "net benefit" if v["net_benefit"] > 0 else "appetite")
                    wanted.remove(item)
            excess = excess_of(ctx)
            while search["chosen"] is None and excess > 1e-9:
                pick: Optional[Tuple[float, Any, Dict[str, Any], float]] = None
                for item in pool:
                    v = self._candidate(item, ctx, net)
                    if spent + v["first_year_cost"] > budget + 1e-9 or v["benefit"] <= 0:
                        continue
                    left = excess_of(v["_next"])
                    if excess - left <= 1e-9:
                        continue
                    cost = v["first_year_cost"]
                    per_krone = (excess - left) / cost if cost > 0 else float("inf")
                    if pick is None or per_krone > pick[0]:
                        pick = (per_krone, item, v, left)
                if pick is None:
                    break
                excess = pick[3]
                take(pick[1], pick[2], "appetite")
        state = ctx["state"]
        for item in pool:
            v = self._candidate(item, ctx, net)
            first_year = v["first_year_cost"]
            over = spent + first_year > budget + 1e-9
            reason = ("no effect on the risks now" if v["benefit"] <= 0 else
                      "costs more a year than it saves" if v["net_benefit"] <= 0 and not allow_net_loss else
                      "over the budget")
            left_out.append({"id": v["id"], "name": v["name"], "kind": v["kind"], "first_year_cost": first_year,
                             "reason": reason, "benefit": v["benefit"], "net_benefit": v["net_benefit"],
                             "rosi": v["rosi"],
                             # what the budget would have to be to fund it as well
                             "budget_needed": spent + first_year if over and reason == "over the budget" else None})
        left_out.sort(key=lambda x: -(x["net_benefit"] or 0))
        contradicted = self.contradicted_residuals()
        self._mark_contradicted(steps, contradicted)
        out: Dict[str, Any] = {"contradicted_residuals": sorted(contradicted.values(),
                                                                key=lambda r: -r["after_controls"]),
               "budget": budget, "spent": spent, "chosen": steps, "left_out": left_out,
               "include_insurance": include_insurance,
               # the least that keeps every appetite: {"budget", "names", "net_benefit"}, or None when no set of
               # these does (or `complete` is False: too many to try)
               "appetite_budget": search["cheapest"] if search else None,
               "appetite_search_complete": search["complete"] if search else None,
               "every_set_tried": tried_all,
               "note": ("The set within the budget that saves the most a year net of its cost; every set was tried"
                        if tried_all and not allow_net_loss else
                        "Chosen one at a time by net benefit a year per krone of the budget, so a better set can exist "
                        "(see Best sets)") + "; a control that costs more than it saves is left out" + ("; while an appetite is breached, the set within the budget that keeps "
                                              "them all at the best net benefit is taken instead, and if there is none, "
                                              "the rest of the budget goes to what brings the risks closest to it "
                                              "per krone" if for_appetite else "") +
                       (". Savings and appetites are net of insurance" if net else "") +
                       ". Chosen with the risks as independent; when they depend on each other, the P99 and the "
                       "appetites before and after count that too."}
        worth_more = [x for x in left_out if x["reason"] == "over the budget" and (x["net_benefit"] or 0) > 0]
        if worth_more:
            best_left = worth_more[0]
            out["over_budget_but_worth_it"] = (
                f"{best_left['name']} saves {best_left['net_benefit']:,.0f} a year net, but needs a budget of "
                f"{best_left['budget_needed']:,.0f}.")
        if before:
            reports: Dict[str, Dict[str, Any]] = {}
            for key, risks in (("before", before), ("after", state)):
                reports[key] = _analyse(risks, units, self.appetites_for(None), self.objective_specs())
            tails, how = self._plan_tails(before, state, units)
            shares, unsure = self._plan_shares(state, units) if not net else ({}, None)
            for key, r in reports.items():
                appetites = (self._net_appetites(before if key == "before" else state, units,
                                                 in_force if key == "before" else ctx["policies"])
                             if net else r.get("appetite", []))
                kept = {a["id"]: a for a in tails[key].get("appetite", [])} if key in tails and not net else {}
                out[key] = {"mean": r["total"]["mean"], "p90": r["total"]["p90"], "p99": r["total"]["p99"],
                            "p99_dependent": tails[key]["total"]["p99"] if key in tails else None,
                            "appetite": [self._plan_appetite(a, kept.get(a.get("id")), shares if key == "after" else {})
                                         for a in appetites],
                            "objectives": [{"name": o["name"], "breached": bool(o["tolerance"] and
                                                                                o["tolerance"]["breached"]),
                                            "mean": o["mean"]} for o in r.get("objectives", [])]}
            out["annual_benefit"] = out["before"]["mean"] - out["after"]["mean"]
            still = [a["name"] for a in out["after"]["appetite"] if a["breached"]] + \
                    [o["name"] for o in out["after"]["objectives"] if o["breached"]]
            # the decision the board has to take: is the plan enough to be within the appetite?
            out["within_appetite_after"] = not still
            out["still_breached"] = still
            # kept at the estimates, but breached in a share of the draws when their uncertainty is counted
            out["uncertain_after"] = [{"name": a["name"], "share_breached": a["share_breached"]}
                                      for a in out["after"]["appetite"] if a["status"] == "uncertain"]
            out["dependence_note"], out["uncertainty_note"] = how, unsure
            if in_force or self.policy_specs(list(before), "PROPOSED"):
                # gross and net of the insurance before and after the plan (after it, with the policies it chose),
                # and the other proposed policies valued on top of it, as alternatives to what was left out
                values = {"before": self.insurance_values(state=before),
                          "after": self.insurance_values(state=state, in_force=ctx["policies"])}
                out["insurance"] = {
                    "premium": values["after"]["premium"],
                    **{key: {"gross": {k: v["gross"][k] for k in ("mean", "p99")},
                             "net": {k: v["net"][k] for k in ("mean", "p99")}} for key, v in values.items()},
                    "alternatives": [p for p in values["after"]["policies"] if not p["in_programme"]]}
            half = self._half_effect(chosen, steps, before, ctx, units, net, in_force)
            if half:
                out["half_effect"] = half
        return out

    def _plan_tails(self, before: Dict[str, Dict[str, Any]], after: Dict[str, Dict[str, Any]],
                    units: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
        """
        The figures before and after the plan with the drivers' variation and the correlations, simulated with the
        same draws; nothing when the risks are independent (the exact figures are right then).
        """
        pairs = self.correlation_pairs(list(before))
        varies = any(common_failure.links(r, True) or any(link["sigma"] and (link["f"] or link["i"]) for link in r.get("drivers") or [])
                     for state in (before, after) for r in state.values())
        if not (pairs or varies):
            return {}, None
        appetites = self.appetites_for(None)
        out = {key: risk_model.run_simulation(risks, units, CAP_TRIALS, CAP_SEED, True, correlations=pairs,
                                              copula=self.copula).report(appetites=appetites)
               for key, risks in (("before", before), ("after", after))}
        return out, (f"The risks depend on each other (drivers or correlations): simulated, {CAP_TRIALS:,} years, the "
                     "same draws before and after.")

    def _plan_shares(self, state: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]]
                     ) -> Tuple[Dict[str, float], Optional[str]]:
        """Per appetite, the share of the draws in which it is breached after the plan (domain/uncertainty.py)."""
        from ..domain import uncertainty
        appetites = self.appetites_for(None)
        if not appetites:
            return {}, None
        factors = {rid: uncertainty.factors(r, self._calibrated_interval(rid)) for rid, r in state.items()}
        try:
            out = uncertainty.propagate(state, factors, appetites, draws=PLAN_DRAWS, units=units)
        except (ValueError, analytic.AccuracyError) as e:
            return {}, f"The uncertainty of the estimates could not be counted: {e}"
        return {a["id"]: a["share_breached"] for a in out["appetite"]}, None

    @staticmethod
    def _plan_appetite(a: Dict[str, Any], dependent: Optional[Dict[str, Any]], shares: Dict[str, float]
                       ) -> Dict[str, Any]:
        """One appetite of the plan: breached when it is so with or without the dependence between the risks."""
        breached = bool(a["breached"] or (dependent or {}).get("breached"))
        share = shares.get(a.get("id") or "")
        return {"name": a["name"], "breached": breached, "share_breached": share,
                "status": "outside" if breached else
                "uncertain" if share is not None and share >= UNCERTAIN_SHARE else "within"}

    def _all_sets(self, items: List[Any], start: Dict[str, Any], net: bool) -> List[Tuple[float, float, Tuple[int, ...]]]:
        """Every set of these, each from the one without its last item: (first-year cost, net benefit, the items)."""
        sets: List[Tuple[float, float, Tuple[int, ...], Dict[str, Any]]] = [(0.0, 0.0, (), start)]
        for i, item in enumerate(items):
            for cost, gain, members, ctx in list(sets):
                if not isinstance(item, Control) and any(
                        not isinstance(items[j], Control) and set(items[j]["risk_ids"]) & set(item["risk_ids"])
                        for j in members):
                    continue   # two policies for the same risk are not both chosen
                v = self._candidate(item, ctx, net)
                sets.append((cost + v["first_year_cost"], gain + v["net_benefit"], (*members, i), v["_next"]))
        return [s[:3] for s in sets]

    def _search_for_appetite(self, items: List[Any], start: Dict[str, Any], budget: float, net: bool,
                             excess_of: Any) -> Dict[str, Any]:
        """
        The set of these controls and policies within the budget that keeps every appetite at the best net
        benefit ("chosen", None if there is none), and the cheapest set that keeps them whatever the budget
        ("cheapest"). Every set is tried when there are at most SEARCH_ITEMS; with more, only those that by
        themselves bring the risks closest per krone, and `complete` is False.
        """
        def closer(item: Any) -> float:
            v = self._candidate(item, start, net)
            gain = excess_of(start) - excess_of(v["_next"])
            return gain / v["first_year_cost"] if v["first_year_cost"] > 0 else (math.inf if gain > 0 else 0.0)
        complete = len(items) <= SEARCH_ITEMS
        if not complete:
            items = sorted(items, key=closer, reverse=True)[:SEARCH_ITEMS]
        # every set, each from the one without its last item: (first-year cost, net benefit, the plan's state)
        sets: List[Tuple[int, float, float, Dict[str, Any]]] = [(0, 0.0, 0.0, start)]
        for i, item in enumerate(items):
            for mask, cost, gain, ctx in list(sets):
                if not isinstance(item, Control) and any(
                        mask >> j & 1 and not isinstance(x, Control) and set(x["risk_ids"]) & set(item["risk_ids"])
                        for j, x in enumerate(items[:i])):
                    continue   # two policies for the same risk are not both chosen
                v = self._candidate(item, ctx, net)
                sets.append((mask | 1 << i, cost + v["first_year_cost"], gain + v["net_benefit"], v["_next"]))
        kept: Dict[int, bool] = {}
        only_controls = all(isinstance(x, Control) for x in items)

        def keeps(s: Tuple[int, float, float, Dict[str, Any]]) -> bool:
            if s[0] not in kept:
                # what a larger set of controls does not achieve, a part of it does not either
                kept[s[0]] = not (only_controls and any(not ok and s[0] & m == s[0] for m, ok in kept.items())) \
                    and excess_of(s[3]) <= 1e-9
            return kept[s[0]]
        if only_controls:
            keeps(max(sets, key=lambda s: s[0]))    # all of them: if that is not enough, nothing is
        best = next((s for s in sorted((s for s in sets if s[1] <= budget + 1e-9), key=lambda s: (-s[2], s[1]))
                     if keeps(s)), None)
        least = next((s for s in sorted(sets, key=lambda s: (s[1], -s[2])) if keeps(s)), None)

        def members(s: Tuple[int, float, float, Dict[str, Any]]) -> List[Any]:
            return [x for j, x in enumerate(items) if s[0] >> j & 1]
        return {"chosen": members(best) if best else None, "complete": complete,
                "cheapest": {"budget": least[1], "net_benefit": least[2],
                             "names": [x.name if isinstance(x, Control) else x["name"] for x in members(least)]}
                if least else None}

    def best_sets(self, include_insurance: bool = False) -> Dict[str, Any]:
        """
        The sets of planned controls that no other set beats: for each first-year cost, the one that saves the most a
        year net of its cost (a Pareto front). With at most SEARCH_ITEMS controls every set is tried. With more, sets
        are built one control at a time and only those not beaten so far are kept (at most FRONT_SETS), so a better
        one can be missed: `complete` is False. Each set says what its controls must deliver of their saving to pay
        (`break_even`) and whether the appetites are kept; each control in how many of the sets it is.
        """
        net = include_insurance
        ctx = self._new_ctx()
        ctx.update(policies=self.policy_specs(list(ctx["state"])), recovered={})
        items: List[Any] = [c for c in self.repo.list(Control)
                            if c.implementation_status in CANDIDATES and self._has_effect(c, ctx["drivers"])]
        if net:
            items += self.policy_specs(list(ctx["state"]), "PROPOSED")
        units = {u.id: u.to_dict() for u in self.repo.list(BusinessUnit) if not u.closed_on}
        alone = {id(x): self._candidate(x, ctx, net) for x in items}
        items = [x for x in items if alone[id(x)]["benefit"] > 0]
        items.sort(key=lambda x: -alone[id(x)]["net_benefit"] / max(alone[id(x)]["first_year_cost"], 1.0))
        complete = len(items) <= SEARCH_ITEMS
        # (first-year cost, net benefit, benefit, annualised cost, the items, the plan's state)
        sets: List[Tuple[float, float, float, float, Tuple[int, ...], Dict[str, Any]]] = [(0.0, 0.0, 0.0, 0.0, (), ctx)]
        for i, item in enumerate(items):
            for cost, gain, saved, yearly, members, state in list(sets):
                if not isinstance(item, Control) and any(
                        not isinstance(items[j], Control) and set(items[j]["risk_ids"]) & set(item["risk_ids"])
                        for j in members):
                    continue   # two policies for the same risk are not both chosen
                v = self._candidate(item, state, net)
                sets.append((cost + v["first_year_cost"], gain + v["net_benefit"], saved + v["benefit"],
                             yearly + v["annualised_cost"], (*members, i), v["_next"]))
            if not complete:
                sets = _front(sets)
                if len(sets) > FRONT_SETS:   # thinned evenly; the first and the last stay
                    sets = [sets[round(j * (len(sets) - 1) / (FRONT_SETS - 1))] for j in range(FRONT_SETS)]
        front, rows = _front(sets), []
        before: Set[int] = set()

        def name(j: int) -> str:
            x = items[j]
            return str(x.name if isinstance(x, Control) else x["name"])

        def ident(j: int) -> str:
            return str(items[j].id if isinstance(items[j], Control) else items[j]["id"])
        for cost, gain, saved, yearly, members, state in front:
            now = set(members)
            rows.append({"first_year_cost": cost, "net_benefit": gain, "benefit": saved, "annualised_cost": yearly,
                         "ids": [ident(j) for j in members], "names": sorted(name(j) for j in members),
                         "added": sorted(name(j) for j in now - before), "removed": sorted(name(j) for j in before - now),
                         "break_even": max(yearly, 0.0) / saved if saved > 0 else None,
                         "keeps_appetites": self._appetite_excess(
                             state["state"], units, state["policies"] if net else None) <= 1e-9})
            before = now
        funded = [f for f in front if f[4]]
        return {"sets": rows, "complete": complete, "considered": len(items), "include_insurance": net,
                "controls": sorted(({"id": ident(j), "name": name(j), "in_sets": sum(1 for f in funded if j in f[4]),
                                     "of": len(funded), "first_year_cost": alone[id(items[j])]["first_year_cost"],
                                     "net_benefit_alone": alone[id(items[j])]["net_benefit"]}
                                    for j in range(len(items))), key=lambda c: (-int(c["in_sets"]), str(c["name"]))),
                "note": "Chosen with the risks as independent and at the estimates of what each control does."}

    def _half_effect(self, chosen: List[Any], steps: List[Dict[str, Any]], before: Dict[str, Dict[str, Any]],
                     ctx: Dict[str, Any], units: Dict[str, Dict[str, Any]], net: bool,
                     in_force: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """What the plan gives if the chosen controls only deliver half of the reductions stated for them."""
        controls = [c for c in chosen if isinstance(c, Control)]
        if not controls:
            return None
        levels: Dict[str, float] = {}
        weaker = []
        for c in controls:
            c = replace(c, **{f: getattr(c, f) / 2 for f in ("frequency_reduction", "impact_reduction",
                                                             "driver_reduction") if getattr(c, f)})
            weaker.append(c)
            dp = self._driver_part(c, ctx["drivers"])
            if dp:
                current = levels.get(dp[0], ctx["drivers"][dp[0]].level)
                levels[dp[0]] = min(max(current * dp[1], 0.05), 20.0)
        state = self._ctx_state(levels, weaker)
        mean = sum(_eal(r) for r in state.values()) - _caps_off(state)
        saved = sum(_eal(r) for r in before.values()) - _caps_off(before) - mean
        if net:
            saved += (sum(self._recovered(p, ctx, state) for p in ctx["policies"])
                      - sum(self._recovered(p, ctx, before) for p in in_force))
        cost = sum(s["annualised_cost"] for s in steps)
        return {"benefit": saved, "annualised_cost": cost, "net_benefit": saved - cost,
                "p99": _total_p99(state), "mean": mean,
                "within_appetite": self._appetite_excess(state, units, ctx["policies"] if net else None) <= 1e-9,
                "no_longer_pays": [s["name"] for s in steps if s["break_even"] is not None
                                   and 0.5 < s["break_even"] <= 1.0]}

    def implement_control(self, control_id: str) -> Control:
        """
        Marks a planned control implemented and builds its effect into the residual
        estimates of its risks, so it is not counted twice later (recorded in the audit log).
        Where AssuranceMesh says whether a control is implemented, only the effect is built in, once,
        and when it is implemented there. While it is not concluded effective there, 0% of it is built in: the
        risks and the driver follow when the conclusion changes (services/effectiveness.py).
        """
        c = self._require(Control, control_id, "Control")
        elsewhere = self.status_kept_elsewhere()
        if elsewhere and c.implementation_status != "IMPLEMENTED":
            raise ValidationError(f"{elsewhere} says whether '{c.name}' is implemented: change it there, bring it here "
                                  "with `riskmesh sync`, and build its effect in afterwards.")
        if elsewhere and c.built_in:
            raise ValidationError(f"The effect of '{c.name}' is already built into its risks.")
        if not elsewhere and c.implementation_status not in CANDIDATES:
            raise ValidationError("Only a planned or in-progress control can be implemented.")
        drivers = {d.id: d for d in self.repo.list(Driver)}
        whole = replace(c, assurance={})          # what it does when it works
        if not self._has_effect(whole, drivers):
            raise ValidationError("The control has no effect registered; set the status by hand instead.")
        dp = self._driver_part(whole, drivers)
        counts = credit(c) > 0
        basis = f"effect of control '{c.name}' built in"
        if self._has_direct(c):
            fr, ir = self._built_effect(c, c.in_place or 0.0)
            basis += f": frequency -{fr:.0%}, loss per event -{ir:.0%}"
            if c.failure_rate:
                basis += f" (works {1 - c.failure_rate:.0%} of the time)"
        if dp:
            basis += f"; driver '{drivers[dp[0]].name}' -{(c.driver_reduction or 0.0) * credit(c):.0%}"
        if not counts:
            basis += f"; it counts 0% while it is {c.assurance['state'].replace('_', ' ')} in AssuranceMesh"
        reason = f"{self.reason} - {basis}" if self.reason else basis
        if self._has_direct(c):
            self._check_applicable(whole)
        built_in: Dict[str, Any] = {}
        with self.context(reason=reason):
            if self._has_direct(c):
                share = c.in_place or 0.0
                fr, ir = self._built_effect(c, share)
                # a risk with one estimate: it was made with the controls that are implemented now in place
                others = [x for x in self.repo.list(Control) if x.id != c.id and self._has_direct(x)
                          and x.implementation_status == "IMPLEMENTED"]
                earlier = _already_in(others)
                already = {}
                for rid in c.risk_ids:
                    r = self.repo.get(Risk, rid)
                    if r is None:
                        continue
                    single = not (r.residual_frequency or r.residual_impact or r.residual_outage_hours
                                  or any(e.get("residual_frequency") or e.get("residual_impact")
                                         for e in r.events or []))
                    here = {x.id for x in others if rid in x.risk_ids} if single else earlier.get(rid, set())
                    if here:
                        already[rid] = sorted(here)
                moved = [rid for rid in c.risk_ids if self._move_effect(rid, c, fr, ir, c.event_ids, remove=False)]
                built_in = {"frequency": fr, "impact": ir, "share": share, "risk_ids": moved,
                            "event_ids": list(c.event_ids), "date": date.today().isoformat(),
                            **({"already_in": already} if already else {})}
            if dp and elsewhere:      # says that it was done: the status does not
                built_in = {"frequency": 0.0, "impact": 0.0, "share": 0.0, "risk_ids": [], "event_ids": [],
                            "date": date.today().isoformat(), **built_in, "driver": dp[0],
                            **({} if counts else {"driver_out": True})}
            if dp and counts:  # the driver is the state of things today: the control moves it
                self._move_driver(dp[0], dp[1], c.id if elsewhere else None)
            done = self.update_control(control_id, implementation_status="IMPLEMENTED", built_in=built_in)
            # risks estimated as they are today derive their figures before controls from the implemented
            # controls, which now include this one
            for rid in c.risk_ids:
                risk = self.repo.get(Risk, rid)
                if risk is not None and risk.estimates_after_controls and risk.events:
                    self.update_risk(rid, events=risk.events)
            return done


    def status_kept_elsewhere(self) -> Optional[str]:
        """The application that says whether a control is implemented, if it is not RiskMesh ([integration])."""
        owner, fields = getattr(self, "owned", {}).get(Control.kind, (None, frozenset()))
        return owner if "implementation_status" in fields else None

    def effects_left(self) -> List[Dict[str, Any]]:
        """
        Controls that `riskmesh sync` brought in as no longer implemented, while the effect that was built in is
        still in their risks' estimates. A sync moves no figures: take_out_effects does, when a person asks for it.
        """
        risks = {r.id: r.name for r in self.repo.list(Risk)}
        drivers = {d.id: d.name for d in self.repo.list(Driver)}
        return [{"id": c.id, "name": c.name, "status": c.implementation_status,
                 "risks": [risks[i] for i in c.built_in.get("risk_ids") or [] if i in risks],
                 "driver": drivers.get(c.built_in.get("driver") or "")}
                for c in sorted(self.repo.list(Control), key=lambda c: c.name.lower())
                if c.built_in and c.implementation_status != "IMPLEMENTED"]

    def take_out_effects(self) -> List[Dict[str, Any]]:
        """Takes those effects out of the risks, as when a control here is retired. A driver's level is left: it is
        the state of things today, and may have been set since."""
        left = self.effects_left()
        for row in left:
            c = self._require(Control, row["id"], "Control")
            self._follow_control(replace(c, implementation_status="IMPLEMENTED"), c)
        return left

    # -- the effect built into the risks follows the control -------------------------------------

    def _move_driver(self, driver_id: str, k: float, control_id: Optional[str]) -> None:
        """Multiplies the driver's level by k; with control_id it can be taken back (_driver_follows)."""
        d = self._require(Driver, driver_id, "Driver")
        level = round(min(max(d.level * k, 0.05), 20.0), 6)
        self._update(Driver, driver_id, {"level": level, **(
            {"moved_by": {**d.moved_by, control_id: level / d.level}} if control_id else {})})

    def _driver_follows(self, c: Control, b: Dict[str, Any], counts: bool) -> Dict[str, Any]:
        """
        Takes a control's move of its driver back, or makes it again; the control's `built_in` afterwards. A level
        somebody has set since is left: nobody knows whether that was with the control in mind (unproven_effects
        says so).
        """
        d = self.repo.get(Driver, b.get("driver") or "")
        if d is None or counts != bool(b.get("driver_out")):
            return b
        if counts:
            if c.driver_reduction:
                self._move_driver(d.id, 1.0 - c.driver_reduction, c.id)
            return {k: v for k, v in b.items() if k != "driver_out"}
        k = d.moved_by.get(c.id)
        if not k:
            return b
        self._update(Driver, d.id, {"level": round(min(max(d.level / k, 0.05), 20.0), 6),
                                    "moved_by": {i: v for i, v in d.moved_by.items() if i != c.id}})
        return {**b, "driver_out": True}

    ESTIMATED = ("residual_frequency", "residual_impact", "residual_outage_hours")

    def _specs_after(self, risk_id: str) -> Dict[str, Any]:
        """The estimates after controls of a risk that they are entered on."""
        r = self.repo.get(Risk, risk_id)
        if r is None or (r.method and r.method != QUANTITATIVE):
            return {}
        d = r.to_dict()
        return {"events": d["events"], "residual_outage_hours": d["residual_outage_hours"]} if r.events else {
            f: d[f] for f in self.ESTIMATED}

    def _take_out(self, rid: str, c: Control, old: Tuple[float, float], event_ids: List[str]) -> Optional[Dict[str, Any]]:
        """Takes the effect out. When adding it again would not give back what was there (a chance cannot be above
        100%), what was there, to put back while the risk is left alone."""
        was = self._specs_after(rid)
        self._move_effect(rid, c, *old, event_ids, remove=True)
        now = self._specs_after(rid)
        if not was or was == now:
            return None
        r = self._require(Risk, rid, "Risk").to_dict()
        back = dec.apply_effect(r, *old, event_ids=event_ids, failure=c.failure_rate or 0.0, control=c.id)
        same = abs(_eal(back) - _eal({**r, **was})) <= 1e-6 * max(_eal(back), 1e-9)
        return None if same else {"was": was, "now": now, "effect": list(old)}

    def _put_back(self, rid: str, c: Control, new: Tuple[float, float], b: Dict[str, Any]) -> bool:
        kept = (b.get("as_it_was") or {}).get(rid)
        if kept and kept["now"] == self._specs_after(rid) and all(
                abs(x - y) < 1e-9 for x, y in zip(kept["effect"], new)):
            self.update_risk(rid, **kept["was"])
            return True
        return self._move_effect(rid, c, *new, b.get("event_ids") or [], remove=False)

    def _move_effect(self, risk_id: str, c: Control, fr: float, ir: float, event_ids: List[str],
                     remove: bool) -> bool:
        """Adds a control's effect to a risk's estimates after controls, or takes it out. False: no such risk."""
        risk = self.repo.get(Risk, risk_id)
        if risk is None or not (fr or ir):
            return risk is not None
        if risk.method and risk.method != QUANTITATIVE:
            adjustments = dict(risk.method_adjustments)
            if remove:
                entry = adjustments.pop(c.id, None)
                if entry is None or entry.get("included"):
                    return True
            else:
                adjustments[c.id] = {"name": c.name, "frequency": round(1 - fr, 8), "impact": round(1 - ir, 8),
                                     "date": date.today().isoformat(), **self._fails(c)}
            changes: Dict[str, Any] = {"method_adjustments": adjustments}
            outage = risk.residual_outage_hours or (None if remove else risk.outage_hours)
            if outage and ir:
                changes["residual_outage_hours"] = dec.change_loss(outage, ir, remove, c.failure_rate or 0.0, c.id) or outage
            self._update(Risk, risk.id, changes)
            return True
        r = dec.apply_effect(risk.to_dict(), fr, ir, remove=remove, event_ids=event_ids,
                             failure=c.failure_rate or 0.0, control=c.id)
        changes = ({"events": r["events"]} if risk.events else
                   {"residual_frequency": r["residual_frequency"], "residual_impact": r["residual_impact"]})
        if r.get("residual_outage_hours"):
            changes["residual_outage_hours"] = r["residual_outage_hours"]
        review = self._moved_priors(risk, c, (fr, ir), remove, r)
        if review:
            changes["calibration_review"] = review
        self.update_risk(risk_id, **changes)
        return True

    def _moved_priors(self, risk: Risk, c: Control, effect: Tuple[float, float], remove: bool,
                      moved: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        The risk's calibration record with the estimates from before the data (services/evidence.py) moved by the
        control as well: the next calibration then still starts from them, and the events count once.
        """
        kept = (risk.calibration_review or {}).get("priors") or {}
        d = risk.to_dict()
        fields = [f for f, v in kept.items() if same_spec(v.get("applied"), d.get(f))]
        if not fields or risk.events:
            return None
        start = self._with_effect({**d, **{f: kept[f]["prior"] for f in fields}}, c, effect, remove)

        def after(f: str) -> str:
            return f if f.startswith("residual_") else f"residual_{f}"
        return {**(risk.calibration_review or {}), "priors": {
            after(f): {"prior": start[after(f)], "applied": (
                risk_model.normalise_frequency(moved[after(f)]) or moved[after(f)]) if f.endswith("frequency")
                else moved[after(f)]} for f in fields if start.get(after(f)) and moved.get(after(f))}}

    @staticmethod
    def _fails(c: Control) -> Dict[str, float]:
        """The failure rate as an adjustment records it, when the control sometimes fails."""
        return {"failure": c.failure_rate} if c.failure_rate and 0 < c.failure_rate < 1 else {}

    @staticmethod
    def _built_effect(c: Control, share: float) -> Tuple[float, float]:
        """The effect to build in now, of a control whose part `share` was in the estimates already."""
        works = (1.0 - (c.failure_rate or 0.0)) * credit(c)
        full = (c.frequency_reduction or 0.0) * works, (c.impact_reduction or 0.0) * works
        if share <= 0:
            return full
        rest = tuple(1.0 - (1.0 - e) / (1.0 - e * share) for e in full)
        return rest[0], rest[1]

    def _follow_control(self, before: Control, after: Control) -> Control:
        """
        A control whose effect was built into its risks changed: no longer implemented (taken out), a
        new failure rate or reduction (the old effect out, the new in), or AssuranceMesh's conclusion on it (all of
        it out while it does not count, and its move of a driver too). Called by update_control, delete_control and
        a sync, as one change with it.
        """
        b = before.built_in
        if before.implementation_status != "IMPLEMENTED" or not b:
            return after
        gone = after.implementation_status != "IMPLEMENTED"
        new = (0.0, 0.0) if gone else self._built_effect(after, float(b.get("share") or 0.0))
        old = (float(b.get("frequency") or 0.0), float(b.get("impact") or 0.0))
        same = not gone and all(abs(x - y) < 1e-9 for x, y in zip(new, old))
        counts = not gone and credit(after) > 0
        # of a control kept here a driver's level is left: it is the state of things today
        moves_driver = bool(b.get("driver")) and bool(after.conclusions) and counts == bool(b.get("driver_out"))
        if same and not moves_driver:
            return after
        why = (f"control '{after.name}' is no longer implemented: its effect is taken out of its risks" if gone else
               f"control '{after.name}' changed: its effect on its risks is now frequency -{new[0]:.0%}, loss per "
               f"event -{new[1]:.0%} (was -{old[0]:.0%}, -{old[1]:.0%})")
        if not gone and credit(before) != credit(after):
            why += (f"; it is {after.assurance['state'].replace('_', ' ')} in AssuranceMesh"
                    + (" and counts by an override" if after.assurance["effective_factor_source"] == OVERRIDE else ""))
        with self.context(reason=f"{self.reason} - {why}" if self.reason else why):
            if moves_driver:
                was, b = b, self._driver_follows(after, b, counts)
                if same and b == was:
                    return after
            if same:
                return self._update(Control, after.id, {"built_in": b})
            moved, as_it_was = [], {}
            for rid in b.get("risk_ids") or []:
                if self.repo.get(Risk, rid) is not None:
                    lost = self._take_out(rid, after, old, b.get("event_ids") or [])
                    if lost and not any(new):
                        as_it_was[rid] = lost
                    if not gone and self._put_back(rid, after, new, b):
                        moved.append(rid)
                    risk = self.repo.get(Risk, rid)
                    if risk is not None and risk.estimates_after_controls and risk.events:
                        self.update_risk(rid, events=risk.events)
            kept = {} if gone else {**{k: v for k, v in b.items() if k != "as_it_was"}, "frequency": new[0],
                                    "impact": new[1], "risk_ids": moved,
                                    **({"as_it_was": as_it_was} if as_it_was else {})}
            return self._update(Control, after.id, {"built_in": kept})

    # -- controls on risks assessed with a method ---------------------------------------------

    def _check_applicable(self, c: Control) -> None:
        """Refuses an effect on the loss that a risk's distribution cannot take (it would be lost)."""
        _, ir = self._effect(c)
        for rid in c.risk_ids if ir else ():
            risk = self.repo.get(Risk, rid)
            if risk is not None and dec.scale_impact(risk.residual_impact or risk.impact, 1 - ir) is None:
                dist = (risk.residual_impact or risk.impact).get("dist")
                raise ValidationError(f"The effect on the loss cannot be built into '{risk.name}', which uses a "
                                      f"'{dist}' distribution. Change its estimate by hand and set the control's "
                                      "status, or remove the effect on the loss.")

    def _adjust(self, risk: Risk, c: Control, included: bool = False, shorten_outage: bool = False) -> None:
        """
        Records the control's effect as a visible adjustment on top of the method's figures (the
        method derives its own each time the risk is stored), or that the assessment includes it.
        """
        fr, ir = (0.0, 0.0) if included else self._effect(c)
        entry: Dict[str, Any] = {"name": c.name, "frequency": round(1 - fr, 8), "impact": round(1 - ir, 8),
                                 "date": date.today().isoformat(), **({} if included else self._fails(c))}
        if included:
            entry = {**entry, "frequency": 1.0, "impact": 1.0, "included": True}
        changes: Dict[str, Any] = {"method_adjustments": {**risk.method_adjustments, c.id: entry}}
        outage = risk.residual_outage_hours or risk.outage_hours
        if shorten_outage and outage and ir:
            changes["residual_outage_hours"] = dec.change_loss(outage, ir, failure=c.failure_rate or 0.0,
                                                               control=c.id) or outage
        self._update(Risk, risk.id, changes)

    def lost_control_effects(self) -> List[Dict[str, Any]]:
        """
        Controls implemented before adjustments existed, whose effect on a risk assessed with a
        method was lost. Found exactly, in the audit log: the entry says the effect was built
        into the risk, but its estimates did not change. Controls whose status was set by hand
        are not included, because then no effect was meant to be built in. Data imported
        without its audit log cannot be checked. Nothing is changed.
        """
        risks = {r.id: r for r in self.repo.list(Risk) if r.method and r.method != QUANTITATIVE}
        logs: Dict[str, List[AuditEntry]] = {}

        def log(entity_id: str) -> List[AuditEntry]:
            if entity_id not in logs:
                logs[entity_id] = sorted(self.repo.list(AuditEntry, entity_id=entity_id), key=lambda e: e.seq or 0)
            return logs[entity_id]

        out = []
        for c in sorted(self.repo.list(Control), key=lambda c: c.name.lower()):
            mine = [risks[rid] for rid in c.risk_ids if rid in risks]
            if not mine or c.implementation_status != "IMPLEMENTED" or not any(self._effect(c)):
                continue
            built_in = [e for e in log(c.id) if e.reason and "effect of control '" in e.reason
                        and "' built in" in e.reason
                        and ((e.changes or {}).get("implementation_status") or [None, None])[1] == "IMPLEMENTED"]
            if not built_in:
                continue
            done = built_in[-1]  # the latest time it was implemented
            for risk in mine:
                entries = log(risk.id)
                # the same operation recorded the same reason on the risk, just before the control
                attempts = [e for e in entries if e.reason == done.reason and (e.seq or 0) < (done.seq or 0)]
                if not attempts or set(attempts[-1].changes or {}) & {"residual_frequency", "residual_impact",
                                                                      "method_adjustments"}:
                    continue
                later = [e.changes or {} for e in entries if (e.seq or 0) > (attempts[-1].seq or 0)]
                if any(c.id in (ch["method_adjustments"][1] or {}) for ch in later if "method_adjustments" in ch):
                    continue  # it was decided, also if a new assessment has removed it since
                fr, ir = self._effect(c)
                row: Dict[str, Any] = {
                    "control_id": c.id, "control": c.name, "risk_id": risk.id, "risk": risk.name,
                    "method": risk.method, "implemented_at": done.timestamp, "frequency_reduction": fr,
                    "impact_reduction": ir, "reassessed_since": any(self._reassessed(ch) for ch in later)}
                try:
                    factors = {c.id: {"frequency": 1 - fr, "impact": 1 - ir, **self._fails(c)}}
                    specs = dec.adjust_specs(risk.to_dict(), factors)
                    row["expected_loss_now"] = self._own_eal(risk.to_dict())
                    row["expected_loss_with_effect"] = self._own_eal(specs)
                    row["problem"] = None
                except ValueError as e:
                    row.update(expected_loss_now=self._own_eal(risk.to_dict()), expected_loss_with_effect=None,
                               problem=str(e))
                out.append(row)
        return out

    def residual_consistency(self, tolerance: float = 0.25) -> List[Dict[str, Any]]:
        """
        Risks whose estimate after controls the implemented controls do not explain. The controls' effects
        (with their failure rates) imply a loss after controls: the loss before them times (1 - effect) of
        each, on the events they act on. Outages count with what they cost, for every method. Listed: a risk
        whose estimate is more than `tolerance` (25%) below or above that, one whose estimate after controls is
        lower than before though no implemented control acts on it, and one whose estimate after controls is
        higher than before. The drivers' levels, which move both sides, are left out.
        Only reads: an expert may know better, but should say so (explain_residual). `explained` is what was
        said, while it still holds for the figures; else None.
        """
        controls = [c for c in self.repo.list(Control)
                    if c.implementation_status == "IMPLEMENTED" and self._has_direct(c)]
        already = _already_in(controls)
        out = []
        risks = self.repo.list(Risk)
        graph = self._graph() if any(r.outage_hours or r.residual_outage_hours for r in risks) else None
        for risk in sorted(risks, key=lambda r: r.name.lower()):
            if not (risk.residual_frequency or risk.residual_impact or risk.residual_outage_hours):
                continue
            acting = [c for c in controls if risk.id in c.risk_ids and c.id not in already.get(risk.id, ())]
            try:
                d = {**risk.to_dict(), "consequences": {"terms": self.consequence_terms(risk, graph)}}
                before = risk_model.expected_annual_loss(d["frequency"], Severity.from_risk(d, False))
                after = _eal(d)
                if risk.estimates_after_controls:
                    # made with the controls in place, and the figure before them derived: what it is without those
                    # that do not count (one built in here is out of it already)
                    bare = d
                    for c in acting:
                        if not credit(c) and risk.id not in (c.built_in.get("risk_ids") or []):
                            bare = self._with_effect(bare, c, self._effect(replace(c, assurance={})), remove=True)
                else:
                    bare = {**d, "residual_frequency": None, "residual_impact": None, "residual_outage_hours": None,
                            "events": [{**e, "residual_frequency": None, "residual_impact": None}
                                       for e in d.get("events") or []]}
                    for c in acting:
                        bare = self._with_effect(bare, c, self._built_effect(c, 0.0))
                implied = _eal(bare)
            except (ValueError, KeyError, TypeError):
                continue
            if before <= 0:
                continue
            ratio = after / implied if implied > 0 else None
            if after > before * 1.05:
                verdict = "above_before"
            elif not acting:
                if after >= before * 0.95:
                    continue
                verdict = "no_control"
            elif ratio is None or 1 / (1 + tolerance) <= ratio <= 1 + tolerance:
                continue
            else:
                verdict = "lower" if ratio < 1 else "higher"
            unverified = [c.name for c in acting if not credit(c)] if verdict == "lower" else []
            said = risk.residual_explanation
            holds = said and all(abs(now - float(said.get(k) or 0.0)) <= EXPLAINED_WITHIN * now + 0.01
                                 for k, now in (("after_controls", after), ("implied_by_controls", implied)))
            out.append({
                "risk_id": risk.id, "risk": risk.name, "verdict": verdict, "explained": said if holds else None,
                "before_controls": round(before, 2), "after_controls": round(after, 2),
                "implied_by_controls": round(implied, 2), "ratio": round(ratio, 3) if ratio else None,
                "controls": [{"id": c.id, "name": c.name, "effect": [round(x, 4) for x in self._built_effect(c, 0.0)],
                              "failure_rate": c.failure_rate} for c in acting],
                "unverified": unverified,
                "explanation": "The estimate after controls is lower than the verified controls support: AssuranceMesh "
                               f"does not conclude that these work: {', '.join(unverified)}." if unverified else {
                    "above_before": "The estimate after controls is higher than the one before them: one of the two "
                                    "is wrong.",
                    "no_control": "The estimate after controls is lower than before, but no implemented control "
                                  "with an effect acts on the risk.",
                    "lower": "The estimate after controls is lower than the implemented controls explain: a "
                             "failed test or a retired control may not be in it yet.",
                    "higher": "The estimate after controls is higher than the implemented controls imply: their "
                              "effect may be overstated, or the estimate leaves them out.",
                }[verdict]})
        return out

    # -- risks with one estimate: is it from before or after their controls? ------------------------

    def uncounted_controls(self) -> List[Dict[str, Any]]:
        """
        Risks with implemented controls whose effect is not in their estimate after controls, because the risk has
        only one estimate and nobody has said what that is: the loss before the controls (count_controls builds them
        in) or with them in place (controls_in_estimate). Until then before and after are the same figure, which
        does not mean that the controls remove nothing. `said`: who told that they are in the estimate. `counts` on a
        control: whether its effect counts now (not while AssuranceMesh does not conclude that it works). Only reads.
        """
        controls = [c for c in self.repo.list(Control)
                    if c.implementation_status == "IMPLEMENTED" and self._has_direct(c) and (c.in_place or 0.0) < 1]
        already = _already_in(controls)
        counted_from_before = {rid for c in controls for rid in (c.built_in or {}).get("from_before") or []}
        out = []
        for risk in sorted(self.repo.list(Risk), key=lambda r: r.name.lower()):
            after = (risk.residual_frequency or risk.residual_impact or risk.residual_outage_hours
                     or any(e.get("residual_frequency") or e.get("residual_impact") for e in risk.events or []))
            if risk.estimates_after_controls or (after and risk.id not in counted_from_before):
                continue
            acting = [c for c in controls if risk.id in c.risk_ids and c.id not in already.get(risk.id, ())
                      and risk.id not in ((c.built_in or {}).get("risk_ids") or [])
                      and c.id not in (risk.method_adjustments or {})]
            if not acting:
                continue
            said = risk.residual_explanation or {}
            told = said if {c.id for c in acting} <= set(said.get("includes") or []) else None
            d = risk.to_dict()
            try:
                estimate = _eal(d)
                for c in acting:
                    d = self._with_effect(d, c, self._built_effect(c, c.in_place or 0.0))
                counted = _eal(d)
            except (ValueError, KeyError, TypeError):
                continue
            out.append({"risk_id": risk.id, "risk": risk.name, "estimate": round(estimate, 2),
                        "with_controls": round(counted, 2), "said": told,
                        "controls": [{"id": c.id, "name": c.name, "counts": credit(c) > 0}
                                     for c in sorted(acting, key=lambda c: c.name.lower())]})
        return out

    def _uncounted(self, risk_id: str) -> Dict[str, Any]:
        risk = self._require(Risk, risk_id, "Risk")
        row = next((r for r in self.uncounted_controls() if r["risk_id"] == risk_id), None)
        if row is None:
            raise ValidationError(f"Every implemented control with an effect on '{risk.name}' is counted already.")
        return row

    def count_controls(self, risk_id: str) -> Risk:
        """
        The risk's one estimate is the loss before its controls: builds the implemented controls' effects into its
        estimate after controls. From then on the risk follows them (a failure rate, a new effect, retired).
        """
        row = self._uncounted(risk_id)
        elsewhere = self.status_kept_elsewhere()
        drivers = {d.id: d for d in self.repo.list(Driver)}
        names = ", ".join(c["name"] for c in row["controls"])
        why = f"the estimate is from before the controls: effect built in of {names}"
        controls = [self._require(Control, c["id"], "Control") for c in row["controls"]]
        for c in controls:
            self._check_applicable(replace(c, risk_ids=[risk_id], assurance={}))
        with self.context(reason=f"{self.reason} - {why}" if self.reason else why):
            for c in controls:
                share = c.in_place or 0.0
                fr, ir = self._built_effect(c, share)
                self._move_effect(risk_id, c, fr, ir, c.event_ids, remove=False)
                was = dict(c.built_in or {})
                if not (was.get("frequency") or was.get("impact") or was.get("risk_ids")):
                    was.update(frequency=fr, impact=ir, share=share, risk_ids=[], event_ids=list(c.event_ids),
                               date=date.today().isoformat())
                dp = self._driver_part(replace(c, assurance={}), drivers)
                if dp and elsewhere and not was.get("driver"):   # its status does not say that this was done
                    was["driver"] = dp[0]
                    if credit(c):
                        self._move_driver(dp[0], dp[1], c.id)
                    else:
                        was["driver_out"] = True
                self.update_control(c.id, built_in={
                    **was, "risk_ids": [*was["risk_ids"], risk_id],
                    "from_before": [*(was.get("from_before") or []), risk_id]})
        return self._require(Risk, risk_id, "Risk")

    def controls_in_estimate(self, risk_id: str, reason: str = "") -> Risk:
        """
        The risk's one estimate was made with its implemented controls in place: no figure changes, and what the
        controls remove is not known. It holds until another control is implemented on the risk.
        """
        row = self._uncounted(risk_id)
        reason = (reason or "").strip() or "The estimate was made with these controls in place"
        if len(reason) > 2000:
            raise ValidationError("The explanation is at most 2,000 characters.")
        said = {"reason": reason, "by": self.actor, "date": date.today().isoformat(),
                "includes": [c["id"] for c in row["controls"]]}
        with self.context(reason=f"Estimate made with the controls in place: {reason}"):
            return self._update(Risk, risk_id, {"residual_explanation": said})

    def explain_residual(self, risk_id: str, reason: str) -> Risk:
        """
        Says why a risk's estimate after controls stands although the implemented controls contradict it
        (required, kept on the risk and in the audit log). The figures do not change. The explanation holds until
        the estimate, or what the controls imply, has moved by more than 5%.
        """
        reason = (reason or "").strip()
        if not reason:
            raise ValidationError("Say why the estimate after controls stands: it is recorded in the audit log.")
        if len(reason) > 2000:
            raise ValidationError("The explanation is at most 2,000 characters.")
        risk = self._require(Risk, risk_id, "Risk")
        row = next((r for r in self.residual_consistency() if r["risk_id"] == risk_id), None)
        if row is None:
            raise ValidationError(f"The implemented controls do not contradict the estimate after controls of "
                                  f"'{risk.name}', so there is nothing to explain.")
        said = {"reason": reason, "by": self.actor, "date": date.today().isoformat(),
                "after_controls": row["after_controls"], "implied_by_controls": row["implied_by_controls"]}
        with self.context(reason=f"Estimate after controls explained: {reason}"):
            return self._update(Risk, risk_id, {"residual_explanation": said})

    def contradicted_residuals(self) -> Dict[str, Dict[str, Any]]:
        """By risk id: the estimates after controls that the implemented controls contradict and nobody explained."""
        return {r["risk_id"]: r for r in self.residual_consistency() if not r["explained"]}

    @staticmethod
    def _mark_contradicted(rows: List[Dict[str, Any]], contradicted: Dict[str, Dict[str, Any]]) -> None:
        """Says on each control which of its risks have such an estimate: its value there rests on it. In place."""
        for row in rows:
            row["rests_on_contradicted"] = [r["name"] for r in row["risks"] if r["id"] in contradicted]

    @staticmethod
    def _own_eal(specs: Dict[str, Any]) -> float:
        """The risk's own expected annual loss after controls, before drivers and outages."""
        return risk_model.expected_annual_loss(specs.get("residual_frequency") or specs["frequency"],
                                               specs.get("residual_impact") or specs["impact"])

    @staticmethod
    def _reassessed(changes: Dict[str, Any]) -> bool:
        """The method or its inputs changed (not just the version of the method)."""
        if "method" in changes:
            return True
        pair: Any = changes.get("method_inputs") or ({}, {})
        before: Dict[str, Any] = dict(pair[0] or {})
        after: Dict[str, Any] = dict(pair[1] or {})
        if before and after and (before.get("method_version") or "") != (after.get("method_version") or ""):
            # an update to the current version: compared as that version takes the earlier inputs
            from ..domain import methods
            if any(m.upgraded(before) == m.upgraded(after) for m in methods.all_methods()):
                return False
        return {**before, "method_version": None} != {**after, "method_version": None}

    def resolve_lost_effect(self, control_id: str, risk_id: str, apply: bool) -> Risk:
        """
        Decides one lost effect: apply=True adds the control's current effect to the risk's figures
        after controls; apply=False records that the assessment already takes it into account.
        An outage was already shortened when the control was implemented, so it is left alone.
        """
        row = next((r for r in self.lost_control_effects()
                    if r["control_id"] == control_id and r["risk_id"] == risk_id), None)
        c, risk = self._require(Control, control_id, "Control"), self._require(Risk, risk_id, "Risk")
        if row is None:
            raise ValidationError("No lost effect of this control was found on this risk.")
        if apply and row["problem"]:
            raise ValidationError(row["problem"])
        if apply:
            basis = (f"lost effect of control '{c.name}' added: frequency -{row['frequency_reduction']:.0%}, loss per "
                     f"event -{row['impact_reduction']:.0%}; expected annual loss {row['expected_loss_now']:,.0f} -> "
                     f"{row['expected_loss_with_effect']:,.0f}")
        else:
            basis = f"control '{c.name}' is already included in the assessment"
        with self.context(reason=f"{self.reason} - {basis}" if self.reason else basis):
            self._adjust(risk, c, included=not apply)
        return self._require(Risk, risk_id, "Risk")


DECISION_WRITE_METHODS = ("implement_control", "take_out_effects", "resolve_lost_effect", "explain_residual")
