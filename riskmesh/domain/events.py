"""
The events under a risk.

A risk is the record that is owned and reported. It can have several kinds of events, each with
its own frequency and loss per event (and figures after controls), independent of each other:
e.g. "Compromised access" with phishing, a stolen laptop and an insider. The risk's own
`frequency` and `impact` are then derived from its events, so everything that works on a risk
(simulation, the analytic engine, controls, scenarios, scores) works on the sum of its events:

* the frequency is the sum of the events' frequencies,
* the loss of an event is a mixture of the events' losses, each weighted by its share of the
  expected number of events.

With Poisson frequencies this is exactly the sum of independently simulated events. With an
uncertain rate (negbin) the sum is a negbin with the same mean and variance, an approximation of
the same kind as in the FAIR method. An event that can happen at most once a year (bernoulli) is
not combined: use a Poisson rate instead.
"""
import uuid
from typing import Any, Dict, List, Optional

from . import risk_model

MAX_EVENTS = 50
MAX_CONSEQUENCES = 20
FIELDS = ("id", "name", "description", "frequency", "impact", "residual_frequency", "residual_impact",
          "consequences")


def _consequences(name: str, raw: Any) -> List[Dict[str, Any]]:
    """An event's consequences: several losses that happen together, e.g. recovery, lost revenue and a fine."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_CONSEQUENCES:
        raise ValueError(f"event '{name}': consequences must be a list of 1 to {MAX_CONSEQUENCES}")
    out, seen = [], set()
    for i, c in enumerate(raw, 1):
        if not isinstance(c, dict) or set(c) - {"name", "impact", "probability"}:
            raise ValueError(f"event '{name}': consequence {i} has a name, an impact and a probability")
        label = str(c.get("name") or "").strip()[:200]
        if not label or label.lower() in seen:
            raise ValueError(f"event '{name}': each consequence needs its own name")
        seen.add(label.lower())
        spec = c.get("impact")
        if not isinstance(spec, dict) or spec.get("dist") in ("mixture", "sum"):
            raise ValueError(f"event '{name}': consequence '{label}' needs an ordinary loss distribution")
        risk_model.check_impact(spec)
        p = c.get("probability", 1)
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 < float(p) <= 1:
            raise ValueError(f"event '{name}': the chance of consequence '{label}' must be above 0 and at most 1 "
                             "(the share of the events where it happens)")
        out.append({"name": label, "impact": spec, **({"probability": float(p)} if float(p) < 1 else {})})
    return out


def consequence_sum(consequences: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The loss of one event with these consequences: their sum (independent amounts that are added)."""
    if len(consequences) == 1 and consequences[0].get("probability", 1) >= 1:
        return consequences[0]["impact"]
    return {"dist": "sum", "parts": [{"name": c["name"], "impact": c["impact"],
                                      **({"probability": c["probability"]} if c.get("probability", 1) < 1 else {})}
                                     for c in consequences]}


def _rate(freq: Dict[str, Any]) -> float:
    return float(freq["rate"])


def _variance(freq: Dict[str, Any]) -> float:
    """The variance of the number of events a year."""
    m = _rate(freq)
    if freq["type"] == "negbin" and m > 0:
        return m + m * m / float(freq["shape"])
    return m


