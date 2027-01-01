"""
Failures that hit several risks in the same year: what several controls rest on, such as one subcontractor or one
platform, stops working, and for that year none of them helps on any risk.

A shared weakness with a stated chance of failing in a year (models.SharedWeakness.chance) is a cause that either
happens in a year or does not. With chance p, in a year it happens each risk has the events and losses it would have
without those controls: its frequency times exp(f) and its losses times exp(i), for every risk in the same year. A
failure is taken to last the whole year.

The estimates after controls are what a year looks like when the controls work, so the failures come on top: the
expected loss rises by p times what the controls remove, and the bad years rise more, because the risks get worse
together. An engine risk carries `failures`:

    {"groups": [{"id", "chance", "controls": {control id: {"effect": [frequency, loss], "failure_rate", "events"}},
                 "present": [ids]}],        the controls whose effect is in the risk's figures now
     "bounded": bool,                       without them, the risk is not worse than its estimate before controls
     "links": [{"id", "p", "f", "i"}],      what the engines use, as they use a driver's link
     "kf", "ki"}                            what the figures after controls were multiplied by

Its figures after controls are the averages over all years, so the expected loss is right in every calculation, also
one that leaves the dependence between the risks out. In the engines a link's multipliers have mean 1, as a driver's.
Only the figures after controls are affected.
"""

import math
from typing import Any, Callable, Dict, List, Optional, Tuple

PREFIX = "failure:"        # a link's id, so that it is never taken for a driver's


def links(risk: Dict[str, Any], residual: bool) -> List[Dict[str, Any]]:
    """The failures that move the risk, none before controls."""
    return list((risk.get("failures") or {}).get("links") or []) if residual else []


def varies(risk: Dict[str, Any], residual: bool = True) -> bool:
    """Whether the risk's figures differ from year to year by a driver or a failure, together with other risks'."""
    return any(float(x.get("sigma") or 0) > 0 for x in risk.get("drivers") or []) or bool(links(risk, residual))


def means(link: Dict[str, Any]) -> Tuple[float, float]:
    """The average over the years of the frequency multiplier, and of the loss multiplier per event."""
    p, f, i = float(link["p"]), float(link["f"]), float(link["i"])
    kf = 1.0 + p * math.expm1(f)
    return kf, (1.0 + p * math.expm1(f + i)) / kf


def multipliers(link: Dict[str, Any], failed: Any) -> Tuple[Any, Any]:
    """The logs of the multipliers on frequency and loss where `failed` is 1 or 0 (numbers or arrays), mean 1."""
    kf, ki = means(link)
    return float(link["f"]) * failed - math.log(kf), float(link["i"]) * failed - math.log(ki)


def _scaled(risk: Dict[str, Any], kf: float, ki: float) -> Optional[Dict[str, Any]]:
    """The risk with its figures after controls scaled; None when its loss cannot be."""
    from . import events as risk_events
    from .decisions import scale_frequency, scale_impact
    if abs(kf - 1) <= 1e-12 and abs(ki - 1) <= 1e-12:
        return dict(risk)
    r = dict(risk)
    if r.get("events"):
        if abs(ki - 1) > 1e-12 and any(scale_impact(e.get("residual_impact") or e["impact"], ki) is None
                                       for e in r["events"]):
            return None
        r = risk_events.with_derived(r, risk_events.scale(r["events"], kf, ki))
    else:
        r["residual_frequency"] = scale_frequency(r.get("residual_frequency") or r["frequency"], kf)
        impact = r.get("residual_impact") or r["impact"]
        r["residual_impact"] = scale_impact(impact, ki) if abs(ki - 1) > 1e-12 else impact
        if r["residual_impact"] is None:
            return None
    outage = r.get("residual_outage_hours") or r.get("outage_hours")
    if outage and abs(ki - 1) > 1e-12:
        r["residual_outage_hours"] = scale_impact(outage, ki)
        if r["residual_outage_hours"] is None:
            return None
    return r


def _figures(risk: Dict[str, Any]) -> Tuple[float, float]:
    """(events a year, expected loss a year) after controls."""
    from .consequences import Severity
    from .risk_model import expected_annual_loss
    from .tolerance import events_a_year
    freq = risk.get("residual_frequency") or risk["frequency"]
    return events_a_year(freq), expected_annual_loss(freq, Severity.from_risk(risk, True))


def attach(risk: Dict[str, Any], groups: List[Dict[str, Any]], bounded: bool) -> Dict[str, Any]:
    """The engine risk (without failures) with these on it."""
    from .consequences import Severity
    from .decisions import apply_effect
    from .risk_model import expected_annual_loss
    events, loss = _figures(risk)
    found: List[Dict[str, Any]] = []
    for g in groups:
        without = risk
        for c in g["present"]:
            how = g["controls"][c]
            less_often, smaller = how["effect"]
            without = apply_effect(without, less_often, smaller, remove=True, event_ids=how["events"],
                                   failure=how["failure_rate"], control=c)
        if without is risk or not (events > 0 and loss > 0):
            continue
        more_events, more_loss = _figures(without)
        f = math.log(more_events / events)
        link = {"id": PREFIX + g["id"], "p": float(g["chance"]), "f": f, "i": math.log(more_loss / loss) - f}
        if abs(link["f"]) > 1e-12 or abs(link["i"]) > 1e-12:
            found.append(link)
    worse = sum(x["f"] + x["i"] for x in found)
    if bounded and worse > 0:
        before = expected_annual_loss(risk["frequency"], Severity.from_risk(risk, False))
        most = math.log(before / loss) if before > loss else 0.0
        if worse > most:    # all failing at once is no worse than having no controls
            found = [{**x, "f": x["f"] * most / worse, "i": x["i"] * most / worse} for x in found]

    def averages() -> Tuple[float, float]:
        each = [means(x) for x in found]
        return math.prod(k for k, _ in each), math.prod(k for _, k in each)
    kf, ki = averages()
    out = _scaled(risk, kf, ki)
    if out is None:         # a loss that cannot be scaled: the whole failure is put on the frequency
        found = [{**x, "f": x["f"] + x["i"], "i": 0.0} for x in found]
        kf, ki = averages()
        out = _scaled(risk, kf, ki) or dict(risk)
    out["failures"] = {"groups": groups, "bounded": bounded, "links": found, "kf": kf, "ki": ki}
    return out


def detached(risk: Dict[str, Any]) -> Dict[str, Any]:
    """The engine risk as it is in a year when nothing fails."""
    was = risk["failures"]
    out = _scaled(risk, 1.0 / was["kf"], 1.0 / was["ki"]) or dict(risk)
    out.pop("failures", None)
    return out


def changed(risk: Dict[str, Any], control: Optional[str], effect: Tuple[float, float], failure: float,
            event_ids: Optional[List[str]], remove: bool,
            change: Callable[[Dict[str, Any]], Dict[str, Any]]) -> Dict[str, Any]:
    """The risk after `change` added a control's effect or took it out: what fails with the others follows."""
    was = risk["failures"]
    groups = []
    for g in was["groups"]:
        if control in g["controls"]:
            here = [c for c in g["present"] if c != control]
            if not remove:
                how = {"effect": list(effect), "failure_rate": failure, "events": list(event_ids or [])}
                g = {**g, "controls": {**g["controls"], control: how}}
                here = sorted([*here, str(control)])
            g = {**g, "present": here}
        groups.append(g)
    return attach(change(detached(risk)), groups, was["bounded"])
