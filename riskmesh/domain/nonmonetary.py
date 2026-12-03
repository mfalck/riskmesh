"""
Consequences that are not money: safety, environment, reputation and the like.

Each kind has a scale (models.ConsequenceScale) with a written description of each level and the
amount the organisation would be willing to pay to avoid a consequence at that level. The amount
rises by a fixed factor from level to level: base_amount * factor ** (level - 1).

A risk states such consequences as {"scale_id", "level", "probability"}: the consequence at that
level happens in this share of the risk's events. The expected annual amount is then

    events per year * probability * amount

It is a separate figure. The economic loss (simulation, tail, analytic engine) is never changed,
and reports show the economic loss and the total including these amounts side by side, so the
penalty is never mistaken for money that is lost.
"""

import math
from typing import Any, Dict, Iterable, List, Mapping, Optional

MAX_LEVELS = 10
NOTE = ("Amounts the organisation would be willing to pay to avoid consequences that are not money "
        "(e.g. safety, environment, reputation). They are not losses: the economic figures do not include "
        "them, and the total including them is shown separately.")


def amount(base_amount: float, factor: float, level: int) -> float:
    """What the organisation would pay to avoid a consequence at this level (level 1 is the lowest)."""
    return float(base_amount) * float(factor) ** (int(level) - 1)


def check_scale(levels: Any, base_amount: Any, factor: Any) -> List[str]:
    """The scale's level descriptions, cleaned; ValueError says what is wrong."""
    if not isinstance(levels, list) or not 2 <= len(levels) <= MAX_LEVELS:
        raise ValueError(f"a scale needs between 2 and {MAX_LEVELS} levels, each with a description")
    texts = [str(t).strip() if t is not None else "" for t in levels]
    if not all(texts):
        raise ValueError("every level needs a written description")
    for name, value in (("base_amount", base_amount), ("factor", factor)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name} must be a number")
    if base_amount <= 0:
        raise ValueError("base_amount must be above 0")
    if factor <= 1:
        raise ValueError("factor must be above 1, so each level costs more than the one below")
    return texts


def check_entries(entries: Any) -> List[Dict[str, Any]]:
    """A risk's consequences that are not money, cleaned; ValueError says what is wrong."""
    if not isinstance(entries, list):
        raise ValueError("non_monetary must be a list")
    out: List[Dict[str, Any]] = []
    seen = set()
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            raise ValueError(f"non-monetary consequence {n} must be an object")
        unknown = set(e) - {"scale_id", "level", "probability"}
        if unknown:
            raise ValueError(f"non-monetary consequence {n}: unknown field(s) {', '.join(sorted(unknown))}")
        scale_id, level, p = e.get("scale_id"), e.get("level"), e.get("probability")
        if not isinstance(scale_id, str) or not scale_id:
            raise ValueError(f"non-monetary consequence {n} needs a scale_id")
        if scale_id in seen:
            raise ValueError("a risk can have only one consequence on each scale; give the level it reaches "
                             "and how likely that is per event")
        seen.add(scale_id)
        if isinstance(level, float) and level.is_integer():
            level = int(level)
        if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= MAX_LEVELS:
            raise ValueError(f"non-monetary consequence {n}: level must be a whole number from 1")
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or not 0 < p <= 1:
            raise ValueError(f"non-monetary consequence {n}: probability per event must be above 0 and at most 1")
        out.append({"scale_id": scale_id, "level": level, "probability": float(p)})
    return out


def events_per_year(frequency: Mapping[str, Any]) -> float:
    """The expected number of events per year of a frequency spec."""
    return float(frequency["p"] if frequency.get("type") == "bernoulli" else frequency["rate"])


def figures(risks: Iterable[Dict[str, Any]], scales: Mapping[str, Mapping[str, Any]],
            economic_mean: Optional[float] = None) -> Dict[str, Any]:
    """
    The expected annual amounts for risks given as {"id", "name", "frequency" (the one used: inherent
    or after controls), "non_monetary"}, by risk and by scale, next to the economic expected loss.
    """
    by_scale: Dict[str, float] = dict.fromkeys(scales, 0.0)
    rows = []
    for r in risks:
        rate = events_per_year(r["frequency"])
        parts = []
        for e in r.get("non_monetary") or []:
            s = scales.get(e["scale_id"])
            if s is None:
                continue
            levels = list(s.get("levels") or [])
            level = min(int(e["level"]), len(levels))
            avoid = amount(s["base_amount"], s["factor"], level)
            value = rate * float(e["probability"]) * avoid
            by_scale[e["scale_id"]] += value
            parts.append({"scale_id": e["scale_id"], "scale": s["name"], "level": level,
                          "level_description": levels[level - 1] if levels else None, "amount": avoid,
                          "probability": float(e["probability"]), "events_per_year": rate,
                          "expected_annual": value})
        if parts:
            rows.append({"id": r["id"], "name": r.get("name"), "expected_annual": sum(p["expected_annual"] for p in parts),
                         "consequences": parts})
    total = sum(by_scale.values())
    used = {p["scale_id"] for r in rows for p in r["consequences"]}
    out: Dict[str, Any] = {
        "expected_annual": total,
        "by_scale": [{"id": sid, "name": scales[sid]["name"], "expected_annual": v}
                     for sid, v in sorted(by_scale.items(), key=lambda kv: -kv[1]) if sid in used],
        "by_risk": sorted(rows, key=lambda r: -r["expected_annual"]),
        "note": NOTE,
    }
    if economic_mean is not None:
        out["economic_expected_annual"] = float(economic_mean)
        out["total_expected_annual"] = float(economic_mean) + total
    return out