def check(events: Any) -> List[Dict[str, Any]]:
    """The events as stored: each with an id, a name and valid specs. Raises ValueError."""
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    if len(events) > MAX_EVENTS:
        raise ValueError(f"a risk can have at most {MAX_EVENTS} events")
    out: List[Dict[str, Any]] = []
    names = set()
    for i, raw in enumerate(events, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"event {i} must be an object")
        unknown = set(raw) - set(FIELDS)
        if unknown:
            raise ValueError(f"event {i}: unknown field {sorted(unknown)[0]!r}")
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ValueError(f"event {i} needs a name")
        if name.lower() in names:
            raise ValueError(f"two events are called '{name}'")
        names.add(name.lower())
        e: Dict[str, Any] = {"id": str(raw.get("id") or uuid.uuid4()), "name": name[:200]}
        if raw.get("description"):
            e["description"] = str(raw["description"])[:4000]
        for field in ("frequency", "residual_frequency"):
            spec = raw.get(field)
            if spec is None and field == "residual_frequency":
                continue
            if not isinstance(spec, dict):
                raise ValueError(f"event '{name}' needs a frequency")
            spec = risk_model.normalise_frequency(spec) or spec
            risk_model.validate_frequency(spec)
            if spec["type"] == "bernoulli":
                raise ValueError(f"event '{name}': give the frequency as a Poisson rate (events a year); "
                                 "'at most once a year' cannot be added to the other events")
            e[field] = spec
        if raw.get("consequences") is not None:
            e["consequences"] = _consequences(name, raw["consequences"])
            raw = {**raw, "impact": consequence_sum(e["consequences"])}  # the event's loss follows from them
        for field in ("impact", "residual_impact"):
            spec = raw.get(field)
            if spec is None and field == "residual_impact":
                continue
            if not isinstance(spec, dict):
                raise ValueError(f"event '{name}' needs a loss per event (impact)")
            # (after controls it can be one: the outcomes where a control works and where it fails)
            if spec.get("dist") == "mixture" and field == "impact":
                raise ValueError(f"event '{name}': the loss of one event cannot be a mixture")
            if spec.get("dist") == "sum" and field == "impact" and "consequences" not in e:
                raise ValueError(f"event '{name}': give the parts of its loss as consequences")
            risk_model.check_impact(spec)
            e[field] = spec
        out.append(e)
    ids = [e["id"] for e in out]
    if len(set(ids)) != len(ids):
        raise ValueError("two events have the same id")
    return out


def combine(events: List[Dict[str, Any]], residual: bool = False) -> Dict[str, Any]:
    """
    The frequency and loss per event of the events together. With residual=True each event's figures
    after controls are used where it has them, otherwise its figures before.
    """
    pick = [((residual and e.get("residual_frequency")) or e["frequency"],
             (residual and e.get("residual_impact")) or e["impact"], e) for e in events]
    if len(pick) == 1:
        return {"frequency": pick[0][0], "impact": pick[0][1]}
    mean = sum(_rate(f) for f, _, _ in pick)
    variance = sum(_variance(f) for f, _, _ in pick)
    frequency: Dict[str, Any] = {"type": "poisson", "rate": round(mean, 9)}
    if mean > 0 and variance > mean * (1 + 1e-9):
        frequency = risk_model.normalise_frequency(
            {"type": "negbin", "rate": round(mean, 9), "shape": round(mean * mean / (variance - mean), 9)}) or {}
    weights = [_rate(f) for f, _, _ in pick] if mean > 0 else [1.0] * len(pick)
    parts = []
    for (_, i, e), w in zip(pick, weights):
        outcomes = i["parts"] if i.get("dist") == "mixture" else [{"weight": 1.0, "impact": i}]
        whole = sum(float(p["weight"]) for p in outcomes)
        parts += [{**p, "event": e["id"], "weight": round(w * float(p["weight"]) / whole, 12)} for p in outcomes]
    impact = {"dist": "mixture", "parts": parts}
    return {"frequency": frequency, "impact": impact}


def derive(events: List[Dict[str, Any]]) -> Dict[str, Optional[Dict[str, Any]]]:
    """The risk's four specs from its events (the residual ones only if an event has figures after controls)."""
    before = combine(events)
    out: Dict[str, Optional[Dict[str, Any]]] = {"frequency": before["frequency"], "impact": before["impact"],
                                                "residual_frequency": None, "residual_impact": None}
    if any(e.get("residual_frequency") or e.get("residual_impact") for e in events):
        after = combine(events, residual=True)
        out["residual_frequency"], out["residual_impact"] = after["frequency"], after["impact"]
    return out


