"""
Calibrating an estimate with data: our own observations and public benchmarks.

Frequency (events per year), Poisson-Gamma. The expert's estimate is the
starting point. A negative binomial already says how sure the expert is: its
rate is Gamma(shape k, rate k / rate0), so that is the prior (worth k / rate0
years). Otherwise the estimate is worth `expert_years` years of data. Each
benchmark adds pseudo-data (its rate times its weight in years), and our own
observations add n events over T years:

    alpha = alpha0 + sum(rate_b * w_b) + n       alpha0 = k,  or rate0 * w0
    beta  = beta0  + sum(w_b)          + T       beta0  = k / rate0,  or w0
    calibrated rate = alpha / beta,  90% interval from Gamma(alpha, beta)

So a few years of our own data move the estimate a little, many years a lot,
and a benchmark counts as much as the weight it is given.

Loss per event (lognormal, as low P10 / high P90): credibility weighting on
the log scale. The expert's centre and spread count as `expert_events`
events, a benchmark as its weight in events, and each observed loss as one
event. The spread pools each source's own spread with how far the centres
disagree, so conflicting sources widen the range.

Only a suggestion: nothing changes until someone accepts it.
"""

import math
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

Z90 = stats.norm.ppf(0.9)   # 1.2816: P10/P90 are mu -/+ Z90 * sigma
Z90_TWO_SIDED = stats.norm.ppf(0.95)   # 1.645: a 90% interval


