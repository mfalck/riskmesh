"""
What the losses of the past say, in measures a single large loss cannot move, beside the ones it does move.

The trimmed mean and the median describe an ordinary loss. They never replace the large ones: nothing is removed from
the data, the largest losses are named, and the share of the total they stand for is shown.

A month without losses is only a quiet month if someone has said that losses were reported for it (the sheet
`coverage`). Otherwise the coverage is "unknown", and the figures per year rest on that.
"""

import math
from collections import defaultdict
from datetime import date
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
from scipy import stats

from riskmesh.domain.changes import LEAST, changes

from ..contracts import Coverage, Dataset, LossEvent, key

TRIM = 0.1               # of the losses at each end
FAR = 3.5                # modified z-score (Iglewicz & Hoaglin 1993), of the logarithm
NORMAL = 1.4826          # MAD of a normal distribution -> its standard deviation
FEW = 10                 # losses below which the measures say little


def measures(amounts: Sequence[float]) -> Dict[str, Any]:
    """The spread of the losses per event; None for what cannot be said from so few."""
    x = np.sort(np.asarray(amounts, dtype=float))
    n = len(x)
    if n == 0:
        return {"n": 0}
    median = float(np.median(x))
    q1, q3 = (float(q) for q in np.percentile(x, (25, 75)))
    total = float(x.sum())
    return {"n": n, "few": n < FEW, "min": float(x[0]), "q1": q1, "median": median, "q3": q3, "max": float(x[-1]),
            "iqr": q3 - q1, "mad": float(np.median(np.abs(x - median))), "mean": total / n,
            "trimmed_mean": float(stats.trim_mean(x, TRIM)) if n >= 1 / TRIM else None,
            "largest_share": float(x[-1]) / total if total > 0 else None}


def far_out(events: Sequence[LossEvent]) -> List[Dict[str, Any]]:
    """The losses far above the others, on the logarithm since losses are skewed. They are named, and stay in."""
    some = [e for e in events if e.amount > 0]
    if len(some) < FEW:
        return []
    x = np.log([e.amount for e in some])
    mad = float(np.median(np.abs(x - np.median(x)))) * NORMAL
    if mad == 0:
        return []
    z = (x - np.median(x)) / mad
    return [{"row": e.source.row, "sheet": e.source.sheet, "file": e.source.file, "occurred_on": e.occurred_on,
             "amount": e.amount, "score": float(s)} for e, s in sorted(zip(some, z), key=lambda p: -p[1]) if s > FAR]


def possible_duplicates(events: Sequence[LossEvent]) -> List[List[Dict[str, Any]]]:
    """Losses of the same unit, day and amount. They may be two losses, so they are named, and both count."""
    groups: Dict[Tuple[str, date, float], List[LossEvent]] = defaultdict(list)
    for e in events:
        groups[key(e.unit), e.occurred_on, round(e.amount, 2)].append(e)
    return [[{"file": e.source.file, "sheet": e.source.sheet, "row": e.source.row, "id": e.id, "amount": e.amount}
             for e in g] for g in groups.values() if len(g) > 1]


def _index(d: date) -> int:
    return d.year * 12 + d.month - 1


def _label(i: int) -> str:
    return f"{i // 12}-{i % 12 + 1:02}"


