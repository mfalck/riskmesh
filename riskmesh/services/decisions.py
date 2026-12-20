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
shows the total, the appetite and the objectives before and after. The tail
figures come from the exact analytic engine, which treats risks as
independent.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import analytic, risk_model
from ..domain import decisions as dec
from ..domain.consequences import Severity
from ..domain.errors import ValidationError
from ..domain.methods import QUANTITATIVE
from ..domain.models import AuditEntry, BusinessUnit, Control, Driver, Risk
from .core import ServiceCore

ACTIVE = ("PLANNED", "IN_PROGRESS", "IMPLEMENTED")
CANDIDATES = ("PLANNED", "IN_PROGRESS")


def _eal(risk: Dict[str, Any]) -> float:
    freq = risk.get("residual_frequency") or risk["frequency"]
    return risk_model.expected_annual_loss(freq, Severity.from_risk(risk, True))


def _total_p99(risks: Dict[str, Dict[str, Any]]) -> float:
    dist = analytic.aggregate([analytic._specs(r, True) for r in risks.values()])
    return dist.quantile(0.99)


def _limit_to_residual(valued: List[Dict[str, Any]], risks: Dict[str, Dict[str, Any]]) -> None:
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
        limited = [r for r in v["risks"] if r["id"] in factor]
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
                           "check). The P99 figures are not limited.")


