"""
A control kept in AssuranceMesh lowers the figures only while it is concluded there to work.

`riskmesh sync` keeps the latest conclusion in each dimension on the control (`Control.conclusions`), works out what
it means (services/control_assurance.py) and moves the figures: the effect that was built into the risks, and the
move of a driver, are taken out while the control does not count and put back when it does. An estimate somebody
entered with the control in mind cannot follow; unproven_effects() lists those, and residual_consistency
(services/decisions.py) says that they are lower than the verified controls support. A person can let an effect
count for a while with a reason and a last day (set_assurance_override), but not of a control concluded ineffective.
"""

from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from ..domain.errors import ValidationError
from ..domain.models import MAX_PROOF_AGE_DAYS, Control, Driver, Risk
from .control_assurance import (
    DIMENSION,
    EFFECTIVE,
    INEFFECTIVE,
    MAX_AGE_DAYS,
    OPERATING,
    OVERRIDE,
    PARTLY,
    STALE,
    UNASSESSED,
    assess,
    credit,
)
from .core import ServiceCore

STATE = {EFFECTIVE: "Effective", PARTLY: "Partly effective", INEFFECTIVE: "Not effective", UNASSESSED: "Not assessed",
         STALE: "Out of date"}
CONCLUSION = {"NOT_ASSESSED": "Not assessed", "EFFECTIVE": "Effective", "PARTIALLY_EFFECTIVE": "Partly effective",
              "INEFFECTIVE": "Not effective", "INSUFFICIENT_EVIDENCE": "Not enough evidence",
              "NOT_APPLICABLE": "Not applicable"}
# why a conclusion may no longer hold: what happened since, and what it rests on (AssuranceMesh's `weak_basis`)
DOUBT = {"FAILED_SINCE": "a test failed after it", "OLD_VERSION": "it is about an earlier version of the control",
         "REVIEW_OVERDUE": "it is past its review date", "TOO_OLD": "it is too old",
         "PROOF_OLD": "there is no recent proof that the control ran",
         "FAILED_TEST": "it rests on a test that failed",
         "EVIDENCE_INSUFFICIENT": "it rests on evidence that a review found insufficient",
         "EVIDENCE_NOT_REVIEWED": "it rests on evidence that nobody has reviewed",
         "EVIDENCE_EXPIRED": "it rests on evidence that had expired",
         "EVIDENCE_NOT_LINKED": "it rests on evidence that is not linked to the control",
         "NO_PERIOD": "nothing it rests on says which period it is about",
         "PERIOD_NOT_COVERED": "what it rests on does not cover the whole period",
         "DESIGN": "its design is not effective", "IMPLEMENTATION": "its implementation is not effective",
         OPERATING: "it does not work in operation"}
NOTE = ("Calculated exactly with the risks as independent and before insurance. Without: the effect taken out of the "
        "estimates after controls, but never above the estimate before controls.")
EFFECTIVENESS_WRITE_METHODS = ("set_assurance_override", "withdraw_assurance_override", "follow_assurance")


def label(conclusion: str) -> str:
    return CONCLUSION.get(conclusion, conclusion.replace("_", " ").capitalize())


