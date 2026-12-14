"""
The sensitivity of each input: which estimates the total depends on most.

Every risk's frequency and its loss per event are moved `swing` down and up, one at a time, the
others unchanged, and the total's mean, P80 and P99 and the appetites are worked out again, exactly
with the analytic engine (the risks added up as independent). A risk whose loss cannot be scaled (a
distribution given another way) keeps its loss, and says so.

This is local: one input at a time, around today's estimates. It shows which estimates carry the
result, so they can be checked first; it does not say how the inputs act together (that is the global
analysis, Sobol, in version 2).
"""

from typing import Any, Callable, Dict, List, Optional, Sequence

from . import analytic
from .compound import LossDistribution, add_up
from .decisions import apply_effect, scale_impact

SWING = 0.2
MEASURES = ("mean", "p80", "p99")


def _figures(dist: LossDistribution, appetites: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    from .appetite import evaluate
    out: Dict[str, Any] = {"mean": dist.mean, "p80": dist.quantile(0.8), "p99": dist.quantile(0.99)}
    stats = dist.statistics()
    out["appetite"] = [{"id": a["id"], "name": a["name"], **{k: v for k, v in evaluate(
        a, dist.prob_exceed, stats, []).items() if k in ("breached", "worst_ratio")}} for a in appetites]
    return out


def _scalable(risk: Dict[str, Any]) -> bool:
    if risk.get("events"):
        return True  # each event scales, or keeps its loss
    impact = risk.get("residual_impact") or risk["impact"]
    return scale_impact(impact, 1.0) is not None


def tornado(risks: Dict[str, Dict[str, Any]], appetites: Sequence[Dict[str, Any]] = (), swing: float = SWING,
            tick: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
    """
    risks: engine risk dicts (their figures after controls are moved). appetites: those of the whole
    organisation, as appetite specs. Returns the base figures and one row per input, the largest swing
    of the P99 first.
    """
    if not 0 < swing < 1:
        raise ValueError("The swing must be between 0 and 1 (0.2 is 20% down and up).")
    whole = [a for a in appetites if not a.get("business_unit_id")]
    own = {rid: analytic.annual_loss(analytic._specs(r, True)) for rid, r in risks.items()}
    order = sorted(own)
    # The sum of all the other risks for each risk, from sums from the left and from the right: a number
    # of additions that grows with the number of risks, not with its square.
    left: List[LossDistribution] = []
    for rid in order:
        left.append(own[rid] if not left else add_up([left[-1], own[rid]]))
    right: List[LossDistribution] = []
    for rid in reversed(order):
        right.append(own[rid] if not right else add_up([right[-1], own[rid]]))
    right.reverse()

    def others(i: int) -> Optional[LossDistribution]:
        parts = ([left[i - 1]] if i > 0 else []) + ([right[i + 1]] if i + 1 < len(order) else [])
        return None if not parts else parts[0] if len(parts) == 1 else add_up(parts)

    base = _figures(add_up([own[rid] for rid in order]), whole)  # as on the other pages
    rows: List[Dict[str, Any]] = []
    for i, rid in enumerate(order):
        rest = others(i)
        r = risks[rid]
        for what, effect in (("frequency", lambda k: (k, 0.0)), ("loss", lambda k: (0.0, k))):
            if what == "loss" and not _scalable(r):
                rows.append({"risk_id": rid, "risk": r["name"], "input": what, "scalable": False})
                continue
            ends = {}
            for side, k in (("low", swing), ("high", -swing)):  # a reduction of -20% is an increase
                moved = apply_effect(r, *effect(k))
                mine = analytic.annual_loss(analytic._specs(moved, True))
                dist = add_up([rest, mine]) if rest is not None else mine
                ends[side] = _figures(dist, whole)
                if tick:
                    tick()
            rows.append({"risk_id": rid, "risk": r["name"], "input": what, "scalable": True, **ends,
                         **{f"swing_{m}": ends["high"][m] - ends["low"][m] for m in MEASURES}})
    rows.sort(key=lambda row: (row.get("swing_p99") or 0.0), reverse=True)
    flips = [row for row in rows if row.get("scalable") and any(
        lo["breached"] != hi["breached"] for lo, hi in zip(row["low"]["appetite"], row["high"]["appetite"]))]
    notes = []
    if flips:
        notes.append("Within ±{:.0%}, {} decide{} whether an appetite is kept: {}.".format(
            swing, "these estimates" if len(flips) > 1 else "this estimate", "" if len(flips) > 1 else "s",
            "; ".join(f"{row['risk']} ({row['input']})" for row in flips)))
    fixed = [row["risk"] for row in rows if not row.get("scalable")]
    if fixed:
        notes.append("The loss of " + ", ".join(fixed) + " is given in a way that cannot be scaled, so only "
                     "its frequency is moved.")
    total_p99 = base["p99"]
    top = [row for row in rows if row.get("scalable")][:5]
    if top and total_p99 > 0:
        share = top[0]["swing_p99"] / total_p99
        notes.append(f"The largest swing of the P99 is {share:.0%} of it: {top[0]['risk']} ({top[0]['input']}).")
    return {"swing": swing, "base": base, "inputs": rows, "notes": notes,
            "note": "Exact (analytic engine), the risks added up as independent: the correlations and the "
                    "drivers' variation from year to year are left out."}
