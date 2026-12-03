"""
A quick approximation of the total annual loss: a lognormal or gamma distribution with the same
mean and variance as the sum of the risks.

The mean and variance of each risk's annual loss are exact (E[S] = E[N] E[X] and
Var[S] = E[N] Var[X] + Var[N] E[X]^2), and independent risks add both up. A two-parameter
distribution with that mean and variance gives the percentiles in one step, so an aggregation
point (a unit, a category, the whole organisation) can be estimated, and checked, without
simulating it. It is an approximation: the shape of the tail is assumed, not calculated, so it is
compared with Monte Carlo. The gamma usually has a lighter tail than the lognormal; the true total
of a few large risks is often outside both, which the comparison shows.

It assumes the risks are independent: correlations and the drivers' variation from year to year
are left out (it says so when there are any).
"""
import math
from typing import Any, Dict, Iterable, Optional, Tuple

from scipy import stats

from .compound import discretise
from .consequences import Severity

PERCENTILES = (50, 80, 90, 95, 99)


def _frequency_moments(freq: Dict[str, Any]) -> Tuple[float, float]:
    """Mean and variance of the number of events a year."""
    if freq["type"] == "bernoulli":
        p = float(freq["p"])
        return p, p * (1 - p)
    m = float(freq["rate"])
    if freq["type"] == "negbin" and m > 0:
        return m, m + m * m / float(freq["shape"])
    return m, m


def risk_moments(risk: Dict[str, Any], residual: bool = True) -> Tuple[float, float]:
    """Mean and variance of one risk's annual loss (an engine risk dict)."""
    freq = (residual and risk.get("residual_frequency")) or risk["frequency"]
    sev = Severity.from_risk(risk, residual)
    if sev.has_consequences:  # the outage's costs share one duration: the analytic engine has them exactly
        from .analytic import annual_loss
        dist = annual_loss((freq, sev))
        return dist.mean, dist.var
    if not sev.impact:
        return 0.0, 0.0
    parts = discretise(sev.impact)  # independent amounts added per event (e.g. a primary and secondary loss)
    ex = sum(p.mean for p in parts)
    vx = sum(p.var for p in parts)
    en, vn = _frequency_moments(freq)
    return en * ex, en * vx + vn * ex * ex


def fit(mean: float, variance: float) -> Dict[str, Any]:
    """The lognormal and the gamma with this mean and variance, and their percentiles."""
    out: Dict[str, Any] = {"mean": mean, "std": math.sqrt(max(variance, 0.0))}
    if mean <= 0 or variance <= 0:
        point = {f"p{q}": max(mean, 0.0) for q in PERCENTILES}
        out["lognormal"] = out["gamma"] = {**point, "tvar99": max(mean, 0.0)}
        return out
    s = math.sqrt(math.log(1 + variance / mean ** 2))
    lognormal = stats.lognorm(s=s, scale=math.exp(math.log(mean) - s * s / 2))
    k, theta = mean * mean / variance, variance / mean
    gamma = stats.gamma(k, scale=theta)
    # the mean above the 99th percentile, in closed form
    tail = {"lognormal": mean * float(stats.norm.sf(stats.norm.ppf(0.99) - s)) / 0.01,
            "gamma": mean * float(stats.gamma.sf(float(gamma.ppf(0.99)), k + 1, scale=theta)) / 0.01}
    for name, dist in (("lognormal", lognormal), ("gamma", gamma)):
        row = {f"p{q}": float(dist.ppf(q / 100)) for q in PERCENTILES}
        row["tvar99"] = tail[name]
        out[name] = row
    return out


def approximate(risks: Dict[str, Dict[str, Any]], residual: bool = True,
                groups: Optional[Dict[str, Iterable[str]]] = None) -> Dict[str, Any]:
    """
    The total of the risks (engine risk dicts by id), and of each group of risk ids if given (e.g. per
    unit), as {mean, std, lognormal: {p50, ...}, gamma: {...}}, plus each risk's own mean and std.
    """
    each = {rid: risk_moments(r, residual) for rid, r in risks.items()}
    out: Dict[str, Any] = {
        "total": fit(sum(m for m, _ in each.values()), sum(v for _, v in each.values())),
        "risks": {rid: {"mean": m, "std": math.sqrt(max(v, 0.0))} for rid, (m, v) in each.items()},
    }
    if groups:
        out["groups"] = {}
        for key, ids in groups.items():
            ids = [i for i in ids if i in each]
            out["groups"][key] = {**fit(sum(each[i][0] for i in ids), sum(each[i][1] for i in ids)),
                                  "risk_count": len(ids)}
    return out