class Effectiveness(ServiceCore):
    """Mixin for RiskService."""

    conclusion_max_age_days: int = MAX_AGE_DAYS
    proof_max_age_days: Dict[str, int] = MAX_PROOF_AGE_DAYS

    if TYPE_CHECKING:  # members of other service areas this one uses
        def status_kept_elsewhere(self) -> Optional[str]: ...
        def uncounted_controls(self) -> List[Dict[str, Any]]: ...
        def update_risk(self, risk_id: str, **changes: Any) -> Risk: ...
        def _follow_control(self, before: Control, after: Control) -> Control: ...
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def _new_ctx(self) -> Dict[str, Any]: ...
        def _ctx_state(self, levels: Dict[str, float], added: List[Control]) -> Dict[str, Dict[str, Any]]: ...
        @staticmethod
        def _effect(c: Control) -> Tuple[float, float]: ...
        @staticmethod
        def _built_effect(c: Control, share: float) -> Tuple[float, float]: ...
        @staticmethod
        def _with_effect(risk: Dict[str, Any], c: Control, effect: Tuple[float, float], remove: bool = False
                         ) -> Dict[str, Any]: ...

    # -- the state, and the figures that follow it -------------------------------------------------

    def _assess(self, c: Control) -> Dict[str, Any]:
        return assess(c, date.today(), self.conclusion_max_age_days, self.proof_max_age_days)

    def _assure(self, c: Control) -> Control:
        """Keeps what the control's conclusions mean today, and lets the risks and the driver follow."""
        now = self._assess(c)
        before = Control.from_dict(c.to_dict())
        if c.implementation_status != "IMPLEMENTED" and c.built_in:     # no longer in place there: as when retired here
            before = replace(before, implementation_status="IMPLEMENTED")
        elif now == c.assurance:
            return c
        if now != c.assurance:
            c = self._update(Control, c.id, {"assurance": now})
        after = self._follow_control(before, c)
        if credit(before) != credit(after):
            for rid in after.risk_ids:      # their figures before controls are derived from the controls that count
                risk = self.repo.get(Risk, rid)
                if risk is not None and risk.estimates_after_controls and risk.events:
                    self.update_risk(rid, events=risk.events)
        return after

    def follow_assurance(self) -> List[Dict[str, Any]]:
        """
        Every control kept in AssuranceMesh gets the state its conclusions give today, and the figures follow. A sync
        does this; without one it is needed when a conclusion has become too old or an override has run out. What
        changed: the control, its state and whether it counts, before and after.
        """
        out = []
        for c in sorted(self.repo.list(Control), key=lambda c: c.name.lower()):
            if not c.conclusions:
                continue
            was = c.assurance
            now = self._assure(c).assurance
            if (was.get("state"), was.get("factor")) != (now.get("state"), now.get("factor")):
                out.append({"id": c.id, "name": c.name, "state_before": was.get("state"), "state": now.get("state"),
                            "factor_before": was.get("factor"), "factor": now.get("factor")})
        return out

    def assurance_due(self) -> List[Dict[str, Any]]:
        """The controls whose state is another one today than the figures were made with (a conclusion that became too
        old, an override that ran out): the next sync, or follow_assurance, moves them. One no longer in place is in
        effects_left instead. Only reads."""
        return [{"id": c.id, "name": c.name, "state": now["state"], "factor": now["factor"]}
                for c in sorted(self.repo.list(Control), key=lambda c: c.name.lower())
                if c.assurance and (now := self._assess(c)) and now != c.assurance]

    # -- a person lets it count for a while --------------------------------------------------------

    def set_assurance_override(self, control_id: str, reason: str, expires: str) -> Control:
        """Lets the effect of a control that is not concluded effective count until and including `expires`. It ends
        before that when AssuranceMesh's conclusion changes. Not for a control concluded ineffective."""
        c = self._require(Control, control_id, "Control")
        if not c.assurance:
            raise ValidationError(f"The effect of '{c.name}' does not depend on a conclusion in AssuranceMesh: there is "
                                  "nothing to override.")
        now = self._assess(replace(c, assurance_override={}))
        if now["state"] == INEFFECTIVE:
            raise ValidationError(f"'{c.name}' is concluded not effective in AssuranceMesh. That cannot be overridden: "
                                  "assess the control again there.")
        if now["factor"]:
            raise ValidationError(f"The effect of '{c.name}' counts already.")
        reason = (reason or "").strip()
        if not reason:
            raise ValidationError("Say why the effect is to count anyway: it is recorded in the audit log.")
        if len(reason) > 2000:
            raise ValidationError("The explanation is at most 2,000 characters.")
        try:
            last = date.fromisoformat(str(expires or "").strip())
        except ValueError:
            raise ValidationError("Give the last day it counts as a date (YYYY-MM-DD).") from None
        if last <= date.today():
            raise ValidationError("The last day it counts must be after today.")
        given = {"reason": reason, "by": self.actor, "date": date.today().isoformat(), "expires": last.isoformat(),
                 "state": now["state"], "why": now["why"]}
        with self.context(reason=f"The effect of '{c.name}' counts until {last.isoformat()} although it is "
                                 f"{now['state'].replace('_', ' ')} in AssuranceMesh: {reason}"):
            return self._assure(self._update(Control, c.id, {"assurance_override": given}))

    def withdraw_assurance_override(self, control_id: str) -> Control:
        c = self._require(Control, control_id, "Control")
        if not c.assurance_override:
            raise ValidationError(f"'{c.name}' has no override.")
        with self.context(reason=f"{self.reason} - override withdrawn" if self.reason else
                          f"The override on '{c.name}' is withdrawn"):
            return self._assure(self._update(Control, c.id, {"assurance_override": {}}))

    # -- what still counts -------------------------------------------------------------------------

    def _counts_in(self, c: Control, drivers: Dict[str, Driver], uncounted: Set[Tuple[str, str]]
                   ) -> Tuple[List[str], Optional[str]]:
        """The risks whose estimate after controls has the control's effect in it, and the driver it has moved."""
        built = c.built_in or {}
        here = list(built.get("risk_ids") or [])
        followed = here if built.get("frequency") or built.get("impact") else []
        direct = [] if not any(self._effect(replace(c, assurance={}))) else [
            *followed, *(rid for rid in dict.fromkeys(c.risk_ids) if rid not in here and (rid, c.id) not in uncounted)]
        did = None if built.get("driver_out") else built.get("driver")
        return direct, did if did in drivers and c.driver_reduction else None

    def _state_without(self, base: Dict[str, Dict[str, Any]], drivers: Dict[str, Driver],
                       taken: List[Tuple[Control, List[str], Optional[str]]], already: Dict[str, Set[str]]
                       ) -> Dict[str, Dict[str, Any]]:
        """The risks as they would be without these effects."""
        from .decisions import _before_controls, _eal
        levels: Dict[str, float] = {}
        for c, _, did in taken:
            if did:
                level = levels.get(did, drivers[did].level) / (1.0 - (c.driver_reduction or 0.0))
                levels[did] = min(max(level, 0.05), 20.0)
        start = self._ctx_state(levels, []) if levels else base
        out = dict(start)
        # the estimate before controls has the effect in it too, or is derived from the one after them: no upper bound
        unbounded = {r.id for r in self.repo.list(Risk) if r.estimates_after_controls}
        for c, direct, _ in taken:
            acts = replace(c, assurance={}, event_ids=list((c.built_in or {}).get("event_ids") or c.event_ids))
            for rid in direct:
                if rid in out:
                    out[rid] = self._with_effect(out[rid], acts, self._effect(acts), remove=True)
                    if c.id in already.get(rid, ()):
                        unbounded.add(rid)
        for rid, r in out.items():
            was = start[rid]
            if r is was or rid in unbounded or not (was.get("residual_frequency") or was.get("residual_impact")):
                continue
            before = _before_controls(was)
            if _eal(r) > _eal(before):
                out[rid] = before
        return out

    def _if_they_work(self, drivers: Dict[str, Driver], base: Dict[str, Dict[str, Any]], scope: Set[str],
                      out: List[Control]) -> Optional[Dict[str, Any]]:
        """What the expected loss a year would be lower if the controls whose effect is taken out did work: for those of
        each state, and for all of them together (less than the sum, when they act on the same risks)."""
        from .decisions import _caps_off, _eal

        def loss(state: Dict[str, Dict[str, Any]]) -> float:
            mine = {i: r for i, r in state.items() if i in scope}
            return sum(map(_eal, mine.values())) - _caps_off(mine)

        def lower(controls: List[Control]) -> float:
            levels: Dict[str, float] = {}
            for c in controls:
                did = c.built_in.get("driver") if c.built_in.get("driver_out") else None
                if did in drivers:
                    levels[did] = max(levels.get(did, drivers[did].level) * (1.0 - (c.driver_reduction or 0.0)), 0.05)
            state = dict(self._ctx_state(levels, []) if levels else base)
            for c in controls:
                acts = replace(c, assurance={}, event_ids=list(c.built_in.get("event_ids") or c.event_ids))
                effect = self._built_effect(acts, float(c.built_in.get("share") or 0.0))
                for rid in c.built_in.get("risk_ids") or [] if any(effect) else ():
                    if rid in state:
                        state[rid] = self._with_effect(state[rid], acts, effect)
            return loss(base) - loss(state)
        if not out:
            return None
        by = {s: [c for c in out if c.assurance["state"] == s] for s in (UNASSESSED, STALE, PARTLY, INEFFECTIVE)}
        return {"by_state": [{"state": s, "controls": [c.name for c in cs], "lower": lower(cs)} for s, cs in by.items() if cs],
                "lower": lower(out)}

    def unproven_effects(self, unit_id: Optional[str] = None, totals: bool = True) -> Dict[str, Any]:
        """
        `controls`: the implemented controls that AssuranceMesh does not conclude to work, with their state. `counts`
        says whether the effect counts by an override. `risks`: where it is in the figures all the same, by that
        override or in an estimate somebody entered, and what they would be without it; `taken_out`: the risks where
        it counts 0%. `total`: all the risks (of the unit) without any of those effects. `in_doubt`: the controls
        concluded effective on a weak basis, or not assessed everywhere. `not_known`: implemented controls whose
        conclusions have not been read, so that they count as before. `if_they_work`: how much lower the expected loss a
        year would be if those that count 0% did work, so that a control nobody has assessed is not taken for a risk. `due`: see assurance_due. Only reads.
        totals=False: without the P99.
        """
        from .decisions import _already_in, _caps_off, _eal, _total_p99
        out: Dict[str, Any] = {"controls": [], "in_doubt": [], "not_known": [], "due": self.assurance_due(),
                               "total": None, "if_they_work": None, "note": NOTE}
        implemented = sorted((c for c in self.repo.list(Control) if c.implementation_status == "IMPLEMENTED"),
                             key=lambda c: c.name.lower())
        if self.status_kept_elsewhere():
            out["not_known"] = [c.name for c in implemented if not c.assurance and (
                c.frequency_reduction or c.impact_reduction or c.driver_reduction)]
        asked = [c for c in implemented if c.assurance]
        if not asked:
            return out
        ctx = self._new_ctx()
        base, drivers = ctx["state"], ctx["drivers"]
        already = _already_in(implemented)
        uncounted = {(r["risk_id"], c["id"]) for r in self.uncounted_controls() if not r["said"] for c in r["controls"]}
        scope = {r.id for r in self._scoped_risks(unit_id)} & set(base) if unit_id else set(base)
        taken, not_counted = [], []
        for c in asked:
            a, built = c.assurance, c.built_in or {}
            about = c.conclusions.get(OPERATING) or {}
            row = {"id": c.id, "name": c.name, "state": a["state"], "why": list(a["why"]),
                   "conclusion": about.get("conclusion") or "NOT_ASSESSED", "assessed_on": about.get("assessed_on"),
                   "period_start": about.get("period_start"), "period_end": about.get("period_end"),
                   "proven_until": about.get("proven_until"), "place": about.get("place"), "not_assessed_in": list(about.get("not_assessed_in") or []),
                   "doubts": list(dict.fromkeys(x for d in DIMENSION
                                                for x in (c.conclusions.get(d) or {}).get("doubts") or []))}
            if credit(c) and a["effective_factor_source"] != OVERRIDE:
                acts = [r for r in c.risk_ids if r in scope]
                if (row["doubts"] or row["not_assessed_in"]) and (acts or built.get("driver")):
                    out["in_doubt"].append({**row, "risks": [{"id": r, "name": base[r]["name"]} for r in acts]})
                continue
            direct, did = self._counts_in(c, drivers, uncounted)
            without = self._state_without(base, drivers, [(c, direct, did)], already) if direct or did else base
            risks = [{"id": rid, "name": base[rid]["name"], "eal": _eal(base[rid]), "eal_without": _eal(without[rid])}
                     for rid in base if rid in scope and abs(_eal(without[rid]) - _eal(base[rid])) > 1e-6]
            out_of = [] if credit(c) else [base[rid]["name"] for rid in built.get("risk_ids") or [] if rid in scope]
            moved = drivers.get(built.get("driver") or "") if built.get("driver_out") else None
            if not risks and not out_of and not (moved and not unit_id):
                continue
            if risks:
                taken.append((c, direct, did))
            if out_of or (moved and not credit(c)):
                not_counted.append(c)
            out["controls"].append({
                **row, "counts": bool(credit(c)), "risks": risks, "taken_out": out_of,
                "eal_added": sum(r["eal_without"] - r["eal"] for r in risks),
                # one it still moves (by the override, or because somebody set the level since), and one taken back
                "driver": {"id": did, "name": drivers[did].name} if did else None,
                "driver_taken_back": moved.name if moved else None,
                "override": dict(c.assurance_override) if credit(c) else None})
        out["if_they_work"] = self._if_they_work(drivers, base, scope, not_counted)
        if totals and taken:
            now = {i: r for i, r in base.items() if i in scope}
            without = {i: r for i, r in self._state_without(base, drivers, taken, already).items() if i in scope}
            out["total"] = {"eal": sum(map(_eal, now.values())) - _caps_off(now),
                            "eal_without": sum(map(_eal, without.values())) - _caps_off(without),
                            "p99": _total_p99(now), "p99_without": _total_p99(without)}
        return out