def months(events: Sequence[LossEvent], coverage: Sequence[Coverage], as_of: date) -> Dict[int, str]:
    """Month -> covered | gap | unknown. A gap goes before a covered period, and half a month is not covered."""
    if not events and not coverage:
        return {}
    first = min(_index(d) for d in [e.occurred_on for e in events] + [c.start for c in coverage])
    last = max(_index(d) for d in [e.occurred_on for e in events] + [min(c.end, as_of) for c in coverage])
    said: Dict[int, List[Tuple[date, date, bool]]] = defaultdict(list)
    for c in coverage:
        for i in range(max(_index(c.start), first), min(_index(c.end), last) + 1):
            said[i].append((c.start, c.end, c.covered))
    out = {}
    for i in range(first, last + 1):
        start = date(i // 12, i % 12 + 1, 1)
        after = date((i + 1) // 12, (i + 1) % 12 + 1, 1)
        if any(not ok for _, _, ok in said[i]):
            out[i] = "gap"
            continue
        reached = start                       # how far into the month the covered periods reach, without a hole
        for a, b, _ in sorted(said[i]):
            if a <= reached:
                reached = max(reached, date.fromordinal(b.toordinal() + 1))
        out[i] = "covered" if reached >= after else "gap" if said[i] else "unknown"
    return out


def coverage_flag(state: Dict[int, str]) -> str:
    """none (nothing known) | unknown (nobody has said) | gaps | full."""
    if not state:
        return "none"
    kinds = set(state.values())
    return "gaps" if "gap" in kinds else "unknown" if "unknown" in kinds else "full"


def _stretches(state: Dict[int, str]) -> List[List[int]]:
    """The months in a row without a gap between them."""
    out: List[List[int]] = []
    for i in sorted(state):
        if state[i] == "gap":
            continue
        if out and out[-1][-1] == i - 1:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def regime_changes(events: Sequence[LossEvent], state: Dict[int, str]) -> Dict[str, Any]:
    """
    Lasting changes in how many losses a month there are, and in what one costs (RiskMesh's CUSUM test). Months of a
    gap are never counted as months without losses, and the series is not joined across one.
    """
    per_month: Dict[int, int] = defaultdict(int)
    for e in events:
        per_month[_index(e.occurred_on)] += 1
    number = []
    for run in _stretches(state):
        counts = [per_month[i] for i in run]
        if len(run) >= LEAST and len(set(counts)) > 1:
            number += [{"month": _label(run[c["at"]]), "earliest": _label(run[c["earliest"]]),
                        "latest": _label(run[c["latest"]]), "before": c["before"], "after": c["after"],
                        "chance": c["chance"]} for c in changes(counts)]
    some = sorted((e for e in events if e.amount > 0), key=lambda e: (e.occurred_on, e.source.row))
    size = []
    if len(some) >= LEAST and len({e.amount for e in some}) > 1:
        size = [{"date": some[c["at"]].occurred_on, "earliest": some[c["earliest"]].occurred_on,
                 "latest": some[c["latest"]].occurred_on, "before": math.exp(c["before"]),
                 "after": math.exp(c["after"]), "chance": c["chance"]} for c in changes([math.log(e.amount) for e in some])]
    longest = max((len(r) for r in _stretches(state)), default=0)
    return {"losses_a_month": number, "typical_loss": size,
            "tested": {"losses_a_month": longest >= LEAST, "typical_loss": len(some) >= LEAST}, "needs": LEAST}


def history(events: Sequence[LossEvent], coverage: Sequence[Coverage], as_of: date) -> Dict[str, Any]:
    """Everything about one set of losses."""
    state = months(events, coverage, as_of)
    flag = coverage_flag(state)
    counted = [i for i, s in state.items() if s != "gap"]
    inside = sum(1 for e in events if state[_index(e.occurred_on)] != "gap")
    years = len(counted) / 12
    # with nothing said about the period, it is taken from the first loss to the last, which makes the rate too high
    return {**measures([e.amount for e in events]), "coverage_flag": flag,
            "gaps": [_label(i) for i, s in sorted(state.items()) if s == "gap"],
            "years": years, "losses_a_year": inside / years if years else None,
            "far_out": far_out(events), "possible_duplicates": possible_duplicates(events),
            "changes": regime_changes(events, state)}


def evaluate(data: Dataset) -> Dict[str, Any]:
    """Per unit, and per risk for the losses that name one."""
    losses: List[LossEvent] = data.records["losses"]
    by_unit: Dict[str, List[LossEvent]] = defaultdict(list)
    by_risk: Dict[str, List[LossEvent]] = defaultdict(list)
    names: Dict[str, str] = {}
    for e in losses:
        by_unit[key(e.unit)].append(e)
        names.setdefault(key(e.unit), e.unit)
        if e.risk:
            by_risk[key(e.risk)].append(e)
            names.setdefault("risk " + key(e.risk), e.risk)
    coverage: Dict[str, List[Coverage]] = defaultdict(list)
    for c in data.records["coverage"]:
        coverage[key(c.unit)].append(c)
        names.setdefault(key(c.unit), c.unit)
    unit_of = {key(r.id): key(r.unit) for r in data.records["risks"] if r.unit}
    # a loss that could not be read did happen, so what is counted here is then too low
    sheets = {(s.file, s.sheet) for s in data.sheets if s.kind == "losses"}
    lost = len({(q.file, q.sheet, q.row) for q in data.quarantine if (q.file, q.sheet) in sheets})
    out: Dict[str, Any] = {"units": {}, "risks": {}, "in_quarantine": lost}
    for u in sorted({*by_unit, *coverage}):
        out["units"][names[u]] = history(by_unit[u], coverage[u], data.as_of)
    for r in sorted(by_risk):
        # a risk's losses are covered when its unit's are; with losses in several units, nothing is said
        units = {key(e.unit) for e in by_risk[r]} | ({unit_of[r]} if r in unit_of else set())
        out["risks"][names["risk " + r]] = history(by_risk[r], coverage[next(iter(units))] if len(units) == 1 else [],
                                                   data.as_of)
    return out