def apply_residual(events: List[Dict[str, Any]], frequency: Optional[Dict[str, Any]],
                   impact: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    The events with new figures after controls for the risk as a whole (e.g. a control was
    implemented): the change of the expected number of events is applied to every event, and a
    mixture loss is split back over the events it names. Raises ValueError if it cannot be split.
    """
    from .decisions import scale_frequency
    now = combine(events, residual=True)
    out = [dict(e) for e in events]
    if frequency is not None:
        old = _rate(now["frequency"])
        k = _rate(frequency) / old if old > 0 else 1.0
        if old <= 0 and _rate(frequency) > 0:
            raise ValueError("the events have no events a year after controls; change the events instead")
        for e in out:
            e["residual_frequency"] = scale_frequency(e.get("residual_frequency") or e["frequency"], k)
    if impact is not None:
        if len(out) == 1:
            out[0]["residual_impact"] = impact
        else:
            parts: Dict[Any, Dict[str, Any]] = {}
            for p in impact.get("parts", []) if impact.get("dist") == "mixture" else []:
                own = {k: v for k, v in p.items() if k != "event"}   # one outcome, or those of a failing control
                parts.setdefault(p.get("event"), {"dist": "mixture", "parts": []})["parts"].append(own)
            for eid, spec in parts.items():
                if len(spec["parts"]) == 1:
                    parts[eid] = spec["parts"][0]["impact"]
            if set(parts) != {e["id"] for e in out}:
                raise ValueError("the loss after controls of a risk with events is changed on its events")
            for e in out:
                e["residual_impact"] = parts[e["id"]]
    return out


def chosen(events: List[Dict[str, Any]], event_ids: Optional[List[str]]) -> List[str]:
    """
    The ids of the events a control acts on: those of `event_ids` that are events of this risk, or all
    of its events if it names none of them (a control on several risks may name events of only one).
    """
    own = [e["id"] for e in events]
    named = [i for i in own if i in set(event_ids or [])]
    return named or own


def scale(events: List[Dict[str, Any]], kf: float, ki: float, event_ids: Optional[List[str]] = None,
          inherent: bool = False, loss: Any = None) -> List[Dict[str, Any]]:
    """
    The events with the figures after controls (or, with inherent=True, all their figures) of the chosen
    events scaled: the expected number of events by kf and the loss per event by ki, or changed by the
    function `loss`. A loss that cannot be scaled is left as it is.
    """
    from .decisions import scale_frequency, scale_impact
    ids = set(chosen(events, event_ids))
    out = []
    for e in events:
        e = dict(e)
        if e["id"] in ids:
            pairs = (("frequency", "impact"), ("residual_frequency", "residual_impact")) if inherent else \
                (("residual_frequency", "residual_impact"),)
            for f_field, i_field in pairs:
                if inherent and not e.get(f_field):
                    continue  # no figures after controls of its own: they follow the inherent ones
                freq = e.get(f_field) or e["frequency"]
                imp = e.get(i_field) or e["impact"]
                if abs(kf - 1) > 1e-12 or not inherent:
                    e[f_field] = scale_frequency(freq, kf)
                if abs(ki - 1) > 1e-12 or not inherent:
                    e[i_field] = (loss(imp) if loss else scale_impact(imp, ki)) or imp
            if inherent and e.get("consequences") and abs(ki - 1) > 1e-12:
                e["consequences"] = [{**c, "impact": scale_impact(c["impact"], ki) or c["impact"]}
                                     for c in e["consequences"]]
        out.append(e)
    return out


def with_derived(risk: Dict[str, Any], events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """An engine risk dict with these events and the four specs derived from them."""
    out = {**risk, "events": events, **derive(events)}
    if out.get("residual_frequency") is None:  # like apply_effect: the result always has residual fields
        out["residual_frequency"], out["residual_impact"] = out["frequency"], out["impact"]
    return out
