"""
Controls that share a weakness, for example because the same subcontractor operates both: when one fails, the
other tends to fail too.

Without anything said, the effects a and b of two controls on the same events combine as 1 - (1 - a)(1 - b):
they fail independently. If they always fail together, the weaker one adds nothing and the two are worth the
stronger one, max(a, b). A stated degree d from 0 to 1 lies between the two:

    combined = (1 - d) * (1 - (1 - a)(1 - b) ...) + d * max(a, b, ...)

so the result is never below the best single control and never above independent ones. The frequency and the
loss per event are combined apart: the loss is only affected when several of the controls reduce the loss.

The estimates in the register are not touched. An engine risk carries `shared`:

    {"groups": [{"id", "degree", "controls": [ids]}],   a control is in one group only
     "effects": {control id: [frequency, loss]},        average reductions, with the failure rates
     "on": {control id: [event ids]},                   the events it acts on; empty: all
     "present": [ids]}                                  the controls that work in this state of the risk

and its figures after controls are multiplied by how much less the controls remove than independent ones
would. decisions.apply_effect moves that factor when it adds a control or takes one out.
"""

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


def combined(effects: Sequence[float], degree: float) -> float:
    """The share that controls with these effects remove together, sharing a weakness to this degree (0-1)."""
    if not effects:
        return 0.0
    apart = 1.0 - math.prod(1.0 - e for e in effects)
    return (1.0 - degree) * apart + degree * max(effects)


def factor(effects: Sequence[float], degree: float) -> float:
    """How many times more is left than after independent controls: 1 or more."""
    if sum(1 for e in effects if e > 0) < 2 or degree <= 0:
        return 1.0
    return (1.0 - combined(effects, degree)) / math.prod(1.0 - e for e in effects)


def factors(shared: Dict[str, Any], present: Iterable[str]) -> Tuple[float, float]:
    """(frequency, loss) factor with these controls in place."""
    here = set(present)
    kf = ki = 1.0
    for g in shared["groups"]:
        effects = [shared["effects"][c] for c in g["controls"] if c in here and c in shared["effects"]]
        kf *= factor([e[0] for e in effects], g["degree"])
        ki *= factor([e[1] for e in effects], g["degree"])
    return kf, ki


def moved(risk: Dict[str, Any], before: Set[str], after: Set[str], skip: Sequence[str] = ()) -> Dict[str, Any]:
    """
    An engine risk whose figures after controls went from the factor with the controls `before` to the one with
    `after`. On a risk with events each event has the controls that act on it. `skip`: "frequency" or "loss" is
    left alone.
    """
    from . import events as risk_events
    from .decisions import scale_frequency, scale_impact
    shared = risk["shared"]

    def change(old: Set[str], new: Set[str]) -> Tuple[float, float]:
        (f0, i0), (f1, i1) = factors(shared, old), factors(shared, new)
        return (1.0 if "frequency" in skip else f1 / f0), (1.0 if "loss" in skip else i1 / i0)
    r = dict(risk)
    events: List[Dict[str, Any]] = r.get("events") or []
    if events:
        acts = {c: set(risk_events.chosen(events, shared["on"].get(c))) for c in before | after}
        out = events
        for e in events:
            kf, ki = change({c for c in before if e["id"] in acts[c]}, {c for c in after if e["id"] in acts[c]})
            if abs(kf - 1) > 1e-12 or abs(ki - 1) > 1e-12:
                out = risk_events.scale(out, kf, ki, [e["id"]])
        if out is not events:
            r = risk_events.with_derived(r, out)
        whole = {c for c, on in acts.items() if len(on) == len(events)}   # an outage is of the risk, not an event
        ki = change(before & whole, after & whole)[1]
    else:
        kf, ki = change(before, after)
        if abs(kf - 1) > 1e-12:
            r["residual_frequency"] = scale_frequency(r.get("residual_frequency") or r["frequency"], kf)
        if abs(ki - 1) > 1e-12:
            impact = r.get("residual_impact") or r["impact"]
            r["residual_impact"] = scale_impact(impact, ki) or impact
    outage: Optional[Dict[str, Any]] = r.get("residual_outage_hours") or r.get("outage_hours")
    if outage and abs(ki - 1) > 1e-12:
        r["residual_outage_hours"] = scale_impact(outage, ki) or outage
    return r


def with_control(risk: Dict[str, Any], control: Optional[str], effect: Tuple[float, float], remove: bool
                 ) -> Dict[str, Any]:
    """The risk after a control's own effect was added or taken out, with what it shares with the others."""
    shared = risk.get("shared")
    if not shared or not control or not any(control in g["controls"] for g in shared["groups"]):
        return risk
    before = set(shared["present"])
    if remove:
        after = before - {control}
    else:
        after = before | {control}
        if control not in before:
            shared = {**shared, "effects": {**shared["effects"], control: list(effect)}}
    out = moved({**risk, "shared": shared}, before, after)
    out["shared"] = {**shared, "present": sorted(after)}
    return out
