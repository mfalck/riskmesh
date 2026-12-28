"""
How often something happens at each of several suppliers or units that resemble each other, sharing what is known.

One with no events in two years is hardly free of them, and one with two in its first year hardly has two every year.
Each has its own rate, and the rates themselves come from one distribution: Gamma with a mean and a shape that says
how alike they are. Both are unknown and are learnt from all the events at once (a hierarchical Bayesian model):

    events at i ~ Poisson(rate i * years i)        rate i ~ Gamma(shape, mean)

The mean and the shape are worked out on a grid with weak priors (flat on the log of the mean; the shape about 1 within
a factor of 7 either way), and every figure is averaged over them, so with few of them the uncertainty of how alike
they are is counted too. The result for each is between its own rate and that of the others: near its own when it has
been followed long or they differ much, near the others when not.
"""

from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
from scipy import stats as sps
from scipy.special import gammaln

LEAST_GROUPS, LEAST_EVENTS = 5, 5
LEVEL = 0.90
GRID = 30


def _grid(events: np.ndarray, years: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Every mean and shape on the grid, and how probable each pair is."""
    middle = (events.sum() + 0.5) / years.sum()
    mean = middle * np.exp(np.linspace(-4, 4, 2 * GRID + 1))
    shape = np.exp(np.linspace(-4, 6, GRID))
    m, a = (x.ravel() for x in np.meshgrid(mean, shape, indexing="ij"))
    log = sps.norm.logpdf(np.log(a), 0.0, 1.0)
    for n, t in zip(events, years, strict=True):     # negative binomial: the rate is averaged out
        log = log + gammaln(a + n) - gammaln(a) + a * np.log(a / (a + m * t)) + n * np.log(m * t / (a + m * t))
    p = np.exp(log - log.max())
    return m, a, p / p.sum()


def _within(p: np.ndarray, shape: np.ndarray, rate: np.ndarray, level: float) -> List[float]:
    """The interval of a mixture of Gamma distributions."""
    keep = p > 1e-5 * p.max()
    p, shape, rate = p[keep] / p[keep].sum(), shape[keep], rate[keep]
    out = []
    for q in ((1 - level) / 2, (1 + level) / 2):
        low, high = -25.0, float(np.log((shape / rate).max() * 50 + 1e-300))
        for _ in range(45):
            x = (low + high) / 2
            low, high = (x, high) if float(p @ sps.gamma.cdf(np.exp(x) * rate, shape)) < q else (low, x)
        out.append(float(np.exp(high)))
    return out


def _chance(events: np.ndarray, years: np.ndarray) -> float:
    """How often the events would be spread this unevenly if all had the same rate (the shape's prior is not in this)."""
    expected = events.sum() * years / years.sum()
    drawn = np.random.default_rng(1).multinomial(int(events.sum()), years / years.sum(), size=4999)
    uneven = ((drawn - expected) ** 2 / expected).sum(axis=1)
    return float((1 + np.sum(uneven >= ((events - expected) ** 2 / expected).sum() - 1e-9)) / 5000)


def lump(counts: Sequence[int]) -> float:
    """
    How many cases usually come at once, from the number in each record: 1 when each is recorded on its own. Cases that
    come together are not as many separate signs of a high rate; the total varies this much more than single events do
    (a compound Poisson process).
    """
    c = [float(x) for x in counts if x > 0]
    return max(sum(x * x for x in c) / sum(c), 1.0) if c else 1.0


def shared_rates(groups: Sequence[Tuple[str, int, float]], at_once: float = 1.0) -> Dict[str, Any]:
    """
    groups: (name, events, years followed). Each one's rate with its interval, and what the group as such says.
    `at_once`: how many events usually come together (lump); so many count as one when it is said how sure this is.
    """
    if at_once > 1.0:
        lumped = shared_rates([(name, events / at_once, years) for name, events, years in groups])  # type: ignore[misc]
        lumped["events"] = sum(g[1] for g in groups if g[2] > 0)
        given = {g[0]: g[1] for g in groups}
        for r in lumped["rows"]:
            r["events"] = given[r["name"]]
            r.update({k: r[k] * at_once for k in ("own", "shared", "low", "high")})
        if lumped["enough"]:
            new = lumped["new"]
            lumped["typical"] *= at_once
            lumped["new"] = {"rate": new["rate"] * at_once, "interval": [x * at_once for x in new["interval"]]}
        return {**lumped, "at_once": at_once}
    groups = [g for g in groups if g[2] > 0]
    n, t = np.array([g[1] for g in groups], dtype=float), np.array([g[2] for g in groups], dtype=float)
    out: Dict[str, Any] = {"groups": len(groups), "events": int(n.sum()) if len(n) else 0, "needs_groups": LEAST_GROUPS,
                           "needs_events": LEAST_EVENTS, "rows": [], "typical": None, "new": None, "chance": None,
                           "at_once": 1.0}
    out["enough"] = out["groups"] >= LEAST_GROUPS and out["events"] >= LEAST_EVENTS
    if not out["enough"]:
        return out
    m, a, p = _grid(n, t)
    for (name, events, years) in groups:
        shape, rate = a + events, a / m + years
        low, high = _within(p, shape, rate, LEVEL)
        out["rows"].append({"name": name, "events": int(events), "years": years, "own": events / years,
                            "shared": float(p @ (shape / rate)), "low": low, "high": high,
                            "own_weight": float(p @ (years / rate))})
    out["rows"].sort(key=lambda r: -r["shared"])
    out["typical"] = float(p @ m)
    # one that joins them, of which nothing is known
    out["new"] = {"rate": float(p @ m), "interval": _within(p, a, a / m, LEVEL)}
    out["chance"] = _chance(n, t)
    return out


def as_benchmark(groups: Sequence[Tuple[str, int, float]], followed: float, at_once: float = 1.0
                 ) -> Dict[str, float] | None:
    """
    What these say of another like them, as a benchmark: events a year, and how many years of data that is worth to
    one that has been followed for `followed` years itself.
    """
    groups = [g for g in groups if g[2] > 0]
    n, t = np.array([g[1] / at_once for g in groups], dtype=float), np.array([g[2] for g in groups], dtype=float)
    if len(groups) < LEAST_GROUPS - 1 or n.sum() < LEAST_EVENTS:
        return None
    m, a, p = _grid(n, t)
    own = float(p @ (followed / (a / m + followed)))      # how much its own years would count
    return {"rate": float(p @ m) * at_once, "years": followed * (1 - own) / own}
