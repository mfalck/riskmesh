"""
What a control is worth: its effect on the risks it mitigates, against its cost.

A control's effect is two shares: how much it reduces how often events
happen (`frequency_reduction`) and how much it reduces the loss of one event
(`impact_reduction`, which also shortens outages by the same share). Effects
of several controls on one risk multiply: two controls that each cut the
frequency by 50% leave 25%.

The effect works on the risk's current estimate (residual if it has one,
otherwise inherent):

- a planned control is valued by adding its effect: what it would save;
- an implemented control by taking its effect out: what we would lose
  without it (its residual estimate already includes it).
"""

import copy
import math
from typing import Any, Dict, List, Optional

FREQ_KEYS = {"poisson": "rate", "bernoulli": "p", "negbin": "rate"}
SCALE_KEYS = {"lognorm_p10_p90": ("p10", "p90"), "lognorm_min_p50_p90": ("min", "p50", "p90"),
              "lognorm_percentiles": ("min", "low", "high"), "pert": ("min", "mode", "max"),
              "triangular": ("min", "mode", "max"), "uniform": ("min", "max"), "fixed": ("value",)}


def scale_frequency(spec: Dict[str, Any], k: float) -> Dict[str, Any]:
    key = FREQ_KEYS[spec["type"]]
    value = float(spec[key]) * k
    if spec["type"] == "bernoulli":
        value = min(value, 1.0)
    out = {**spec, key: round(value, 8)}
    if spec["type"] == "negbin" and spec.get("rate_p90") is not None:
        out["rate_p90"] = round(float(spec["rate_p90"]) * k, 8)  # same shape: the whole rate scales
    return out


def scale_impact(spec: Dict[str, Any], k: float) -> Optional[Dict[str, Any]]:
    """The loss spec times k, or None for a distribution that cannot be scaled this way."""
    if spec.get("dist") == "primary_secondary":
        primary, secondary = scale_impact(spec["primary"], k), scale_impact(spec["secondary"], k)
        return {**spec, "primary": primary, "secondary": secondary} if primary and secondary else None
    if spec.get("dist") in ("mixture", "sum"):
        parts = [{**p, "impact": scale_impact(p["impact"], k)} for p in spec["parts"]]
        return {**spec, "parts": parts} if all(p["impact"] for p in parts) else None
    if spec.get("dist") == "spliced":  # every amount scales; the shape and the tail's share stay
        body = scale_impact(spec["body"], k)
        return {**spec, "body": body, "threshold": round(float(spec["threshold"]) * k, 4),
                "scale": round(float(spec["scale"]) * k, 4)} if body else None
    keys = SCALE_KEYS.get(str(spec.get("dist")))
    if not keys:
        return None
    return {**spec, **{key: round(float(spec[key]) * k, 4) for key in keys}}


def apply_effect(risk: Dict[str, Any], frequency_reduction: float, impact_reduction: float,
                 remove: bool = False, event_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    A copy of an engine risk dict whose current (residual) estimate has the effect added,
    or taken out with remove=True. The result always has residual fields. On a risk with events
    the effect works on the events in event_ids (all of them if it names none of the risk's
    events), and the risk's figures are derived from its events again.
    """
    r = copy.deepcopy(risk)
    kf = 1.0 - (frequency_reduction or 0.0)
    ki = 1.0 - (impact_reduction or 0.0)
    if remove:
        kf, ki = 1.0 / kf, 1.0 / ki
    if r.get("events"):
        from . import events as risk_events
        r = risk_events.with_derived(r, risk_events.scale(r["events"], kf, ki, event_ids))
        outage = r.get("residual_outage_hours") or r.get("outage_hours")
        if outage and ki != 1.0 and set(risk_events.chosen(r["events"], event_ids)) == {e["id"] for e in r["events"]}:
            r["residual_outage_hours"] = scale_impact(outage, ki) or outage
        return r
    freq = r.get("residual_frequency") or r["frequency"]
    impact = r.get("residual_impact") or r["impact"]
    r["residual_frequency"] = scale_frequency(freq, kf) if kf != 1.0 else freq
    scaled = scale_impact(impact, ki) if ki != 1.0 else impact
    r["residual_impact"] = scaled or impact
    outage = r.get("residual_outage_hours") or r.get("outage_hours")
    if outage and ki != 1.0:
        r["residual_outage_hours"] = scale_impact(outage, ki) or outage
    return r


def check_adjustments(adjustments: Any) -> Dict[str, Any]:
    """Control adjustments on a risk assessed with a method, checked (ValueError with a plain message)."""
    if not isinstance(adjustments or {}, dict):
        raise ValueError("method_adjustments must be an object with the control ids as keys.")
    for a in (adjustments or {}).values():
        if not isinstance(a, dict):
            raise ValueError("Each control adjustment needs a frequency and an impact factor.")
        for f in ("frequency", "impact"):
            v = a.get(f)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 1:
                raise ValueError(f"The {f} factor of a control adjustment must be above 0 and at most 1.")
        if a.get("included") and (a["frequency"] != 1 or a["impact"] != 1):
            raise ValueError("A control that is already included in the assessment cannot change it as well.")
    return dict(adjustments or {})


def adjust_specs(specs: Dict[str, Any], adjustments: Dict[str, Any]) -> Dict[str, Any]:
    """A method's specs with the control adjustments multiplied onto the figures after controls."""
    kf = math.prod(float(a["frequency"]) for a in adjustments.values())
    ki = math.prod(float(a["impact"]) for a in adjustments.values())
    if kf == 1 and ki == 1:
        return specs
    freq = specs.get("residual_frequency") or specs["frequency"]
    impact = specs.get("residual_impact") or specs["impact"]
    scaled = impact if ki == 1 else scale_impact(impact, ki)
    if scaled is None:
        raise ValueError(f"The effect of a control on the loss cannot be applied to a '{impact.get('dist')}' distribution.")
    return {**specs, "residual_frequency": scale_frequency(freq, kf), "residual_impact": scaled}


def annualised_cost(implementation_cost: Optional[float], annual_cost: Optional[float],
                    lifetime_years: float) -> float:
    return (annual_cost or 0.0) + (implementation_cost or 0.0) / max(lifetime_years or 1.0, 1e-9)
