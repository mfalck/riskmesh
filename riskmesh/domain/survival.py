"""
How long things stay open: vulnerabilities and findings, also those that are still open.

The average age of what was closed looks too good: the slow ones are still open and are not in it. The Kaplan-Meier
estimate counts an open one for the days it has been open, and only as "not closed yet". From that comes the share
closed within e.g. 14 days, its interval (Greenwood's error on the log-log scale, so it stays within 0 and 1), and the
median. Whether two groups differ is the log-rank test.

Nothing is said beyond the last day that somebody was still followed, and little is said where few are left: a share
is given only while at least AT_RISK are followed that long, or when all of them were followed until they were closed.

One that was already open when we first saw it is only counted from then on (delayed entry). Those that were as old,
but closed before anybody looked, are not in the data: counting it from the start would make the past look slower
than it was.
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from scipy import stats as sps

LEAST = 20          # items before anything is said
AT_RISK = 5         # still followed at the day a share is given for
LEVEL = 0.95
DAYS = (14, 30, 90)

# days, and whether it was closed then (False: still open, or no longer followed); and the days it had been open when
# it was first seen, if not from the start
Item = Union[Tuple[float, bool], Tuple[float, bool, float]]


def _parts(items: Sequence[Item]) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The days, whether closed, and the day it is counted from (-1: from the start, also when closed the same day)."""
    entered = [float(i[2]) if len(i) > 2 and i[2] > 0 else -1.0 for i in items]
    return (np.array([i[0] for i in items], dtype=float), np.array([i[1] for i in items], dtype=bool),
            np.array(entered, dtype=float))


def usable(item: Item) -> bool:
    """Whether it was followed at all: one closed no later than the day it was first seen tells nothing."""
    return len(item) < 3 or item[2] <= 0 or item[0] > item[2]


def curve(items: Sequence[Item]) -> List[Dict[str, float]]:
    """The Kaplan-Meier steps: at each day something was closed, the share closed by then and how many were followed."""
    days, closed, entered = _parts(items)
    left, spread, out = 1.0, 0.0, []
    for d in np.unique(days[closed]):
        here = (days >= d) & (entered < d)
        followed, now = int(np.sum(here)), int(np.sum(here & (days == d) & closed))
        if not now:
            continue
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
    days, closed, entered = _parts(items)
    followed = int(np.sum((days >= day) & (entered < day)))
    # all along the way enough must have been followed, unless every one was, from the start until it was closed
    fewest = min([followed, *(s["followed"] for s in steps if s["day"] <= day)])
    known = fewest >= AT_RISK or (len(items) > 0 and bool(np.all(closed & (days <= day) & (entered < 0))))
    low, high = _limits(left, last["spread"]) if last and known else (None, None)
    if known and left == 1.0 and items:
        low, high = 0.0, 1 - (1 - LEVEL) ** (1 / max(followed, 1))    # none closed: the rule of three
    return {"days": day, "closed": 1 - left if known else None, "low": low, "high": high, "followed": followed}


def median(steps: List[Dict[str, float]], fewest: int = 0) -> Optional[float]:
    """The days until half are closed; None when that has not been seen, or fewer than `fewest` were followed on the way."""
    at = next((i for i, s in enumerate(steps) if s["closed"] >= 0.5 - 1e-12), None)
    if at is None or min(s["followed"] for s in steps[:at + 1]) < fewest:
        return None
    return steps[at]["day"]


def compare(a: Sequence[Item], b: Sequence[Item]) -> Tuple[Optional[float], Optional[bool]]:
    """
    The log-rank test: the probability of a difference this large by chance, if a and b are closed equally fast, and
    whether a is the faster one (more of a were closed than if they were equal), from the same days for both.
    """
    seen = expected = spread = 0.0
    (da, xa, ea), (db, xb, eb) = _parts(a), _parts(b)
    for d in np.unique(np.concatenate([da[xa], db[xb]])):
        ra, rb = (da >= d) & (ea < d), (db >= d) & (eb < d)
        na, nb = int(np.sum(ra)), int(np.sum(rb))
        ca, cb = int(np.sum(ra & xa & (da == d))), int(np.sum(rb & xb & (db == d)))
        n, c = na + nb, ca + cb
        if not c:
            continue
        seen += ca
        expected += c * na / n
        if n > 1:
            spread += c * (na / n) * (nb / n) * (n - c) / (n - 1)
    if spread <= 0:
        return None, None
    return (float(sps.chi2.sf((seen - expected) ** 2 / spread, 1)),
            None if abs(seen - expected) < 1e-9 else seen > expected)


def log_rank(a: Sequence[Item], b: Sequence[Item]) -> Optional[float]:
    """The probability of a difference this large by chance, if a and b are closed equally fast."""
    return compare(a, b)[0]


def summary(items: Sequence[Item], days: Sequence[float] = DAYS) -> Dict[str, Any]:
    """How many, how many still open, the shares closed within `days`, and the median."""
    items = [i for i in items if usable(i)]
    closed = [i[0] for i in items if i[1]]
    late = any(len(i) > 2 and i[2] > 0 for i in items)
    out: Dict[str, Any] = {"items": len(items), "open": len(items) - len(closed), "needs": LEAST,
                           "enough": len(items) >= LEAST, "within": [], "median": None, "curve": []}
    # what is usually reported, to hold beside it
    out["closed_average"] = float(np.mean(closed)) if closed else None
    if out["enough"]:
        steps = curve(items)
        out.update(within=[share_closed(items, d, steps) for d in days], median=median(steps, AT_RISK if late else 0),
                   curve=[{"day": s["day"], "closed": s["closed"]} for s in steps])
    return out
