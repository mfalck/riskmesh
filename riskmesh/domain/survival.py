"""
How long things stay open: vulnerabilities and findings, also those that are still open.

The average age of what was closed looks too good: the slow ones are still open and are not in it. The Kaplan-Meier
estimate counts an open one for the days it has been open, and only as "not closed yet". From that comes the share
closed within e.g. 14 days, its interval (Greenwood's error on the log-log scale, so it stays within 0 and 1), and the
median. Whether two groups differ is the log-rank test.

Nothing is said beyond the last day that somebody was still followed, and little is said where few are left: a share
is given only while at least AT_RISK are followed that long.
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats as sps

LEAST = 20          # items before anything is said
AT_RISK = 5         # still followed at the day a share is given for
LEVEL = 0.95
DAYS = (14, 30, 90)

Item = Tuple[float, bool]     # days, and whether it was closed then (False: still open, or no longer followed)


def curve(items: Sequence[Item]) -> List[Dict[str, float]]:
    """The Kaplan-Meier steps: at each day something was closed, the share closed by then and how many were followed."""
    days = np.array([d for d, _ in items], dtype=float)
    closed = np.array([c for _, c in items], dtype=bool)
    left, spread, out = 1.0, 0.0, []
    for d in np.unique(days[closed]):
        followed, now = int(np.sum(days >= d)), int(np.sum((days == d) & closed))
        left *= 1 - now / followed
        spread = spread + now / (followed * (followed - now)) if followed > now else math.inf
        out.append({"day": float(d), "closed": 1 - left, "followed": followed, "spread": spread})
    return out


def _limits(left: float, spread: float) -> Tuple[Optional[float], Optional[float]]:
    """The interval of the share closed, from the share left open and Greenwood's sum."""
    if not 0 < left < 1 or not math.isfinite(spread):
        return None, None
    z = float(sps.norm.ppf((1 + LEVEL) / 2)) * math.sqrt(spread) / abs(math.log(left))
    low, high = (1 - left ** math.exp(s * z) for s in (-1, 1))
    return float(low), float(high)


def share_closed(items: Sequence[Item], day: float, steps: Optional[List[Dict[str, float]]] = None) -> Dict[str, Any]:
    """The share closed within `day` days with its interval; None where too few have been followed that long."""
    steps = curve(items) if steps is None else steps
    last = next((s for s in reversed(steps) if s["day"] <= day), None)
    left = 1 - last["closed"] if last else 1.0
    followed = sum(1 for d, _ in items if d >= day)
    known = followed >= AT_RISK or (last is not None and left <= 1e-12)
    low, high = _limits(left, last["spread"]) if last and known else (None, None)
    if known and left == 1.0 and items:
        low, high = 0.0, 1 - (1 - LEVEL) ** (1 / max(followed, 1))    # none closed: the rule of three
    return {"days": day, "closed": 1 - left if known else None, "low": low, "high": high, "followed": followed}


def median(steps: List[Dict[str, float]]) -> Optional[float]:
    """The days until half are closed; None when that has not been seen."""
    return next((s["day"] for s in steps if s["closed"] >= 0.5 - 1e-12), None)


def log_rank(a: Sequence[Item], b: Sequence[Item]) -> Optional[float]:
    """The probability of a difference this large by chance, if a and b are closed equally fast."""
    seen = expected = spread = 0.0
    for d in sorted({x for x, c in [*a, *b] if c}):
        na, nb = (sum(1 for x, _ in g if x >= d) for g in (a, b))
        ca, cb = (sum(1 for x, c in g if c and x == d) for g in (a, b))
        n, c = na + nb, ca + cb
        seen += ca
        expected += c * na / n
        if n > 1:
            spread += c * (na / n) * (nb / n) * (n - c) / (n - 1)
    return float(sps.chi2.sf((seen - expected) ** 2 / spread, 1)) if spread > 0 else None


def summary(items: Sequence[Item], days: Sequence[float] = DAYS) -> Dict[str, Any]:
    """How many, how many still open, the shares closed within `days`, and the median."""
    closed = [d for d, c in items if c]
    out: Dict[str, Any] = {"items": len(items), "open": len(items) - len(closed), "needs": LEAST,
                           "enough": len(items) >= LEAST, "within": [], "median": None, "curve": []}
    # what is usually reported, to hold beside it
    out["closed_average"] = float(np.mean(closed)) if closed else None
    if out["enough"]:
        steps = curve(items)
        out.update(within=[share_closed(items, d, steps) for d in days], median=median(steps),
                   curve=[{"day": s["day"], "closed": s["closed"]} for s in steps])
    return out
