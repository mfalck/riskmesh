"""
Correlation between risks: bad years that tend to come together.

Meaning. A correlation between two risks is dependence on top of what their drivers already give.
It can never remove the dependence that a shared driver gives, and risks without a correlation
keep exactly what they had. With a coefficient of 0, the risks are as with their drivers alone.

Method. Each risk is first simulated on its own, with its drivers' yearly shocks, exactly as
without correlation. A correlated risk's annual losses are then reordered across the years, but
only among years in which its drivers are (almost) the same: the years are sorted by the risk's
own driver multiplier and cut into strata of at most STRATUM_YEARS years, in which the
multiplier differs by at most STRATUM_WIDTH (in its logarithm). Within each stratum the losses
are given to the years in the order of normal scores that have the target correlations (Iman &
Conover, 1982). So
* each risk keeps exactly its own annual losses, and so its expected loss and percentiles;
* each loss stays in a year with (almost) the same driver shock as the year it was simulated in,
  so the dependence that drivers give is kept, as are the risk's frequency and loss multipliers,
  which moved together in that year;
* within those years, the losses of correlated risks follow a Gaussian copula with the given
  correlations. This is the correlation of the risks' "own" bad luck, given their drivers.
A risk without a varying driver has a single stratum of all the years, which is the reordering
used before drivers came in: its result is unchanged.

How close. Within a stratum the multiplier differs by at most 2%, so the drivers' dependence is
kept almost exactly: with a coefficient of 0, the total of driven risks agrees with simulating the
drivers alone within the simulation's own uncertainty (see the tests). The price is that a
correlation can only act among the years of a stratum, and its copula is only as fine as the
number of years in it. With 100,000 years, as in a block of a closing, the strata of a driver
that varies by a factor 2.5 hold about 1,000 years, and P50-P99 of a correlated pair were within
0.2% of the exact figures. With 10,000 years they hold about 100, and the error was about 1%;
with 1,000 years several percent. A driver's extreme years are far apart, so there the strata
hold few years, sometimes one: in its most extreme years (about the worst 0.1-1%, depending on
how much it varies), a correlation adds less than its coefficient says. A risk with several drivers whose
effects on frequency and on loss differ is sorted by the multiplier of its expected loss. Its
expected loss then stays with the drivers, and so does its correlation with their other risks,
but the split between frequency and loss per event within a stratum can differ widely (with
frequency on one driver and loss on another, the frequency multiplier can differ by a factor of
10 or more). Then the shape of its loss given each driver alone is not kept, for example how
often a Bernoulli risk is capped at one event. A driver that moves frequency and loss per event
in opposite directions, so that the expected loss does not change, is sorted by its frequency.

Before closing-3 (and Monte Carlo before monte_carlo-3) all the years were reordered together.
That destroyed the dependence that a shared driver gives, even with a correlation of 0.01: the
percentiles of sums of such risks came out too low.

A coefficient is the correlation of what drives the two risks' own bad luck. The correlation of
the losses themselves (`achieved`, which also contains the drivers) differs: lower when a risk has
many loss-free years (all those zeros tie), higher when they share a driver.
"""

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

Pair = Tuple[str, str, float]

STRATUM_YEARS = 1_000  # at most this many years in a stratum of (almost) the same driver multiplier
STRATUM_WIDTH = 0.02  # and at most this difference in the logarithm of the multiplier (2%)
FLAT = 1e-9           # a key that varies less than this is rounding noise: no varying driver


def correlation_matrix(ids: Sequence[str], pairs: Sequence[Pair]) -> Tuple[np.ndarray, bool]:
    """
    The target matrix for `ids` (identity where nothing is given). Pairwise
    estimates do not always fit together (A~B and B~C strongly, A~C strongly
    negative); then the nearest valid matrix is used and `adjusted` is True.
    """
    pos = {rid: i for i, rid in enumerate(ids)}
    c = np.eye(len(ids))
    for a, b, rho in pairs:
        c[pos[a], pos[b]] = c[pos[b], pos[a]] = rho
    values, vectors = np.linalg.eigh(c)
    if values.min() >= 1e-8:
        return c, False
    fixed = vectors @ np.diag(np.clip(values, 1e-6, None)) @ vectors.T
    d = np.sqrt(np.diag(fixed))
    fixed = fixed / np.outer(d, d)
    np.fill_diagonal(fixed, 1.0)
    return fixed, True


def strata(key: Optional[np.ndarray], n: int) -> Optional[np.ndarray]:
    """
    The stratum of each year: years with (almost) the same driver multiplier `key` are together.
    None: one stratum of all the years (no varying driver).
    """
    if key is None or not np.ptp(key) > FLAT:
        return None
    order = np.argsort(key, kind="stable")
    by_count = np.arange(n) // STRATUM_YEARS
    by_width = np.floor((key[order] - key[order[0]]) / STRATUM_WIDTH)
    start = np.concatenate([[False], (np.diff(by_count) != 0) | (np.diff(by_width) != 0)])
    out = np.empty(n, dtype=np.int64)
    out[order] = np.cumsum(start)
    return out


def reorder(columns: Dict[str, np.ndarray], pairs: Sequence[Pair], rng: np.random.Generator,
            key_of: Optional[Callable[[str], Optional[np.ndarray]]] = None) -> Tuple[Dict[str, np.ndarray], bool]:
    """
    Permutations (one per correlated risk) that give the annual losses in `columns` the
    correlations of `pairs`, on top of their drivers. `key_of(risk id)` is the risk's yearly
    driver multiplier (None without a varying driver). Apply a risk's permutation to everything
    simulated for it (total and consequence parts alike).
    """
    ids = sorted({rid for a, b, _ in pairs for rid in (a, b)})
    if not ids:
        return {}, False
    target, adjusted = correlation_matrix(ids, pairs)
    n = len(columns[ids[0]])
    scores = stats.norm.ppf(np.arange(1, n + 1) / (n + 1))
    s = np.column_stack([rng.permutation(scores) for _ in ids])
    e = np.corrcoef(s, rowvar=False) if len(ids) > 1 else np.eye(1)
    t = s @ np.linalg.inv(np.linalg.cholesky(e)).T @ np.linalg.cholesky(target).T
    perms = {}
    for j, rid in enumerate(ids):
        group = strata(key_of(rid) if key_of else None, n)
        if group is None:  # as before drivers came in
            ranks = np.argsort(np.argsort(t[:, j], kind="stable"), kind="stable")
            perms[rid] = np.argsort(columns[rid], kind="stable")[ranks]
            continue
        # within each stratum, the k-th smallest loss goes to the year with the k-th smallest score
        perm = np.empty(n, dtype=np.int64)
        perm[np.lexsort((t[:, j], group))] = np.lexsort((columns[rid], group))
        perms[rid] = perm
    return perms, adjusted


def achieved(columns: Dict[str, np.ndarray], pairs: Sequence[Pair]) -> List[Dict[str, Any]]:
    """The correlation of the simulated annual losses for each pair (Pearson), drivers included."""
    out = []
    for a, b, rho in pairs:
        x, y = columns[a], columns[b]
        r = float(np.corrcoef(x, y)[0, 1]) if x.std() > 0 and y.std() > 0 else 0.0
        out.append({"risk_a_id": a, "risk_b_id": b, "coefficient": rho, "achieved": r})
    return out
