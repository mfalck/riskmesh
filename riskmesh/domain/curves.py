"""
The curves the desktop application draws for one risk, one event or a sum of risks.

For a risk: the cumulative distribution of its annual loss (the chance that a year costs at most a
given amount, which starts at the chance of no event at all), the density of the loss of one event
(given that it happens), the chances of 0, 1, 2 ... events in a year, and the figures read from
them: expected annual loss, the loss exceeded in one year in ten (VaR at 10%, the P90) and the
average of the worst year in ten (CVaR at 10%). For a sum of risks the same, plus a lognormal and a
gamma with the same mean and variance (see approximation.py) to compare with.

Everything comes from the analytic engine (compound.py), so it is exact to its stated accuracy and
needs no simulation.
"""
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from . import analytic, approximation
from .compound import LossDistribution, discretise, one_event
from .consequences import Severity

POINTS = 160


def _density(dist: LossDistribution, grid: np.ndarray, positive_only: bool = False) -> List[float]:
    """The probability of each step of the grid, per unit of loss (a density), from the points."""
    x, p = dist.x, dist.pmf
    if positive_only:
        keep = x > 0
        x, p = x[keep], p[keep]
        total = float(p.sum())
        p = p / total if total > 0 else p
    edges = np.concatenate([grid[:1], (grid[1:] + grid[:-1]) / 2, grid[-1:]])
    mass, _ = np.histogram(x, bins=edges, weights=p)
    widths = np.diff(edges)
    widths[widths <= 0] = 1.0
    out = mass / widths
    # a little smoothing, so the points of the engine's grids do not show as steps
    if len(out) > 5:
        out = np.convolve(out, np.array([1, 2, 3, 2, 1]) / 9, mode="same")
    return [float(v) for v in out]


def _counts(freq: Dict[str, Any], most: int = 40) -> List[float]:
    """P(0 events), P(1), ... until almost all of the probability is covered."""
    if freq["type"] == "bernoulli":
        p = float(freq["p"])
        return [1 - p, p]
    m = float(freq["rate"])
    if m <= 0:
        return [1.0]
    if freq["type"] == "negbin":
        k = float(freq["shape"])
        dist = stats.nbinom(k, k / (k + m))
    else:
        dist = stats.poisson(m)
    out: List[float] = []
    for n in range(most + 1):
        out.append(float(dist.pmf(n)))
        if sum(out) >= 0.999 and n >= 3:
            break
    return out


def _figures(dist: LossDistribution) -> Dict[str, float]:
    return {"expected_annual_loss": dist.mean, "var_10": dist.quantile(0.9), "cvar_10": dist.tvar(0.9),
            "p50": dist.quantile(0.5), "p_no_loss": dist.prob_no_event, "std": math.sqrt(dist.var)
            if math.isfinite(dist.var) else float("inf")}


def _grid(top: float, points: int) -> np.ndarray:
    return np.linspace(0.0, top if top > 0 else 1.0, points)


def risk_curves(frequency: Dict[str, Any], impact: Any, points: int = POINTS) -> Dict[str, Any]:
    """
    The curves of one risk (or one event under a risk) given as a frequency and a loss per event
    (a spec, or a Severity when outages have consequences).
    """
    annual = analytic.annual_loss((frequency, impact))
    event = one_event(impact.parts() if isinstance(impact, Severity) else discretise(impact))
    top = max(annual.quantile(0.995), event.quantile(0.99))
    grid = _grid(top, points)
    return {
        "x": [float(v) for v in grid],
        "cdf": [annual.prob_at_most(float(v)) for v in grid],
        "event_pdf": _density(event, grid),
        "counts": _counts(frequency),
        "event": {"mean": event.mean, "median": event.quantile(0.5), "p90": event.quantile(0.9)},
        **_figures(annual),
    }


def event_preview(impact: Dict[str, Any], points: int = POINTS) -> Dict[str, Any]:
    """
    The loss of one event as an estimate gives it, to show while it is entered: the density, the
    mean and the percentiles P50, P80, P90 and P99. For an estimate from two percentiles (e.g. P50
    and P80) the mean and P99 come from the curve through them, so they show what it assumes about
    the tail.
    """
    event = one_event(discretise(impact))
    grid = _grid(event.quantile(0.995), points)
    return {"x": [float(v) for v in grid], "pdf": _density(event, grid), "mean": event.mean,
            **{f"p{q}": event.quantile(q / 100) for q in (50, 80, 90, 99)}}


def sum_curves(specs: Sequence[Tuple[Dict[str, Any], Any]], points: int = POINTS) -> Dict[str, Any]:
    """The curves of a sum of independent risks ((frequency, impact) pairs), with the two fitted curves."""
    total = analytic.aggregate(list(specs))
    top = total.quantile(0.995)
    grid = _grid(top, points)
    fits = approximation.fit(total.mean, total.var)
    out: Dict[str, Any] = {
        "x": [float(v) for v in grid],
        "cdf": [total.prob_at_most(float(v)) for v in grid],
        "pdf": _density(total, grid, positive_only=True),
        **_figures(total),
        "lognormal": fits["lognormal"], "gamma": fits["gamma"],
    }
    if total.mean > 0 and total.var > 0:
        s = math.sqrt(math.log(1 + total.var / total.mean ** 2))
        lognormal = stats.lognorm(s=s, scale=math.exp(math.log(total.mean) - s * s / 2))
        gamma = stats.gamma(total.mean ** 2 / total.var, scale=total.var / total.mean)
        out["lognormal_cdf"] = [float(v) for v in lognormal.cdf(grid)]
        out["gamma_cdf"] = [float(v) for v in gamma.cdf(grid)]
    return out


def level_probabilities(levels: int, level: int, probability: float) -> List[float]:
    """The chance of each level of a scale for one event of a risk that reaches `level` with `probability`."""
    out = [0.0] * levels
    if 1 <= level <= levels:
        out[level - 1] = probability
    return out


def safe(value: Optional[float]) -> float:
    return float(value) if value is not None and math.isfinite(value) else 0.0
