"""
What a control is worth: its effect on the risks it mitigates, against its cost.

A control's effect is two shares: how much it reduces how often events
happen (`frequency_reduction`) and how much it reduces the loss of one event
(`impact_reduction`, which also shortens outages by the same share). Effects
of several controls on one risk multiply: two controls that each cut the
frequency by 50% leave 25%. A control that fails in some of the events leaves
the whole loss in those (see change_loss).

The effect works on the risk's current estimate (residual if it has one,
otherwise inherent):

- a planned control is valued by adding its effect: what it would save;
- an implemented control by taking its effect out: what we would lose
  without it (its residual estimate already includes it).
"""

import copy
import math
from typing import Any, Dict, List, Optional

from .risk_model import MAX_MIXTURE_PARTS, SCIPY_DISTRIBUTIONS
from .shared import with_control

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
        if spec.get("dist") not in SCIPY_DISTRIBUTIONS:
            return None
        # every one of these has a location and a scale: k times both is k times the loss
        params = dict(spec.get("params") or {})
        return {**spec, "params": {**params, "loc": float(params.get("loc", 0.0)) * k,
                                   "scale": float(params.get("scale", 1.0)) * k}}
    return {**spec, **{key: round(float(spec[key]) * k, 4) for key in keys}}


def change_loss(spec: Dict[str, Any], reduction: float, remove: bool = False, failure: float = 0.0,
                control: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    A loss (or outage) spec with a control's effect added, or taken out; None if it cannot be scaled.
    `reduction` is the average one, over the events where the control works and those where it fails.

    A control that fails in a share `failure` of the events leaves the whole loss in those: the spec becomes a
    mixture of the reduced loss and the full one, not the full one times the average (which has the same mean
    but too thin a tail). The outcomes where it fails name it in `failed`, so taking it out later gives back
    exactly what was there. Where that is not known (an estimate made by hand with the control in place), the
    average is undone. With more than MAX_MIXTURE_PARTS outcomes the average is used.
    """
    parts: List[Dict[str, Any]] = spec["parts"] if spec.get("dist") == "mixture" else [{"weight": 1.0, "impact": spec}]
    if remove:
        full = [p for p in parts if control and control in (p.get("failed") or [])]
        if full:
            k = sum(float(p["weight"]) for p in parts) / sum(float(p["weight"]) for p in full)
            return _outcomes([_failed({**p, "weight": round(float(p["weight"]) * k, 12)},
                                      [c for c in p["failed"] if c != control]) for p in full], spec)
        return scale_impact(spec, 1.0 / (1.0 - reduction)) if reduction else spec
    if not reduction:
        return spec
    if not (control and 0 < failure < 1) or 2 * len(parts) > MAX_MIXTURE_PARTS:
        return scale_impact(spec, 1.0 - reduction)
    out = []
    for p in parts:
        reduced = scale_impact(p["impact"], max(1.0 - reduction / (1.0 - failure), 0.0))
        if reduced is None:
            return None
        w = float(p["weight"])
        out += [{**p, "weight": round(w * (1.0 - failure), 12), "impact": reduced},
                _failed({**p, "weight": round(w * failure, 12)}, [*(p.get("failed") or []), control])]
    return _outcomes(out, spec)


def _failed(part: Dict[str, Any], controls: List[str]) -> Dict[str, Any]:
    out = {k: v for k, v in part.items() if k != "failed"}
    return {**out, "failed": controls} if controls else out


def _outcomes(parts: List[Dict[str, Any]], spec: Dict[str, Any]) -> Dict[str, Any]:
    """The mixture of these parts, or the loss itself when there is one that says nothing more."""
    if len(parts) == 1 and not set(parts[0]) - {"weight", "impact"}:
        return parts[0]["impact"]
    return {**(spec if spec.get("dist") == "mixture" else {}), "dist": "mixture", "parts": parts}


def apply_effect(risk: Dict[str, Any], frequency_reduction: float, impact_reduction: float,
                 remove: bool = False, event_ids: Optional[List[str]] = None, failure: float = 0.0,
                 control: Optional[str] = None) -> Dict[str, Any]:
    """_apply_effect; and what the risk's controls lose in a year they fail together follows (common_failure.py)."""
    def change(r: Dict[str, Any]) -> Dict[str, Any]:
        return _apply_effect(r, frequency_reduction, impact_reduction, remove, event_ids, failure, control)
    if not risk.get("failures"):
        return change(risk)
    from .common_failure import changed
    return changed(risk, control, (frequency_reduction or 0.0, impact_reduction or 0.0), failure, event_ids, remove, change)


def _apply_effect(risk: Dict[str, Any], frequency_reduction: float, impact_reduction: float,
                  remove: bool, event_ids: Optional[List[str]], failure: float,
                  control: Optional[str]) -> Dict[str, Any]:
    """
    A copy of an engine risk dict whose current (residual) estimate has the effect added,
    or taken out with remove=True. The result always has residual fields. On a risk with events
    the effect works on the events in event_ids (all of them if it names none of the risk's
    events), and the risk's figures are derived from its events again. The reductions are averages;
    `failure` (the share of the events in which the control `control` fails): see change_loss. What the
    control shares with the others on the risk (`shared`, domain/shared.py) follows.
    """
    r = copy.deepcopy(risk)
    kf = 1.0 - (frequency_reduction or 0.0)
    ir = impact_reduction or 0.0
    if remove:
        kf = 1.0 / kf

    def loss(spec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return change_loss(spec, ir, remove, failure, control)
    if r.get("events"):
        from . import events as risk_events
        r = risk_events.with_derived(r, risk_events.scale(r["events"], kf, 1.0, event_ids, loss=loss if ir else None))
        outage = r.get("residual_outage_hours") or r.get("outage_hours")
        if outage and ir and set(risk_events.chosen(r["events"], event_ids)) == {e["id"] for e in r["events"]}:
            r["residual_outage_hours"] = loss(outage) or outage
        return with_control(r, control, (frequency_reduction or 0.0, ir), remove)
    freq = r.get("residual_frequency") or r["frequency"]
    impact = r.get("residual_impact") or r["impact"]
    r["residual_frequency"] = scale_frequency(freq, kf) if kf != 1.0 else freq
    r["residual_impact"] = (loss(impact) if ir else impact) or impact
    outage = r.get("residual_outage_hours") or r.get("outage_hours")
    if outage and ir:
        r["residual_outage_hours"] = loss(outage) or outage
    return with_control(r, control, (frequency_reduction or 0.0, ir), remove)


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
        q = a.get("failure")
        if q is not None and (isinstance(q, bool) or not isinstance(q, (int, float)) or not 0 <= q < 1):
            raise ValueError("The failure rate of a control adjustment must be from 0 and below 1.")
        if a.get("included") and (a["frequency"] != 1 or a["impact"] != 1):
            raise ValueError("A control that is already included in the assessment cannot change it as well.")
    return dict(adjustments or {})


def adjust_specs(specs: Dict[str, Any], adjustments: Dict[str, Any]) -> Dict[str, Any]:
    """A method's specs with the control adjustments put on the figures after controls."""
    kf = math.prod(float(a["frequency"]) for a in adjustments.values())
    if kf == 1 and all(float(a["impact"]) == 1 for a in adjustments.values()):
        return specs
    freq = specs.get("residual_frequency") or specs["frequency"]
    impact = specs.get("residual_impact") or specs["impact"]
    for cid, a in adjustments.items():
        scaled = change_loss(impact, 1.0 - float(a["impact"]), failure=float(a.get("failure") or 0.0), control=cid)
        if scaled is None:
            raise ValueError("The effect of a control on the loss cannot be applied to a "
                             f"'{impact.get('dist')}' distribution.")
        impact = scaled
    return {**specs, "residual_frequency": scale_frequency(freq, kf), "residual_impact": impact}


def annualised_cost(implementation_cost: Optional[float], annual_cost: Optional[float],
                    lifetime_years: float) -> float:
    return (annual_cost or 0.0) + (implementation_cost or 0.0) / max(lifetime_years or 1.0, 1e-9)


def events_a_year(risk: Dict[str, Any]) -> float:
    """How often the risk happens a year on average, after controls."""
    f = risk.get("residual_frequency") or risk["frequency"]
    return float(f[FREQ_KEYS[f["type"]]])


def needed_frequency(annual_cost: float, saved_per_event: float) -> Optional[float]:
    """
    The events a year at which an investment just pays for itself: what it costs a year over what it saves each
    time. For a rare and large event this turns the question around: not how likely it is, which few data can
    say, but how likely it must be before the money is well spent. None when it saves nothing.
    """
    return annual_cost / saved_per_event if saved_per_event > 0 else None


def how_often(events: Optional[float]) -> str:
    """0.025 -> "every 40 years"; two significant digits, as precise as such a figure can be."""
    if events is None:
        return ""
    if events <= 0:
        return "never"
    if 0.95 < events < 1.05:
        return "once a year"
    if events > 0.95:
        return f"{float(f'{events:.2g}'):g} times a year"
    return f"every {float(f'{1 / events:.2g}'):,.0f} years" if events < 0.095 else \
        f"every {float(f'{1 / events:.2g}'):g} years"