class Decisions(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _state_at(self, levels: Optional[Dict[str, float]] = None) -> Dict[str, Dict[str, Any]]: ...
        def appetites_for(self, unit_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
        def objective_specs(self, risk_ids=None) -> List[Dict[str, Any]]: ...
        def update_control(self, control_id: str, **changes: Any) -> Control: ...
        def update_driver(self, driver_id: str, **changes: Any) -> Driver: ...
        def update_risk(self, risk_id: str, **changes: Any) -> Risk: ...
        def policy_specs(self, risk_ids=None, status: str = "IN_FORCE") -> List[Dict[str, Any]]: ...
        def insurance_values(self, residual: bool = True,
                             state: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]: ...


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
        in place, so the full effect (1 - e) is reached from (1 - e * in_place).
        """
        works = 1.0 - (c.failure_rate or 0.0)
        full = (c.frequency_reduction or 0.0) * works, (c.impact_reduction or 0.0) * works
        share = c.in_place or 0.0
        if c.implementation_status == "IMPLEMENTED" or share <= 0:
            return full
        rest = tuple(1.0 - (1.0 - e) / (1.0 - e * share) for e in full)
        return rest[0], rest[1]

    @staticmethod
    def _has_direct(c: Control) -> bool:
        return bool((c.frequency_reduction or c.impact_reduction) and c.risk_ids)

    @staticmethod
    def _driver_part(c: Control, drivers: Dict[str, Driver]):
        """(driver id, level multiplier) when the control improves a driver."""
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
                        state[rid] = dec.apply_effect(state[rid], *self._effect(c), event_ids=c.event_ids)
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
                    other[rid] = dec.apply_effect(other[rid], *self._effect(c), remove=implemented,
                                                  event_ids=c.event_ids)
        without, with_ = (other, state) if implemented else (state, other)
        ids = [rid for rid in state if rid in other and abs(_eal(without[rid]) - _eal(with_[rid])) > 1e-6]
        benefit = sum(_eal(without[rid]) - _eal(with_[rid]) for rid in ids)
        cost = dec.annualised_cost(c.implementation_cost, c.annual_cost, c.lifetime_years)
        out = {
            "id": c.id, "name": c.name, "status": c.implementation_status, "risk_count": len(ids),
            "risks": [{"id": rid, "name": state[rid]["name"], "eal_without": _eal(without[rid]),
                       "eal_with": _eal(with_[rid])} for rid in ids],
            "frequency_reduction": c.frequency_reduction, "impact_reduction": c.impact_reduction,
            "failure_rate": c.failure_rate, "in_place": c.in_place, "event_ids": list(c.event_ids),
            "driver": ({"id": dp[0], "name": ctx["drivers"][dp[0]].name, "reduction": c.driver_reduction}
                       if dp else None),
            "implementation_cost": c.implementation_cost, "annual_cost": c.annual_cost,
            "lifetime_years": c.lifetime_years, "annualised_cost": cost,
            "benefit": benefit, "net_benefit": benefit - cost,
            "rosi": (benefit - cost) / cost if cost > 0 else None,
            "benefit_per_cost": benefit / cost if cost > 0 else None,
            "payback_years": (c.implementation_cost or 0) / (benefit - (c.annual_cost or 0))
            if benefit > (c.annual_cost or 0) and c.implementation_cost else None,
            "_other": other,
        }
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
        drivers = ctx["drivers"]
        controls = [c for c in self.repo.list(Control) if c.implementation_status in ACTIVE]
        base = _total_p99(risks) if (tail and risks) else None
        valued = []
        for c in controls:
            if self._has_effect(c, drivers):
                v = self._value(c, ctx, tail, base)
                v.pop("_other")
                valued.append(v)
        _limit_to_residual(valued, risks)
        valued.sort(key=lambda v: v["net_benefit"], reverse=True)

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
               "total_p99": base if base is not None else (_total_p99(risks) if risks else 0.0)}
        if tail and risks and (self.policy_specs(list(risks)) or self.policy_specs(list(risks), "PROPOSED")):
            # insurance as the alternative to a control: what it recovers and does to the tail, for its premium
            out["insurance"] = self.insurance_values(state=risks)
        return out

    def _appetite_excess(self, risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]]) -> float:
        """How far the risks are outside the appetites: the sum of each appetite's worst ratio above 1."""
        r = analytic.analyse(risks, units, residual=True, appetites=self.appetites_for(None))
        return float(sum(max((a.get("worst_ratio") or 0.0) - 1.0, 0.0) for a in r.get("appetite", [])))

    def investment_plan(self, budget: float, include_in_progress: bool = True,
                        allow_net_loss: bool = False, for_appetite: bool = False) -> Dict[str, Any]:
        """
        Which planned controls to fund within `budget` (first-year cost), and what that changes. Each step
        takes the control that saves the most a year, net of its annualised cost, per krone of the budget it
        uses. A control that costs more a year than it saves is not chosen (unless allow_net_loss: it may
        still be wanted for the tail or the appetite, which is then the reason to choose it by hand). What
        is left out says why: over the budget (and what budget it would need) or a net loss.
        for_appetite: when the controls that pay for themselves leave an appetite breached, the rest of the
        budget goes to the controls that bring the risks closest to the appetite per krone, even at a net cost,
        until it is kept or nothing helps; those steps say so (reason "appetite").
        """
        if budget is None or budget < 0:
            raise ValidationError("budget must be 0 or more.")
        statuses = CANDIDATES if include_in_progress else ("PLANNED",)
        ctx = self._new_ctx()
        before = ctx["state"]
        pool = [c for c in self.repo.list(Control)
                if c.implementation_status in statuses and self._has_effect(c, ctx["drivers"])]
        chosen, spent, steps = [], 0.0, []
        while True:
            best = None
            for c in pool:
                first_year = (c.implementation_cost or 0) + (c.annual_cost or 0)
                if spent + first_year > budget + 1e-9:
                    continue
                v = self._value(c, ctx, tail=False)
                if v["benefit"] <= 0 or (v["net_benefit"] <= 0 and not allow_net_loss):
                    continue
                score = (v["net_benefit"] / first_year if first_year > 0 else float("inf"),
                         v["net_benefit"])
                if best is None or score > best[0]:
                    best = (score, c, v, first_year)
            if best is None:
                break
            _, c, v, first_year = best
            dp = self._driver_part(c, ctx["drivers"])
            if dp:
                current = ctx["levels"].get(dp[0], ctx["drivers"][dp[0]].level)
                ctx["levels"][dp[0]] = min(max(current * dp[1], 0.05), 20.0)
            if self._has_direct(c):
                ctx["added"].append(c)
            ctx["state"] = v["_other"]
            pool.remove(c)
            spent += first_year
            chosen.append(c)
            steps.append({"id": c.id, "name": c.name, "first_year_cost": first_year,
                          "annualised_cost": v["annualised_cost"], "benefit": v["benefit"],
                          "net_benefit": v["net_benefit"], "benefit_per_cost": v["benefit_per_cost"],
                          "cumulative_cost": spent, "via_driver": v["driver"]["name"] if v["driver"] else None,
                          "reason": "net benefit"})
        units_now = {u.id: u.to_dict() for u in self.repo.list(BusinessUnit) if not u.closed_on}
        if for_appetite and before:
            excess = self._appetite_excess(ctx["state"], units_now)
            while excess > 1e-9:
                pick: Optional[Tuple[float, Control, Dict[str, Any], float, float]] = None
                for c in pool:
                    first_year = (c.implementation_cost or 0) + (c.annual_cost or 0)
                    if spent + first_year > budget + 1e-9:
                        continue
                    v = self._value(c, ctx, tail=False)
                    if v["benefit"] <= 0:
                        continue
                    gain = excess - self._appetite_excess(v["_other"], units_now)
                    if gain <= 1e-9:
                        continue
                    per_krone = gain / first_year if first_year > 0 else float("inf")
                    if pick is None or per_krone > pick[0]:
                        pick = (per_krone, c, v, first_year, excess - gain)
                if pick is None:
                    break
                _, c, v, first_year, excess = pick
                dp = self._driver_part(c, ctx["drivers"])
                if dp:
                    current = ctx["levels"].get(dp[0], ctx["drivers"][dp[0]].level)
                    ctx["levels"][dp[0]] = min(max(current * dp[1], 0.05), 20.0)
                if self._has_direct(c):
                    ctx["added"].append(c)
                ctx["state"] = v["_other"]
                pool.remove(c)
                spent += first_year
                chosen.append(c)
                steps.append({"id": c.id, "name": c.name, "first_year_cost": first_year,
                              "annualised_cost": v["annualised_cost"], "benefit": v["benefit"],
                              "net_benefit": v["net_benefit"], "benefit_per_cost": v["benefit_per_cost"],
                              "cumulative_cost": spent, "via_driver": v["driver"]["name"] if v["driver"] else None,
                              "reason": "appetite"})
        state = ctx["state"]
        left_out = []
        for c in pool:
            first_year = (c.implementation_cost or 0) + (c.annual_cost or 0)
            v = self._value(c, ctx, tail=False)
            over = spent + first_year > budget + 1e-9
            reason = ("no effect on the risks now" if v["benefit"] <= 0 else
                      "costs more a year than it saves" if v["net_benefit"] <= 0 and not allow_net_loss else
                      "over the budget")
            left_out.append({"id": c.id, "name": c.name, "first_year_cost": first_year, "reason": reason,
                             "benefit": v["benefit"], "net_benefit": v["net_benefit"],
                             "rosi": v["rosi"],
                             # what the budget would have to be to fund it as well
                             "budget_needed": spent + first_year if over and reason == "over the budget" else None})
        left_out.sort(key=lambda x: -(x["net_benefit"] or 0))
        units = {u.id: u.to_dict() for u in self.repo.list(BusinessUnit) if not u.closed_on}
        out: Dict[str, Any] = {"budget": budget, "spent": spent, "chosen": steps, "left_out": left_out,
               "note": "Chosen by net benefit a year per krone of the budget; a control that costs more than it "
                       "saves is left out" + ("; then, while an appetite is breached, the rest of the budget "
                                              "goes to what brings the risks closest to it per krone"
                                              if for_appetite else "") +
                       ". Tail figures from the analytic engine (risks independent)."}
        worth_more = [x for x in left_out if x["reason"] == "over the budget" and (x["net_benefit"] or 0) > 0]
        if worth_more:
            best_left = worth_more[0]
            out["over_budget_but_worth_it"] = (
                f"{best_left['name']} saves {best_left['net_benefit']:,.0f} a year net, but needs a budget of "
                f"{best_left['budget_needed']:,.0f}.")
        if before:
            reports: Dict[str, Dict[str, Any]] = {}
            for key, risks in (("before", before), ("after", state)):
                reports[key] = analytic.analyse(risks, units, residual=True, appetites=self.appetites_for(None),
                                                objectives=self.objective_specs())
            for key, r in reports.items():
                out[key] = {"mean": r["total"]["mean"], "p90": r["total"]["p90"], "p99": r["total"]["p99"],
                            "appetite": [{"name": a["name"], "breached": a["breached"]} for a in r.get("appetite", [])],
                            "objectives": [{"name": o["name"], "breached": bool(o["tolerance"] and
                                                                                o["tolerance"]["breached"]),
                                            "mean": o["mean"]} for o in r.get("objectives", [])]}
            out["annual_benefit"] = out["before"]["mean"] - out["after"]["mean"]
            still = [a["name"] for a in out["after"]["appetite"] if a["breached"]] + \
                    [o["name"] for o in out["after"]["objectives"] if o["breached"]]
            # the decision the board has to take: is the plan enough to be within the appetite?
            out["within_appetite_after"] = not still
            out["still_breached"] = still
            if self.policy_specs(list(before)) or self.policy_specs(list(before), "PROPOSED"):
                # gross and net of the insurance in force before and after the plan, and the proposed policies
                # valued on top of the plan, as alternatives to the controls left out
                values = {key: self.insurance_values(state=risks) for key, risks in (("before", before),
                                                                                      ("after", state))}
                out["insurance"] = {
                    "premium": values["after"]["premium"],
                    **{key: {"gross": {k: v["gross"][k] for k in ("mean", "p99")},
                             "net": {k: v["net"][k] for k in ("mean", "p99")}} for key, v in values.items()},
                    "alternatives": [p for p in values["after"]["policies"] if p["status"] == "PROPOSED"]}
        return out

    def implement_control(self, control_id: str) -> Control:
        """
        Marks a planned control implemented and builds its effect into the residual
        estimates of its risks, so it is not counted twice later (recorded in the audit log).
        """
        c = self._require(Control, control_id, "Control")
        if c.implementation_status not in CANDIDATES:
            raise ValidationError("Only a planned or in-progress control can be implemented.")
        if not self._has_effect(c):
            raise ValidationError("The control has no effect registered; set the status by hand instead.")
        drivers = {d.id: d for d in self.repo.list(Driver)}
        dp = self._driver_part(c, drivers)
        basis = f"effect of control '{c.name}' built in"
        if self._has_direct(c):
            fr, ir = self._effect(c)
            basis += f": frequency -{fr:.0%}, loss per event -{ir:.0%}"
            if c.failure_rate:
                basis += f" (works {1 - c.failure_rate:.0%} of the time)"
        if dp:
            basis += f"; driver '{drivers[dp[0]].name}' -{c.driver_reduction:.0%}"
        reason = f"{self.reason} - {basis}" if self.reason else basis
        if self._has_direct(c):
            self._check_applicable(c)
        built_in: Dict[str, Any] = {}
        with self.context(reason=reason):
            if self._has_direct(c):
                fr, ir = self._effect(c)
                share = (c.in_place or 0.0) if c.implementation_status != "IMPLEMENTED" else 0.0
                moved = [rid for rid in c.risk_ids if self._move_effect(rid, c, fr, ir, c.event_ids, remove=False)]
                built_in = {"frequency": fr, "impact": ir, "share": share, "risk_ids": moved,
                            "event_ids": list(c.event_ids), "date": date.today().isoformat()}
            if dp:  # the driver is the state of things today: the control moves it
                self.update_driver(dp[0], level=round(min(max(drivers[dp[0]].level * dp[1], 0.05), 20.0), 6))
            done = self.update_control(control_id, implementation_status="IMPLEMENTED", built_in=built_in)
            # risks estimated as they are today derive their figures before controls from the implemented
            # controls, which now include this one
            for rid in c.risk_ids:
                risk = self.repo.get(Risk, rid)
                if risk is not None and risk.estimates_after_controls and risk.events:
                    self.update_risk(rid, events=risk.events)
            return done


    # -- the effect built into the risks follows the control -------------------------------------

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
                                     "date": date.today().isoformat()}
            changes: Dict[str, Any] = {"method_adjustments": adjustments}
            outage = risk.residual_outage_hours or (None if remove else risk.outage_hours)
            if outage and ir:
                changes["residual_outage_hours"] = dec.scale_impact(outage, 1 / (1 - ir) if remove else 1 - ir) or outage
            self._update(Risk, risk.id, changes)
            return True
        r = dec.apply_effect(risk.to_dict(), fr, ir, remove=remove, event_ids=event_ids)
        changes = ({"events": r["events"]} if risk.events else
                   {"residual_frequency": r["residual_frequency"], "residual_impact": r["residual_impact"]})
        if r.get("residual_outage_hours"):
            changes["residual_outage_hours"] = r["residual_outage_hours"]
        self.update_risk(risk_id, **changes)
        return True

    @staticmethod
    def _built_effect(c: Control, share: float) -> Tuple[float, float]:
        """The effect to build in now, of a control whose part `share` was in the estimates already."""
        works = 1.0 - (c.failure_rate or 0.0)
        full = (c.frequency_reduction or 0.0) * works, (c.impact_reduction or 0.0) * works
        if share <= 0:
            return full
        rest = tuple(1.0 - (1.0 - e) / (1.0 - e * share) for e in full)
        return rest[0], rest[1]

    def _follow_control(self, before: Control, after: Control) -> Control:
        """
        A control whose effect was built into its risks changed: no longer implemented (taken out), or a
        new failure rate or reduction (the old effect out, the new in). Called by update_control and
        delete_control, as one change with it.
        """
        b = before.built_in
        if before.implementation_status != "IMPLEMENTED" or not b:
            return after
        gone = after.implementation_status != "IMPLEMENTED"
        new = (0.0, 0.0) if gone else self._built_effect(after, float(b.get("share") or 0.0))
        old = (float(b.get("frequency") or 0.0), float(b.get("impact") or 0.0))
        if not gone and all(abs(x - y) < 1e-9 for x, y in zip(new, old)):
            return after
        why = (f"control '{after.name}' is no longer implemented: its effect is taken out of its risks" if gone else
               f"control '{after.name}' changed: its effect on its risks is now frequency -{new[0]:.0%}, loss per "
               f"event -{new[1]:.0%} (was -{old[0]:.0%}, -{old[1]:.0%})")
        with self.context(reason=f"{self.reason} - {why}" if self.reason else why):
            moved = []
            for rid in b.get("risk_ids") or []:
                if self._move_effect(rid, after, *old, b.get("event_ids") or [], remove=True):
                    if not gone and self._move_effect(rid, after, *new, b.get("event_ids") or [], remove=False):
                        moved.append(rid)
                    risk = self.repo.get(Risk, rid)
                    if risk is not None and risk.estimates_after_controls and risk.events:
                        self.update_risk(rid, events=risk.events)
            kept = {} if gone else {**b, "frequency": new[0], "impact": new[1], "risk_ids": moved}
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
                                 "date": date.today().isoformat()}
        if included:
            entry = {**entry, "frequency": 1.0, "impact": 1.0, "included": True}
        changes: Dict[str, Any] = {"method_adjustments": {**risk.method_adjustments, c.id: entry}}
        outage = risk.residual_outage_hours or risk.outage_hours
        if shorten_outage and outage and ir:
            changes["residual_outage_hours"] = dec.scale_impact(outage, 1 - ir) or outage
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
                    factors = {c.id: {"frequency": 1 - fr, "impact": 1 - ir}}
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
        each. Listed: a risk whose estimate is more than `tolerance` (25%) below or above that, and a risk
        whose estimate after controls is lower than before though no implemented control acts on it.
        Risks whose figures follow from events or a method are left out: their controls are built in.
        Only reads: an expert may know better, but should say so.
        """
        controls = [c for c in self.repo.list(Control)
                    if c.implementation_status == "IMPLEMENTED" and self._has_direct(c)]
        out = []
        for risk in sorted(self.repo.list(Risk), key=lambda r: r.name.lower()):
            if risk.events or (risk.method and risk.method != QUANTITATIVE):
                continue
            if not (risk.residual_frequency or risk.residual_impact):
                continue
            try:
                before = risk_model.expected_annual_loss(risk.frequency, risk.impact)
                after = self._own_eal(risk.to_dict())
            except (ValueError, KeyError, TypeError):
                continue
            if before <= 0:
                continue
            acting = [c for c in controls if risk.id in c.risk_ids]
            implied_factor = 1.0
            for c in acting:
                fr, ir = self._built_effect(c, 0.0)
                implied_factor *= (1 - fr) * (1 - ir)
            implied = before * implied_factor
            ratio = after / implied if implied > 0 else None
            if not acting:
                if after >= before * 0.95:
                    continue
                verdict = "no_control"
            elif ratio is None or 1 / (1 + tolerance) <= ratio <= 1 + tolerance:
                continue
            else:
                verdict = "lower" if ratio < 1 else "higher"
            out.append({
                "risk_id": risk.id, "risk": risk.name, "verdict": verdict,
                "before_controls": round(before, 2), "after_controls": round(after, 2),
                "implied_by_controls": round(implied, 2), "ratio": round(ratio, 3) if ratio else None,
                "controls": [{"id": c.id, "name": c.name, "effect": [round(x, 4) for x in self._built_effect(c, 0.0)],
                              "failure_rate": c.failure_rate} for c in acting],
                "explanation": {
                    "no_control": "The estimate after controls is lower than before, but no implemented control "
                                  "with an effect acts on the risk.",
                    "lower": "The estimate after controls is lower than the implemented controls explain: a "
                             "failed test or a retired control may not be in it yet.",
                    "higher": "The estimate after controls is higher than the implemented controls imply: their "
                              "effect may be overstated, or the estimate leaves them out.",
                }[verdict]})
        return out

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


DECISION_WRITE_METHODS = ("implement_control", "resolve_lost_effect")