def same_spec(a: Any, b: Any) -> bool:
    """
    Whether two estimates are the same but for rounding: a negative binomial's shape is worked out again from its
    rounded figures each time the risk is stored.
    """
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_spec(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same_spec(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-3)
    return bool(a == b)


def rate_of(freq: Dict[str, Any]) -> float:
    """Expected events per year of a frequency spec (Bernoulli p -> the rate with the same P(no event))."""
    if freq["type"] in ("poisson", "negbin"):
        return float(freq["rate"])
    p = min(float(freq["p"]), 0.999999)
    return -math.log(1.0 - p)


def spec_like(freq: Dict[str, Any], rate: float) -> Dict[str, Any]:
    """A frequency spec of the same type as `freq` with this rate."""
    if freq["type"] == "poisson":
        return {"type": "poisson", "rate": round(rate, 6)}
    if freq["type"] == "negbin":
        return {"type": "negbin", "rate": round(rate, 6), "shape": freq["shape"]}
    return {"type": "bernoulli", "p": round(1.0 - math.exp(-rate), 6)}


def calibrate_frequency(freq: Dict[str, Any], events: int, years: float,
                        benchmarks: Sequence[Tuple[float, float]], expert_years: float = 2.0,
                        current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    benchmarks: (events per year, weight in years). A negative binomial's own shape is the prior (the
    expert's stated uncertainty about the rate); expert_years is the weight of any other estimate.
    `freq` is the estimate from before the data. `current`: the one in use, when it was calibrated from `freq`
    with (some of) these events before; it is only compared with, or the events would count twice.
    """
    now = rate_of(current) if current else rate_of(freq)
    rate0 = rate_of(freq)
    own_prior = freq["type"] == "negbin" and rate0 > 0 and float(freq.get("shape") or 0) > 0
    if own_prior:
        alpha0 = float(freq["shape"])
        expert_years = alpha0 / rate0
    else:
        alpha0 = rate0 * expert_years
    alpha = alpha0 + sum(r * w for r, w in benchmarks) + events
    beta = expert_years + sum(w for _, w in benchmarks) + years
    rate = alpha / beta
    low, high = (stats.gamma.ppf(q, alpha, scale=1 / beta) for q in (0.05, 0.95)) if alpha > 0 else (0.0, 0.0)
    observed = events / years if years > 0 else None
    return {
        "current_rate": now, "prior_rate": rate0, "observed_rate": observed, "calibrated_rate": rate,
        "interval": [float(low), float(high)], "events": events, "years": years,
        "weights": {"expert_years": expert_years, "benchmark_years": sum(w for _, w in benchmarks),
                    "data_years": years},
        # how much of the calibrated rate rests on the expert, the benchmarks and our own data
        "shares": {"expert": alpha0 / alpha if alpha > 0 else None,
                   "benchmarks": sum(r * w for r, w in benchmarks) / alpha if alpha > 0 else None,
                   "data": events / alpha if alpha > 0 else None},
        "prior": "the expert's own uncertainty" if own_prior else "the expert's estimate, worth expert_years",
        "suggested": spec_like(freq, rate),
        # the posterior predictive: a Poisson whose rate has the remaining uncertainty Gamma(alpha, beta)
        "suggested_uncertain": ({"type": "negbin", "rate": round(rate, 6), "shape": round(alpha, 6)}
                                if alpha > 0 else None),
        "change": rate / now - 1 if now > 0 else None,
    }


def _log_params(p10: float, p90: float) -> Tuple[float, float]:
    mu = (math.log(p10) + math.log(p90)) / 2
    return mu, (math.log(p90) - math.log(p10)) / (2 * Z90)


def calibrate_impact(impact: Dict[str, Any], losses: Sequence[float],
                     benchmarks: Sequence[Tuple[float, float, float]], expert_events: float = 5.0,
                     current: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """
    impact must be lognorm_p10_p90 (otherwise None: compare by hand).
    losses: observed loss per event. benchmarks: (p10, p90, weight in events). current: as in
    calibrate_frequency.
    """
    if impact.get("dist") != "lognorm_p10_p90":
        return None
    mu0, s0 = _log_params(float(impact["p10"]), float(impact["p90"]))
    parts = [(mu0, s0 ** 2, expert_events)]
    for p10, p90, w in benchmarks:
        mu, s = _log_params(p10, p90)
        parts.append((mu, s ** 2, w))
    logs = [math.log(x) for x in losses if x and x > 0]
    if logs:
        m = sum(logs) / len(logs)
        var = sum((v - m) ** 2 for v in logs) / (len(logs) - 1) if len(logs) > 1 else s0 ** 2
        parts.append((m, var, float(len(logs))))
    total = sum(w for _, _, w in parts)
    mu = sum(mu_ * w for mu_, _, w in parts) / total
    # pooled spread: within-source variance plus how far the centres disagree
    var = sum((v + (mu_ - mu) ** 2) * w for mu_, v, w in parts) / total
    sigma = math.sqrt(var)
    p10, p90 = math.exp(mu - Z90 * sigma), math.exp(mu + Z90 * sigma)
    used = current or impact   # a loss with a fitted tail is compared by its lognormal body
    now: Dict[str, Any] = used if used.get("dist") == "lognorm_p10_p90" else used.get("body") or impact
    now_median = math.exp(_log_params(float(now["p10"]), float(now["p90"]))[0])
    return {
        "current": {"p10": now["p10"], "p90": now["p90"], "median": now_median},
        "observed": {"count": len(logs), "median": math.exp(sorted(logs)[len(logs) // 2]) if logs else None,
                     "mean": sum(losses) / len(losses) if losses else None},
        "suggested": {"dist": "lognorm_p10_p90", "p10": round(p10, 2), "p90": round(p90, 2)},
        "weights": {"expert_events": expert_events, "benchmark_events": sum(w for _, _, w in benchmarks),
                    "observed_events": len(logs)},
        "change_median": math.exp(mu) / now_median - 1,
    }


# -- the tail of the loss per event: a generalised Pareto distribution (GPD) ----------------------------

TAIL_MIN_LOSSES = 50       # observed losses needed before the tail is fitted
TAIL_SHARE = 0.20          # the threshold: the losses above it are the largest 20%
TAIL_MIN_EXCEEDANCES = 10  # fewer are not fitted at all, and [calibration] tail_min_exceedances cannot be lower
TAIL_ENOUGH = 30           # losses above the threshold needed before the tail may replace the estimate's (its default)
P99_LEVEL = 0.90           # of the interval for the fitted P99
TAIL_DRAWS = 20_000        # simulated tails of the estimate, to hold the observed one against
TAIL_SIGNIFICANCE = 0.05   # heavier or lighter is said only when chance gives it at most this often
HEAVIER, LIGHTER = 1.25, 0.8   # GPD P99 / current P99 beyond these: the tail is heavier / lighter


def _gpd_quantile(p: float, u: float, xi: float, sigma: float, zeta: float) -> float:
    """The loss that a share p of the events stay below, from the GPD over u (zeta = P(X > u))."""
    tail = (1.0 - p) / zeta
    if abs(xi) < 1e-9:
        return u - sigma * math.log(tail)
    return u + sigma / xi * (tail ** (-xi) - 1.0)


def _tail_p_values(survival: Sequence[float]) -> Tuple[float, float]:
    """
    How unlikely losses this far out are if the estimate is right: (as heavy or heavier, as light or lighter).
    survival: the estimate's own chance of a loss above each observed one. If the estimate is right, those above
    its P90 are each -ln(survival) - ln(10) out with an exponential distribution, whatever the estimate's shape;
    the sum of them is held against TAIL_DRAWS sums simulated so. A fixed seed: the same losses, the same answer.
    """
    n = len(survival)
    out = -np.log(np.maximum(np.asarray(survival, dtype=float), 1e-300)) - math.log(10.0)
    observed = float(np.maximum(out, 0.0).sum())
    rng = np.random.default_rng(42)
    beyond = rng.binomial(n, 0.1, TAIL_DRAWS)
    sums = np.where(beyond > 0, rng.gamma(np.maximum(beyond, 1)), 0.0)
    return float((sums >= observed).mean()), float((sums <= observed).mean())


def p99_interval(excess: Sequence[float], u: float, n: int) -> Tuple[float, Optional[float]]:
    """
    The 90% interval of the P99 per event, from how far k of n losses are above the threshold u: the lowest and the
    highest P99 of every tail (shape, scale, share above u) that the losses do not rule out. That is every one whose log
    likelihood is within half the chi-square(1) quantile of the best (the profile likelihood interval). No random draws:
    the same losses give the same interval. The shape is taken to lie between -0.5 and 3; None as the upper end when the
    losses do not rule out the heaviest of these.

    Why not a bootstrap: refitting to losses drawn from the fitted tail held the true P99 in 75-77% of samples with 30
    losses above the threshold and in 53-63% with 10, this in 89% and 82% (docs/MODEL.md).
    """
    x = np.asarray(excess, dtype=float)
    k, unit = len(x), float(np.median(x))
    x = x / unit
    room = float(stats.chi2(1).ppf(P99_LEVEL)) / 2

    # the share above u: how much likelihood each value loses
    best = k / n
    shares = np.linspace(best * 0.05, best + (1 - best) * 0.9, 8001)
    lost = k * np.log(best / shares) + (n - k) * np.log((1 - best) / (1 - shares))
    under, over = shares < best, shares > best

    # shape and scale, through slope = shape / scale: only the slope meets the losses, so the grid is cheap
    bend = 0.05                      # the grid is even in asinh(slope / bend): fine near 0, wide far out
    slopes = (math.asinh(-(1 - 1e-9) / float(np.max(x)) / bend), math.asinh(60.0 / bend))
    scales = (math.log(0.05), math.log(20.0))
    top = -math.inf
    for closer in range(3):          # the whole field first, then twice only what the losses do not rule out
        w, s = np.linspace(*slopes, 401), np.linspace(*scales, 401)
        slope = np.sinh(w) * bend
        slope[np.abs(slope) < 1e-7] = 1e-7
        scale = np.exp(s)
        shape = slope[:, None] * scale[None, :]
        logs = np.log1p(slope[:, None] * x[None, :]).sum(axis=1)
        loglik = -k * s[None, :] - (1 + 1 / shape) * logs[:, None]
        loglik[(shape < -0.5) | (shape > 3.0)] = -math.inf
        top = max(top, float(np.max(loglik)))
        i, j = np.nonzero(loglik >= top - room)
        if closer < 2:
            dw, ds = w[1] - w[0], s[1] - s[0]
            slopes = (max(slopes[0], w[i.min()] - dw), min(slopes[1], w[i.max()] + dw))
            scales = (s[j.min()] - ds, s[j.max()] + ds)
    left = room - (top - loglik[i, j])
    low_share = np.interp(-left, -lost[under], shares[under])
    high_share = np.interp(left, lost[over], shares[over])
    xi = shape[i, j]

    def p99(share: Any) -> Any:
        return u + unit * scale[j] / xi * np.expm1(xi * np.log(share / 0.01))

    high = None if np.max(xi) > 2.9 else float(p99(high_share).max())
    return max(float(u), float(p99(low_share).min())), high


def _tail_uncertainty(excess: Sequence[float], u: float, n: int, enough: int) -> Dict[str, Any]:
    """How sure the fitted P99 is, and whether it rests on losses enough to be used."""
    k = len(excess)
    low, high = p99_interval(excess, u, n)
    warning = None
    if k < enough:
        more = max(math.ceil(enough / TAIL_SHARE) - n, 1)
        warning = (f"P99 rests on {k} losses above the threshold, and {enough} are needed to use the fitted tail: about "
                   f"{more} more losses. Until then it is for guidance only.")
    elif k < TAIL_ENOUGH:
        warning = (f"P99 rests on {k} losses above the threshold. The limit is set to {enough}, below the recommended "
                   f"{TAIL_ENOUGH}: the interval is rather too narrow, and the true P99 is more often above it than below.")
    return {"method": "profile_likelihood", "ci_level": P99_LEVEL, "n_exceedances": k, "min_exceedances": enough,
            "p99_low": low, "p99_high": high, "status": "thin_gpd" if k < max(enough, TAIL_ENOUGH) else "empirical_gpd",
            "warning": warning}


def fit_tail(impact: Dict[str, Any], losses: Sequence[float], min_exceedances: int = TAIL_ENOUGH) -> Dict[str, Any]:
    """
    Peaks over threshold: a GPD fitted (maximum likelihood) to how far the largest 20% of the
    observed losses per event exceed the threshold u, the smallest of them. Its P99 and P99.9 per
    event are compared with the current estimate's: `verdict` is heavier, lighter, similar or undecided (the
    ratio points one way, but losses drawn from the estimate itself do so too in more than 5% of cases: see
    _tail_p_values).

    The shape xi says how heavy the tail is: 0 like an exponential, > 0 a power law (a lognormal
    behaves like a small positive xi at these levels). Its 90% interval uses the asymptotic standard
    error (1 + xi) / sqrt(k) of the maximum likelihood estimate from k exceedances, so with few
    losses it is wide. xi >= 0.5 means infinite variance, xi >= 1 an infinite mean: then no
    suggestion is made.

    `suggested` is a spliced loss (risk_model.Spliced): the current lognormal cut off at u for the
    events below it (or one fitted to the losses, if the estimate is not a lognormal), and the GPD
    above it with the observed share. apply_calibration applies it only when asked (tail=True). It is
    None with fewer than min_exceedances losses above u: the fit is then for guidance only.
    `tail_uncertainty` has the 90% interval of the fitted P99 (p99_interval) and says whether it rests on enough.
    Only with at least TAIL_MIN_LOSSES positive losses; otherwise `status` says why not.
    """
    from . import risk_model
    data = sorted(float(x) for x in losses if x and x > 0)
    out: Dict[str, Any] = {"count": len(data), "min_losses": TAIL_MIN_LOSSES}
    if len(data) < TAIL_MIN_LOSSES:
        return {**out, "status": "too_few"}
    k = max(TAIL_MIN_EXCEEDANCES, int(round(TAIL_SHARE * len(data))))
    u = data[-k - 1]
    excess = [x - u for x in data if x > u]
    k = len(excess)
    if k < TAIL_MIN_EXCEEDANCES:
        return {**out, "status": "too_few"}  # many equal losses at the top
    xi, _, sigma = stats.genpareto.fit(excess, floc=0.0)
    xi, sigma = float(xi), float(sigma)
    zeta = k / len(data)
    se = (1.0 + xi) / math.sqrt(k) if xi > -0.5 else None
    gpd = {f"p{q:g}": _gpd_quantile(q / 100, u, xi, sigma, zeta) if xi < 1 else None for q in (99, 99.9)}
    current_dist = None
    try:
        current_dist = risk_model.build_impact_distribution(impact)
        current = {f"p{q:g}": float(current_dist.ppf(q / 100)) for q in (99, 99.9)} if current_dist else None
    except (ValueError, TypeError, AttributeError):
        current = None
    ratio = gpd["p99"] / current["p99"] if current and gpd["p99"] and current["p99"] > 0 else None
    verdict = None if ratio is None else "heavier" if ratio > HEAVIER else "lighter" if ratio < LIGHTER \
        else "similar"
    p_heavier = p_lighter = None
    if current_dist is not None and (verdict or xi >= 1):
        p_heavier, p_lighter = _tail_p_values([float(x) for x in current_dist.sf(np.asarray(data))])
        if (p_heavier if verdict == "heavier" else p_lighter if verdict == "lighter" else 0.0) > TAIL_SIGNIFICANCE:
            verdict = "undecided"
        if verdict is None and p_heavier <= TAIL_SIGNIFICANCE:
            verdict = "heavier"      # so heavy that its P99 is not worked out (an infinite mean)
    warnings = []
    if xi >= 1:
        warnings.append("xi >= 1: the fitted tail has an infinite mean, so it cannot be used as it is.")
    elif xi >= 0.5:
        warnings.append("xi >= 0.5: the fitted tail has an infinite variance; TVaR and P99.9 are very uncertain.")
    uncertainty = _tail_uncertainty(excess, u, len(data), min_exceedances)
    if uncertainty["warning"]:
        warnings.append(uncertainty["warning"])
    suggested = None
    if xi < 1 and k >= min_exceedances:
        # the body: the current lognormal, or one fitted to the observed losses
        if impact.get("dist") == "lognorm_p10_p90":
            body = {"dist": "lognorm_p10_p90", "p10": impact["p10"], "p90": impact["p90"]}
        else:
            logs = [math.log(x) for x in data]
            m = sum(logs) / len(logs)
            sd = math.sqrt(sum((v - m) ** 2 for v in logs) / (len(logs) - 1))
            body = {"dist": "lognorm_p10_p90", "p10": round(math.exp(m - Z90 * sd), 2),
                    "p90": round(math.exp(m + Z90 * sd), 2)}
        suggested = {"dist": "spliced", "body": body, "threshold": round(u, 2), "tail_share": round(zeta, 6),
                     "xi": round(xi, 6), "scale": round(sigma, 2)}
        try:
            risk_model.build_impact_distribution(suggested)
        except ValueError:  # e.g. a threshold below all of the body
            suggested = None
    return {**out, "status": "fitted", "threshold": u, "exceedances": k, "share_above": zeta,
            "xi": xi, "sigma": sigma,
            "xi_interval": [float(xi - Z90_TWO_SIDED * se), float(xi + Z90_TWO_SIDED * se)] if se is not None else None,
            "gpd": gpd, "current": current, "ratio_p99": ratio, "p_heavier": p_heavier, "p_lighter": p_lighter, "verdict": verdict,
            "tail_uncertainty": uncertainty, "warnings": warnings, "suggested": suggested}


def years_between(first: str, last: str) -> float:
    from datetime import date
    d0, d1 = date.fromisoformat(first[:10]), date.fromisoformat(last[:10])
    return max((d1 - d0).days + 1, 1) / 365.25


# -- does the data disagree with the estimate? (the review list, services/evidence.py) ---------------------

def disagreement(frequency: Dict[str, Any], tail: Optional[Dict[str, Any]] = None) -> list:
    """
    Why the observed events disagree with the estimate, as reasons (empty: they fit). The frequency
    disagrees when the current rate lies outside the calibrated 90% interval: the interval already
    includes the estimate itself as a prior (worth expert_years, or its own negative binomial), so a
    few years of data never flag it, and an estimate stated with much confidence takes more data. Only
    with data of our own (years > 0): benchmarks alone are no incidents. The loss is flagged when a
    tail fitted to the observed losses (fit_tail) is heavier than the estimate's.
    """
    reasons = []
    low, high = frequency["interval"]
    rate = frequency["current_rate"]
    if frequency["years"] > 0 and high > 0:
        if rate > high:
            reasons.append({"kind": "frequency_above", "text": (
                f"The estimate of {rate:.3f} events a year is above the calibrated 90% interval "
                f"{low:.3f} - {high:.3f}: {frequency['events']} events in {frequency['years']:.1f} years")})
        elif rate < low:
            reasons.append({"kind": "frequency_below", "text": (
                f"The estimate of {rate:.3f} events a year is below the calibrated 90% interval "
                f"{low:.3f} - {high:.3f}: {frequency['events']} events in {frequency['years']:.1f} years")})
    if tail and tail.get("verdict") == "heavier":
        reasons.append({"kind": "tail_heavier", "text": (
            "The largest observed losses have a heavier tail than the estimate: "
            + (f"P99 per event {tail['ratio_p99']:.1f} times the estimate's" if tail.get("ratio_p99")
               else "so heavy that the fitted one has no average"))})
    return reasons
