"""
Quantitative risk model for RiskMesh.

A risk is described by two distributions:

* frequency - how many loss events happen per year
    {"type": "poisson",   "rate": 0.5}   # on average 0.5 events/year
    {"type": "bernoulli", "p": 0.1}      # at most one event, 10% chance/year

* impact - the loss of a single event (in money)
    {"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 1_000_000}
    {"dist": "lognorm_min_p50_p90", "min": 0, "p50": 40_000, "p90": 100_000}   # shifted lognormal
    {"dist": "lognorm_percentiles", "min": 0, "p_low": 50, "low": 40_000, "p_high": 80, "high": 90_000}
    {"dist": "pert", "min": 10_000, "mode": 50_000, "max": 400_000}
    {"dist": "triangular", "min": ..., "mode": ..., "max": ...}
    {"dist": "uniform", "min": ..., "max": ...}
    {"dist": "fixed", "value": 250_000}
    {"dist": "primary_secondary", "primary": <spec>, "probability": 0.3, "secondary": <spec>}
                                         # always the primary loss; sometimes a secondary one on top
    {"dist": "mixture", "parts": [{"weight": 2, "impact": <spec>, "event": "<id>"}, ...]}
                                         # one of several kinds of events (the events under a risk)
    {"dist": "sum", "parts": [{"name": "Fine", "impact": <spec>, "probability": 0.3}, ...]}
                                         # independent losses that happen together (the consequences of an event);
                                         # a part with a probability happens in that share of the events only
    {"dist": "spliced", "body": {"dist": "lognorm_p10_p90", ...}, "threshold": u, "tail_share": 0.1,
     "xi": 0.3, "scale": 50_000}         # a lognormal body below u and a GPD tail above it (Spliced)
    {"dist": "<one of SCIPY_DISTRIBUTIONS>", "params": {...}}   # e.g. "gamma"

Annual loss for one risk = sum of `impact` over `frequency` events.
Risks are simulated independently with Monte Carlo and can be rolled up
by business unit (including child units) and for the whole organisation.
An event can also take services down for a while and so cost us and our
customers at the same time (a common shock): see consequences.py.
"""

import hashlib
import json
import math
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from . import common_failure, concentration
from .errors import ValidationError

Z90 = stats.norm.ppf(0.9)  # ~1.2816
DEFAULT_PERCENTILES = (50, 80, 90, 95, 99)
ENGINE_VERSION = "monte_carlo-4"  # bump when results change, so stored runs are not reused
SAMPLING = "stratified-1"   # how run_simulation draws (see stratified()); part of a run's settings. A closing
                            # draws as before, so ENGINE_VERSION (in its settings) is unchanged
STATISTICS = "worst-share-1"  # how figures are read from the simulated years (sample_percentile, worst_share);
                              # part of a run's settings. A closing reads its own (closing.py)
# monte_carlo-3: correlations act on top of the drivers (see dependence.py); before, they removed what a shared
# varying driver gave
# monte_carlo-4: the copula can be a t-copula and the correlations stressed in the tail (dependence.Copula); the
# Gaussian copula, the default, gives the same figures as monte_carlo-3


# =========================================================================
# Distribution helpers
# =========================================================================

# The distributions of scipy.stats that can be used by name. This is a security boundary: the name
# comes from users, and scipy.stats also holds functions (one of them starts a test run). Never look
# a user's text up in a module; add a distribution here instead.
SCIPY_DISTRIBUTIONS = frozenset({
    "alpha", "anglit", "arcsine", "argus", "beta", "betaprime", "bradford", "burr", "burr12", "cauchy", "chi",
    "chi2", "cosine", "dgamma", "dweibull", "erlang", "expon", "exponnorm", "exponpow", "exponweib", "f",
    "fatiguelife", "fisk", "foldcauchy", "foldnorm", "gamma", "genexpon", "genextreme", "gengamma", "genhalflogistic",
    "genlogistic", "gennorm", "genpareto", "gompertz", "gumbel_l", "gumbel_r", "halfcauchy", "halfgennorm",
    "halflogistic", "halfnorm", "hypsecant", "invgamma", "invgauss", "invweibull", "johnsonsb", "johnsonsu",
    "kappa3", "laplace", "laplace_asymmetric", "loggamma", "logistic", "loglaplace", "lognorm", "loguniform",
    "lomax", "maxwell", "mielke", "moyal", "nakagami", "norm", "norminvgauss", "pareto", "pearson3", "powerlaw",
    "powerlognorm", "powernorm", "rayleigh", "rdist", "recipinvgauss", "reciprocal", "rice", "semicircular",
    "skewnorm", "t", "trapezoid", "triang", "truncexpon", "truncnorm", "truncpareto", "uniform", "wald",
    "weibull_max", "weibull_min",
    "crystalball", "gausshyper", "genhyperbolic", "geninvgauss", "gibrat", "jf_skew_t", "kappa4", "ncf", "nct",
    "ncx2", "truncweibull_min", "tukeylambda",
})


def _finite(value: Any, name: str) -> float:
    """The value as an ordinary number (not true/false, NaN or infinity)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str, np.number)):
        raise ValueError(f"{name} must be a number")
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _scipy_distribution(name: Any, params: Any):
    """A frozen scipy distribution; only names in SCIPY_DISTRIBUTIONS and numeric parameters are used."""
    if not isinstance(name, str) or name not in SCIPY_DISTRIBUTIONS:
        raise ValueError(f"Unknown impact distribution: {str(name)[:50]!r}")
    family = getattr(stats, name, None)
    if not isinstance(family, stats.rv_continuous):  # not in this version of scipy
        raise ValueError(f"The distribution {name!r} is not available")
    if not isinstance(params, dict):
        raise ValueError("params must be an object with numbers")
    shapes = [x.strip() for x in family.shapes.split(",")] if family.shapes else []
    unknown = {str(p)[:50] for p in params} - {*shapes, "loc", "scale"}
    missing = [x for x in shapes if x not in params]
    if unknown or missing:
        raise ValueError(f"{name} takes the parameters {', '.join([*shapes, 'loc', 'scale'])}")
    numbers = {k: _finite(v, f"{name}: {k}") for k, v in params.items()}
    if numbers.get("scale", 1.0) <= 0:
        raise ValueError(f"{name}: scale must be above 0")
    return family(**numbers)


def check_impact(spec: Any) -> None:
    """Raises ValueError unless a loss (or duration) spec can be used in every calculation."""
    if not isinstance(spec, dict):
        raise ValueError("a distribution must be an object")
    try:
        key = json.dumps(spec, sort_keys=True)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("a distribution can only contain text and numbers") from None
    _check_impact(key)


@lru_cache(maxsize=4096)  # only what is usable is remembered; an exception is raised again each time
def _check_impact(key: str) -> None:
    spec = json.loads(key)
    try:
        dist = build_impact_distribution(spec)
        if isinstance(dist, PrimarySecondary):
            check_impact(dist.primary_spec)
            check_impact(dist.secondary_spec)
        elif isinstance(dist, (Mixture, Sum)):
            for part in dist.specs:
                check_impact(part)
        elif dist is not None:
            for what, value in (("median", dist.median()), ("average", dist.mean()), ("P99.9", dist.ppf(0.999))):
                if not math.isfinite(float(value)):
                    raise ValueError(f"the {what} of this distribution is not a finite number")
    except ValueError:
        raise
    except (TypeError, AttributeError, KeyError, ArithmeticError) as e:
        raise ValueError("the distribution cannot be calculated") from e


def _require(spec: Dict[str, Any], *keys: str):
    missing = [k for k in keys if k not in spec]
    if missing:
        raise ValueError(f"Distribution spec {spec} is missing: {', '.join(missing)}")


def _part(dist, spec: Dict[str, Any], name: str, *args):
    """ppf / cdf / mean of a distribution, where None is a fixed value."""
    if dist is not None:
        return getattr(dist, name)(*args)
    value = float(spec["value"])
    if name == "cdf":
        return (np.asarray(args[0], dtype=float) >= value).astype(float)
    return value


class PrimarySecondary:
    """
    The loss of one event: the primary loss, and with a given probability also an
    independent secondary loss. Has the parts of scipy's interface that are used for
    losses (mean, cdf, ppf, median, rvs). The analytic engine combines the two on its
    grids instead (see compound.py), so it does not depend on `cdf`.
    """
    POINTS = 2000  # equally likely values of the secondary loss, used by cdf and ppf

    def __init__(self, spec: Dict[str, Any]):
        _require(spec, "primary", "probability", "secondary")
        self.primary_spec, self.secondary_spec = spec["primary"], spec["secondary"]
        for part in (self.primary_spec, self.secondary_spec):
            if not isinstance(part, dict) or part.get("dist") == "primary_secondary":
                raise ValueError("primary_secondary needs two ordinary loss distributions")
        self.probability = float(spec["probability"])
        if not 0 <= self.probability <= 1:
            raise ValueError("primary_secondary: the probability must be between 0 and 1")
        self.primary = build_impact_distribution(self.primary_spec)
        self.secondary = build_impact_distribution(self.secondary_spec)
        self._values: Optional[np.ndarray] = None

    def mean(self) -> float:
        return float(_part(self.primary, self.primary_spec, "mean")
                     + self.probability * _part(self.secondary, self.secondary_spec, "mean"))

    def cdf(self, x):
        points = np.atleast_1d(np.asarray(x, dtype=float))
        if self._values is None:
            u = (np.arange(self.POINTS) + 0.5) / self.POINTS
            self._values = np.atleast_1d(_part(self.secondary, self.secondary_spec, "ppf", u))
        both = np.array([np.mean(_part(self.primary, self.primary_spec, "cdf", v - self._values)) for v in points])
        out = ((1 - self.probability) * np.asarray(_part(self.primary, self.primary_spec, "cdf", points))
               + self.probability * both)
        return out if np.ndim(x) else float(out[0])

    def upper(self, eps: float) -> float:
        """A loss that is exceeded with a probability of at most about 2 eps."""
        top = float(_part(self.primary, self.primary_spec, "ppf", 1 - eps))
        if self.probability > 0:
            top += max(float(_part(self.secondary, self.secondary_spec, "ppf", 1 - eps)), 0.0)
        return top

    def ppf(self, q):
        if np.ndim(q):
            return np.array([self.ppf(float(v)) for v in np.asarray(q)])
        if not 0 <= q <= 1:
            return float("nan")
        lo = float(_part(self.primary, self.primary_spec, "ppf", min(q, 1e-12)))
        hi = self.upper(min(max((1 - q) / 4, 1e-12), 0.25))
        lo = min(lo, hi)
        for _ in range(100):  # bisection: also right where the distribution jumps
            mid = (lo + hi) / 2
            if self.cdf(mid) >= q:
                hi = mid
            else:
                lo = mid
            if hi - lo <= 1e-9 * max(abs(hi), 1.0):
                break
        return float(hi)

    def median(self) -> float:
        return self.ppf(0.5)

    def rvs(self, size: int, random_state: np.random.Generator) -> np.ndarray:
        out = sample_impact(self.primary_spec, size, random_state)
        hit = random_state.random(size) < self.probability
        out[hit] += sample_impact(self.secondary_spec, int(hit.sum()), random_state)
        return out


MAX_MIXTURE_PARTS = 50


class Mixture:
    """
    The loss of one event that is one of several kinds, each with its own loss: e.g. the events
    under one risk, each kind weighted by its share of the events. Has the same parts of scipy's
    interface as PrimarySecondary.
    """

    def __init__(self, spec: Dict[str, Any]):
        _require(spec, "parts")
        parts = spec["parts"]
        if not isinstance(parts, list) or not 1 <= len(parts) <= MAX_MIXTURE_PARTS:
            raise ValueError(f"a mixture needs 1 to {MAX_MIXTURE_PARTS} parts")
        self.specs: List[Dict[str, Any]] = []
        weights = []
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("impact"), dict):
                raise ValueError("each part of a mixture needs a weight and an impact")
            if part["impact"].get("dist") == "mixture":
                raise ValueError("a mixture cannot contain another mixture")
            weight = _finite(part.get("weight"), "weight")
            if weight < 0:
                raise ValueError("the weights of a mixture cannot be negative")
            self.specs.append(part["impact"])
            weights.append(weight)
        total = sum(weights)
        if total <= 0:
            raise ValueError("the weights of a mixture must add up to more than 0")
        self.weights = np.array(weights) / total
        self.dists = [build_impact_distribution(s) for s in self.specs]

    def _each(self, name: str, *args):
        return [_part(d, s, name, *args) for d, s in zip(self.dists, self.specs)]

    def mean(self) -> float:
        return float(np.dot(self.weights, [float(m) for m in self._each("mean")]))

    def cdf(self, x):
        out = sum(w * np.asarray(c, dtype=float) for w, c in zip(self.weights, self._each("cdf", x)))
        return out if np.ndim(x) else float(out)

    def ppf(self, q):
        if np.ndim(q):
            return np.array([self.ppf(float(v)) for v in np.asarray(q)])
        if not 0 <= q <= 1:
            return float("nan")
        used = [i for i, w in enumerate(self.weights) if w > 0]
        lo = min(float(_part(self.dists[i], self.specs[i], "ppf", min(q, 1e-12))) for i in used)
        eps = min(max((1 - q) / 4, 1e-12), 0.25)
        hi = max(float(self.dists[i].upper(eps)) if isinstance(self.dists[i], (PrimarySecondary, Sum))
                 else float(_part(self.dists[i], self.specs[i], "ppf", 1 - eps)) for i in used)
        lo = min(lo, hi)
        for _ in range(100):
            mid = (lo + hi) / 2
            if self.cdf(mid) >= q:
                hi = mid
            else:
                lo = mid
            if hi - lo <= 1e-9 * max(abs(hi), 1.0):
                break
        return float(hi)

    def median(self) -> float:
        return self.ppf(0.5)

    def rvs(self, size: int, random_state: np.random.Generator) -> np.ndarray:
        which = random_state.choice(len(self.specs), size=size, p=self.weights)
        out = np.empty(size)
        for i, spec in enumerate(self.specs):
            hit = which == i
            out[hit] = sample_impact(spec, int(hit.sum()), random_state)
        return out


class Spliced:
    """
    The loss of one event as a lognormal body below a threshold u and a generalised Pareto tail
    above it (peaks over threshold):

        {"dist": "spliced", "body": {"dist": "lognorm_p10_p90", ...}, "threshold": u,
         "tail_share": P(X > u), "xi": shape, "scale": sigma}

    Below u the body is cut off at u and scaled to 1 - tail_share; above u, X - u is GPD(xi, sigma)
    with weight tail_share. xi < 1, so the mean is finite; xi >= 0.5 has an infinite variance.
    Mean, variance, cdf and percentiles are exact (closed forms), so both engines can use it.
    """

    def __init__(self, spec: Dict[str, Any]):
        _require(spec, "body", "threshold", "tail_share", "xi", "scale")
        body = spec["body"]
        if not isinstance(body, dict) or body.get("dist") != "lognorm_p10_p90":
            raise ValueError("the body of a spliced loss must be a lognormal (low P10 / high P90)")
        self.body = build_impact_distribution(body)
        self.mu, self.s = math.log(float(self.body.kwds["scale"])), float(self.body.kwds["s"])
        self.u = _finite(spec["threshold"], "threshold")
        self.zeta = _finite(spec["tail_share"], "tail_share")
        self.xi = _finite(spec["xi"], "xi")
        self.sigma = _finite(spec["scale"], "scale")
        if self.u <= 0 or not 0 < self.zeta < 1 or self.sigma <= 0:
            raise ValueError("a spliced loss needs threshold > 0, tail_share between 0 and 1 and scale > 0")
        if self.xi >= 1:
            raise ValueError("a spliced loss needs xi < 1 (otherwise the average loss is infinite)")
        self.fu = float(self.body.cdf(self.u))
        if self.fu <= 0:
            raise ValueError("the threshold of a spliced loss is below all of its body")
        self.tail = stats.genpareto(self.xi, loc=self.u, scale=self.sigma)

    def support(self):
        return 0.0, float(self.tail.support()[1])

    def _partial(self, k: int) -> float:
        """E[X^k; X < u] of the body, divided by P(X < u): the k-th moment of the cut-off body."""
        z = (math.log(self.u) - self.mu - k * self.s ** 2) / self.s
        return math.exp(k * self.mu + (k * self.s) ** 2 / 2) * float(stats.norm.cdf(z)) / self.fu

    def mean(self) -> float:
        return (1 - self.zeta) * self._partial(1) + self.zeta * float(self.tail.mean())

    def var(self) -> float:
        if self.xi >= 0.5:
            return float("inf")
        tail_square = float(self.tail.var()) + float(self.tail.mean()) ** 2
        return (1 - self.zeta) * self._partial(2) + self.zeta * tail_square - self.mean() ** 2

    def cdf(self, x):
        x = np.asarray(x, dtype=float)
        below = (1 - self.zeta) * np.asarray(self.body.cdf(np.minimum(x, self.u)), dtype=float) / self.fu
        out = np.where(x < self.u, below, (1 - self.zeta) + self.zeta * np.asarray(self.tail.cdf(x), dtype=float))
        return out if out.ndim else float(out)

    def sf(self, x):
        x = np.asarray(x, dtype=float)
        below = 1 - (1 - self.zeta) * np.asarray(self.body.cdf(np.minimum(x, self.u)), dtype=float) / self.fu
        out = np.where(x < self.u, below, self.zeta * np.asarray(self.tail.sf(x), dtype=float))
        return out if out.ndim else float(out)

    def ppf(self, q):
        q = np.asarray(q, dtype=float)
        body_q = np.clip(q / (1 - self.zeta), 0.0, 1.0) * self.fu
        tail_q = np.clip((q - (1 - self.zeta)) / self.zeta, 0.0, 1.0)
        out = np.where(q <= 1 - self.zeta, self.body.ppf(body_q), self.tail.ppf(tail_q))
        return out if out.ndim else float(out)

    def isf(self, p):
        p = np.asarray(p, dtype=float)
        out = np.where(p < self.zeta, self.tail.isf(np.clip(p / self.zeta, 0.0, 1.0)), self.ppf(1 - p))
        return out if out.ndim else float(out)

    def median(self) -> float:
        return float(self.ppf(0.5))

    def rvs(self, size: int, random_state: np.random.Generator) -> np.ndarray:
        return np.asarray(self.ppf(random_state.random(size)), dtype=float)


class Sum:
    """
    The loss of one event as the sum of several independent losses that happen together, e.g. the
    consequences of one event: recovery costs, lost revenue and a fine. A part with a `probability`
    happens in that share of the events only (independently of the other parts): ransomware that also
    leaks data in 30% of the attacks. The distribution of the sum (for cdf, ppf and median) is
    calculated with the analytic engine.
    """

    def __init__(self, spec: Dict[str, Any]):
        _require(spec, "parts")
        parts = spec["parts"]
        if not isinstance(parts, list) or not 1 <= len(parts) <= MAX_MIXTURE_PARTS:
            raise ValueError(f"a sum needs 1 to {MAX_MIXTURE_PARTS} parts")
        self.specs: List[Dict[str, Any]] = []
        self.probabilities: List[float] = []
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("impact"), dict):
                raise ValueError("each part of a sum needs an impact")
            if part["impact"].get("dist") in ("sum", "mixture"):
                raise ValueError("a part of a sum cannot be a sum or a mixture")
            p = part.get("probability", 1.0)
            if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 < float(p) <= 1:
                raise ValueError("the probability of a part of a sum must be above 0 and at most 1")
            self.specs.append(part["impact"])
            self.probabilities.append(float(p))
        self.dists = [build_impact_distribution(s) for s in self.specs]
        self._loss: Any = None

    def _distribution(self):
        if self._loss is None:
            from .compound import one_event
            self._loss = one_event(sum_parts(self))
        return self._loss

    def mean(self) -> float:
        return float(sum(p * float(_part(d, s, "mean"))
                         for d, s, p in zip(self.dists, self.specs, self.probabilities)))

    def cdf(self, x):
        loss = self._distribution()
        points = np.atleast_1d(np.asarray(x, dtype=float))
        out = np.array([loss.prob_at_most(float(v)) for v in points])
        return out if np.ndim(x) else float(out[0])

    def ppf(self, q):
        if np.ndim(q):
            return np.array([self.ppf(float(v)) for v in np.asarray(q)])
        if not 0 <= q <= 1:
            return float("nan")
        return self._distribution().quantile(min(max(q, 1e-12), 1 - 1e-12))

    def upper(self, eps: float) -> float:
        return self.ppf(1 - eps)

    def median(self) -> float:
        return self.ppf(0.5)

    def rvs(self, size: int, random_state: np.random.Generator) -> np.ndarray:
        out = np.zeros(size)
        for spec, p in zip(self.specs, self.probabilities):
            loss = sample_impact(spec, size, random_state)
            if p < 1:
                loss = np.where(random_state.random(size) < p, loss, 0.0)
            out += loss
        return out


def sum_parts(dist: "Sum") -> list:
    """The parts of a sum as points for the analytic engine: each thinned to its probability."""
    from .compound import discretise
    out: list = []
    for spec, p in zip(dist.specs, dist.probabilities):
        pieces = discretise(spec)
        if p < 1:
            if len(pieces) > 1:          # several amounts in one part (a primary and secondary loss): added first
                from .compound import Part, one_event
                loss = one_event(pieces)
                pieces = (Part(loss.x, loss.pmf, loss.mean, loss.var),)
            pieces = tuple(piece.thinned(p) for piece in pieces)
        out.extend(pieces)
    return out


def lognorm_from_percentiles(spec: Dict[str, Any]):
    """
    The loss of one event from two of its percentiles, e.g. P50 and P80 (`p_low`, `low`, `p_high`,
    `high`), as a lognormal shifted to start at `min`: below it no event costs anything. The two
    points fix the curve, so the tail above the higher one (P99, the mean) is an assumption of the
    lognormal, not something the estimate says. Never use it for the loss of a whole year: that
    does not say how often events happen or what one costs.
    """
    _require(spec, "min", "p_low", "low", "p_high", "high")
    lo, a, b = float(spec["min"]), float(spec["low"]), float(spec["high"])
    pa, pb = float(spec["p_low"]), float(spec["p_high"])
    if not 0 < pa < pb < 100:
        raise ValueError("lognorm_percentiles requires 0 < p_low < p_high < 100 (percent)")
    if not 0 <= lo < a < b:
        raise ValueError("lognorm_percentiles requires 0 <= min < low < high")
    za, zb = stats.norm.ppf(pa / 100), stats.norm.ppf(pb / 100)
    sigma = (np.log(b - lo) - np.log(a - lo)) / (zb - za)
    return stats.lognorm(s=sigma, loc=lo, scale=np.exp(np.log(a - lo) - sigma * za))


def build_impact_distribution(spec: Dict[str, Any]):
    """
    Turns an impact spec into a frozen scipy distribution
    (or None for a fixed value, handled by `sample_impact`).
    """
    dist = spec.get("dist")
    if dist == "primary_secondary":
        return PrimarySecondary(spec)
    if dist == "mixture":
        return Mixture(spec)
    if dist == "sum":
        return Sum(spec)
    if dist == "spliced":
        return Spliced(spec)
    if isinstance(dist, str) and dist in ("lognorm_p10_p90", "lognorm_min_p50_p90", "lognorm_percentiles", "pert",
                                          "triangular", "uniform", "fixed"):
        for name in ("p10", "p50", "p90", "min", "mode", "max", "value", "lambda", "low", "high", "p_low", "p_high"):
            if spec.get(name) is not None:
                _finite(spec[name], name)
    if dist == "lognorm_p10_p90":
        _require(spec, "p10", "p90")
        p10, p90 = float(spec["p10"]), float(spec["p90"])
        if not 0 < p10 < p90:
            raise ValueError("lognorm_p10_p90 requires 0 < p10 < p90")
        mu = (np.log(p10) + np.log(p90)) / 2
        sigma = (np.log(p90) - np.log(p10)) / (2 * Z90)
        return stats.lognorm(s=sigma, scale=np.exp(mu))
    if dist == "lognorm_min_p50_p90":
        # a lognormal shifted to start at the minimum, from the median and the downside (P90): the loss is never
        # below the minimum, and the median and P90 are as given
        _require(spec, "min", "p50", "p90")
        lo, p50, p90 = float(spec["min"]), float(spec["p50"]), float(spec["p90"])
        if not lo < p50 < p90:
            raise ValueError("lognorm_min_p50_p90 requires min < p50 < p90")
        return stats.lognorm(s=np.log((p90 - lo) / (p50 - lo)) / Z90, loc=lo, scale=p50 - lo)
    if dist == "lognorm_percentiles":
        return lognorm_from_percentiles(spec)
    if dist in ("pert", "triangular"):
        _require(spec, "min", "mode", "max")
        lo, mode, hi = float(spec["min"]), float(spec["mode"]), float(spec["max"])
        if not lo <= mode <= hi or lo == hi:
            raise ValueError(f"{dist} requires min <= mode <= max and min < max")
        width = hi - lo
        if dist == "triangular":
            return stats.triang(c=(mode - lo) / width, loc=lo, scale=width)
        lam = float(spec.get("lambda", 4.0))  # classic PERT uses 4
        a = 1 + lam * (mode - lo) / width
        b = 1 + lam * (hi - mode) / width
        return stats.beta(a, b, loc=lo, scale=width)
    if dist == "uniform":
        _require(spec, "min", "max")
        lo, hi = float(spec["min"]), float(spec["max"])
        if not lo < hi:
            raise ValueError("uniform requires min < max")
        return stats.uniform(loc=lo, scale=hi - lo)
    if dist == "fixed":
        _require(spec, "value")
        _finite(spec["value"], "value")
        return None
    return _scipy_distribution(dist, spec.get("params") or {})


def validate_frequency(spec: Dict[str, Any]):
    ftype = spec.get("type")
    for name in ("rate", "p", "shape", "rate_p90"):
        if spec.get(name) is not None:
            _finite(spec[name], name)
    if ftype == "poisson":
        _require(spec, "rate")
        if float(spec["rate"]) < 0:
            raise ValueError("Poisson rate must be >= 0")
    elif ftype == "bernoulli":
        _require(spec, "p")
        if not 0 <= float(spec["p"]) <= 1:
            raise ValueError("Bernoulli p must be between 0 and 1")
    elif ftype == "negbin":
        # a Poisson whose rate is itself uncertain: rate ~ Gamma(shape, mean `rate`)
        _require(spec, "rate", "shape")
        if float(spec["rate"]) < 0 or float(spec["shape"]) <= 0:
            raise ValueError("negbin needs rate >= 0 and shape > 0")
    else:
        raise ValueError(f"Unknown frequency type: {ftype!r}")


def sample_frequency(spec: Dict[str, Any], n: int, rng: np.random.Generator) -> np.ndarray:
    validate_frequency(spec)
    if spec["type"] == "poisson":
        return rng.poisson(float(spec["rate"]), size=n)
    if spec["type"] == "negbin":
        return negbin_counts(spec, n, rng)
    return (rng.random(n) < float(spec["p"])).astype(np.int64)


def negbin_params(spec: Dict[str, Any]):
    """numpy/scipy (n, p) for a negbin spec with mean `rate` and gamma `shape`."""
    k, m = float(spec["shape"]), float(spec["rate"])
    return k, k / (k + m)


def negbin_counts(spec: Dict[str, Any], n: int, rng: np.random.Generator) -> np.ndarray:
    if float(spec["rate"]) == 0:
        return np.zeros(n, dtype=np.int64)
    k, p = negbin_params(spec)
    return rng.negative_binomial(k, p, size=n)


def negbin_from_range(rate: float, rate_p90: float) -> Dict[str, Any]:
    """
    The negbin whose rate has mean `rate` and a 90th percentile `rate_p90` (an expert's
    "typically 2 a year, up to 4"). rate_p90 == rate gives an (almost) plain Poisson.
    """
    from scipy.optimize import brentq
    if rate <= 0:
        return {"type": "poisson", "rate": 0.0}
    if rate_p90 <= rate * 1.0001:
        return {"type": "poisson", "rate": rate}

    def gap(log_k):
        k = float(np.exp(log_k))
        return stats.gamma.ppf(0.9, k, scale=rate / k) - rate_p90
    # P90/mean of a gamma falls with the shape from about 2.7 (shape ~0.45) towards 1; a wider
    # range than that is not reachable, and is refused rather than changed in silence
    lo, hi = np.log(0.45), np.log(1e6)
    widest = float(stats.gamma.ppf(0.9, 0.45, scale=rate / 0.45))
    if rate_p90 > widest * 1.001:
        raise ValueError(f"a rate of {rate:g} a year with a high estimate (P90) of {rate_p90:g} is wider than the model "
                         f"can express: at most {widest:.3g} for this rate. The rate is the average; if {rate:g} is the "
                         "most likely or middle value, the average is higher: give that, or split the risk in two")
    log_k = lo if gap(lo) <= 0 else brentq(gap, lo, hi)
    spec = {"type": "negbin", "rate": round(rate, 6), "shape": round(float(np.exp(log_k)), 6)}
    spec["rate_p90"] = round(rate_p90_of(spec), 6)
    return spec


def normalise_frequency(spec: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A negbin given as rate + rate_p90 gets its shape; one given with a shape gets its rate_p90 (for display)."""
    if not spec or spec.get("type") != "negbin":
        return spec
    for name in ("rate", "rate_p90", "shape"):
        if spec.get(name) is not None:
            _finite(spec[name], name)
    if spec.get("rate_p90") is not None and spec.get("rate") is not None:
        if float(spec["rate_p90"]) < float(spec["rate"]):
            raise ValueError("the high estimate (P90) of the rate is below the rate")
        return negbin_from_range(float(spec["rate"]), float(spec["rate_p90"]))
    _require(spec, "rate", "shape")
    return {**spec, "rate_p90": round(rate_p90_of(spec), 6)}


def rate_p90_of(spec: Dict[str, Any]) -> float:
    """The 90th percentile of the uncertain rate of a negbin spec."""
    k, m = float(spec["shape"]), float(spec["rate"])
    return float(stats.gamma.ppf(0.9, k, scale=m / k))


def sample_impact(spec: Dict[str, Any], n: int, rng: np.random.Generator) -> np.ndarray:
    if n == 0:
        return np.empty(0)
    dist = build_impact_distribution(spec)
    if dist is None:
        return np.full(n, float(spec["value"]))
    return np.asarray(dist.rvs(size=n, random_state=rng), dtype=float)


def expected_annual_loss(frequency: Dict[str, Any], impact) -> float:
    """Analytical expected annual loss (E[N] * E[X]). `impact` is a spec or a consequences.Severity."""
    validate_frequency(frequency)
    en = float(frequency["p"]) if frequency["type"] == "bernoulli" else float(frequency["rate"])
    if hasattr(impact, "mean"):
        return en * impact.mean()
    dist = build_impact_distribution(impact)
    ex = float(impact["value"]) if dist is None else float(dist.mean())
    return en * ex


# =========================================================================
# Qualitative scores (1-5) derived from the quantitative specs
# =========================================================================

# Likelihood: probability of at least one event per year
DEFAULT_LIKELIHOOD_BANDS = (0.05, 0.20, 0.50, 0.80)
# Impact: median loss of a single event (currency units)
DEFAULT_IMPACT_BANDS = (50_000, 250_000, 1_000_000, 5_000_000)
SEVERITY_LEVELS = ("Very Low", "Low", "Medium", "High", "Very High")


def annual_event_probability(frequency: Dict[str, Any]) -> float:
    """P(at least one event in a year)."""
    validate_frequency(frequency)
    if frequency["type"] == "poisson":
        return float(1 - np.exp(-float(frequency["rate"])))
    if frequency["type"] == "negbin":
        k, p = negbin_params(frequency)
        return float(1 - p ** k)
    return float(frequency["p"])


def typical_event_loss(impact) -> float:
    """Median loss of one event. `impact` is a spec or a consequences.Severity."""
    if hasattr(impact, "median"):
        return impact.median()
    dist = build_impact_distribution(impact)
    return float(impact["value"]) if dist is None else float(dist.median())


def to_band(value: float, bands) -> int:
    """1 + number of thresholds reached -> 1..len(bands)+1."""
    return 1 + sum(1 for b in bands if value >= b)


def severity_level(score: int) -> str:
    """Score = likelihood x impact (1..25) -> label, same cut-offs as a 5x5 heat map."""
    if score >= 16:
        return "Very High"
    if score >= 9:
        return "High"
    if score >= 4:
        return "Medium"
    if score >= 2:
        return "Low"
    return "Very Low"


def risk_scores(frequency: Dict[str, Any], impact,
                likelihood_bands=DEFAULT_LIKELIHOOD_BANDS,
                impact_bands=DEFAULT_IMPACT_BANDS) -> Dict[str, Any]:
    likelihood = to_band(annual_event_probability(frequency), likelihood_bands)
    impact_score = to_band(typical_event_loss(impact), impact_bands)
    score = likelihood * impact_score
    return {
        "likelihood": likelihood,
        "impact": impact_score,
        "score": score,
        "level": severity_level(score),
        "annual_probability": annual_event_probability(frequency),
        "typical_event_loss": typical_event_loss(impact),
        "expected_annual_loss": expected_annual_loss(frequency, impact),
        # seldom enough for the lowest likelihood band but one event costs what the two highest impact bands do: the
        # score is low, and the risk can still decide the bad years
        "rare_severe": likelihood == 1 and expected_annual_loss({"type": "poisson", "rate": 1.0}, impact)
        >= sorted(impact_bands)[-2:][0],
    }


def summarize_distribution(dist_type: str, **params) -> Dict[str, Any]:
    """
    Analytical summary (P10/P50/P90, mean, std, skew, kurtosis)
    of a named scipy.stats distribution. Values are plain floats
    so the result can be stored as JSON.
    """
    dist = _scipy_distribution(dist_type, params)
    skew, kurt = dist.stats(moments="sk")
    return {
        "dist_type": dist_type,
        "params": params,
        "p10": float(dist.ppf(0.1)),
        "p50": float(dist.ppf(0.5)),
        "p90": float(dist.ppf(0.9)),
        "mean": float(dist.mean()),
        "std": float(dist.std()),
        "skew": float(skew),
        "kurtosis": float(kurt),
    }


# =========================================================================
# Monte Carlo simulation
# =========================================================================

# Stratified sampling (Latin hypercube). A simulation's precision is limited by how far its random
# draws happen to be from their distribution: 10,000 years of a 1-in-100 risk have 100 events, give
# or take 10, and its 100 largest losses can be unusually large or small. Stratified, the years of a
# batch (BATCHES batches, as for the standard errors) take each of n equal slices of probability once
# (in random order): the number of events in a year, each event's loss and each driver's shock are
# the inverse distribution function at (slice + uniform) / n. Each draw on its own is still
# distributed exactly right, and different risks, drivers and batches are independent, so nothing
# else changes; but within a batch the draws are spread evenly over their distribution, which makes
# the totals (the tail especially) less noisy. Per batch, so that the batches stay independent and
# their spread still measures the precision (sampling_errors). Where the inverse is not cheap (event
# counts given a driver, which differ per year; losses of a non-standard distribution or with
# consequences) the draws are as before.

def batch_edges(n: int) -> np.ndarray:
    """Where the batches of n years (or events) begin, and n at the end."""
    if not n:
        return np.zeros(1, dtype=int)
    sizes = [len(b) for b in np.array_split(np.empty(n), min(BATCHES, n))]   # as sampling_errors splits them
    return np.concatenate([[0], np.cumsum(sizes)]).astype(int)


def stratified(edges: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Uniforms: in each batch [edges[i], edges[i+1]) of m draws, one in each m-th of (0, 1), in random order."""
    out = np.empty(int(edges[-1]))
    for a, b in zip(edges[:-1], edges[1:]):
        m = int(b - a)
        if m:
            out[a:b] = (rng.permutation(m) + rng.random(m)) / m
    return out


def _counts_at(spec: Dict[str, Any], u: np.ndarray) -> np.ndarray:
    """The numbers of events at these probabilities (the inverse of their distribution function)."""
    validate_frequency(spec)
    if spec["type"] == "bernoulli":
        return (u < float(spec["p"])).astype(np.int64)
    if spec["type"] == "poisson":
        dist = stats.poisson(float(spec["rate"]))
    else:
        if float(spec["rate"]) == 0:
            return np.zeros(len(u), dtype=np.int64)
        dist = stats.nbinom(*negbin_params(spec))
    top = int(dist.ppf(1 - 1e-15)) + 1
    table = dist.cdf(np.arange(top + 1))
    return np.minimum(np.searchsorted(table, u, side="right"), top).astype(np.int64)


def _cheap_inverse(dist: Any) -> bool:
    """Whether the loss distribution has its own inverse (scipy's generic one solves for each value)."""
    family = getattr(dist, "dist", None)
    return isinstance(family, stats.rv_continuous) and type(family)._ppf is not stats.rv_continuous._ppf


def _losses_at(spec: Dict[str, Any], counts: np.ndarray, year_edges: np.ndarray, rng: np.random.Generator):
    """The losses of the events of these years, stratified per batch of years where that is cheap."""
    n = int(counts.sum())
    dist = build_impact_distribution(spec) if n else None
    if n == 0 or dist is None or not _cheap_inverse(dist):
        return sample_impact(spec, n, rng)
    ends = np.cumsum(counts)
    edges = np.unique(np.concatenate([[0], ends[year_edges[1:] - 1]]))
    return np.asarray(dist.ppf(stratified(edges, rng)), dtype=float)


RECOVERED = "insurance:recovered"   # the key of what a policy's per-event terms recover (domain/insurance.py)


def _recovered(trial_index: np.ndarray, losses: np.ndarray, n_trials: int,
               cover: Optional[Dict[str, Any]]) -> Dict[str, np.ndarray]:
    """{RECOVERED: per year, what the per-event terms recover of these events}, or {} without a cover."""
    if cover is None:
        return {}
    from .insurance import recovered_per_event
    return {RECOVERED: np.bincount(trial_index, weights=recovered_per_event(losses, cover), minlength=n_trials)}


def simulate_annual_loss(frequency: Dict[str, Any], impact: Dict[str, Any],
                         n_trials: int, rng: np.random.Generator, stratify: bool = False) -> np.ndarray:
    """
    Simulates the annual loss of one risk. Returns an array of length
    n_trials, one total loss per simulated year. With stratify, see stratified().
    """
    return _annual(frequency, impact, n_trials, rng, stratify)[0]


def _annual(frequency: Dict[str, Any], impact: Dict[str, Any], n_trials: int, rng: np.random.Generator,
            stratify: bool = False, cover: Optional[Dict[str, Any]] = None):
    """simulate_annual_loss, and {RECOVERED: per year} with a cover (the same random numbers either way)."""
    if stratify:
        edges = batch_edges(n_trials)
        counts = _counts_at(frequency, stratified(edges, rng))
        impacts = _losses_at(impact, counts, edges, rng)
    else:
        counts = sample_frequency(frequency, n_trials, rng)
        impacts = sample_impact(impact, int(counts.sum()), rng)
    trial_index = np.repeat(np.arange(n_trials), counts)
    return (np.bincount(trial_index, weights=impacts, minlength=n_trials),
            _recovered(trial_index, impacts, n_trials, cover))


def simulate_driven(frequency: Dict[str, Any], severity, n_trials: int, rng: np.random.Generator,
                    freq_mult: np.ndarray, impact_mult: np.ndarray, stratify: bool = False,
                    cover: Optional[Dict[str, Any]] = None):
    """
    Like simulate_with_consequences, but each simulated year has its own multiplier on the
    frequency and on the loss per event (from the drivers behind the risk). `severity` is an
    impact spec or a consequences.Severity. Returns (annual losses, {term key: annual losses}).
    """
    validate_frequency(frequency)
    if frequency["type"] == "poisson":
        counts = rng.poisson(float(frequency["rate"]) * freq_mult)
    elif frequency["type"] == "negbin":
        k, m = float(frequency["shape"]), float(frequency["rate"])
        rates = rng.gamma(k, m / k, size=n_trials) * freq_mult if m > 0 else np.zeros(n_trials)
        counts = rng.poisson(rates)
    else:
        counts = (rng.random(n_trials) < np.minimum(float(frequency["p"]) * freq_mult, 1.0)).astype(np.int64)
    n = int(counts.sum())
    trial_index = np.repeat(np.arange(n_trials), counts)
    scale = impact_mult[trial_index]
    if hasattr(severity, "sample"):
        losses, parts = severity.sample(n, rng)
    elif stratify:
        losses, parts = _losses_at(severity, counts, batch_edges(n_trials), rng), {}
    else:
        losses, parts = sample_impact(severity, n, rng), {}
    total = np.bincount(trial_index, weights=losses * scale, minlength=n_trials)
    return total, {**{k: np.bincount(trial_index, weights=v * scale, minlength=n_trials) for k, v in parts.items()},
                   **_recovered(trial_index, losses * scale, n_trials, cover)}


def driver_multipliers(links: List[Dict[str, Any]], shocks: Dict[str, np.ndarray], n_trials: int):
    """
    Yearly multipliers on frequency and loss from a risk's drivers. Each link has the driver's
    sigma (log-scale spread) and the sensitivities f and i; the multiplier of one link is
    exp(s*sigma*Z - (s*sigma)^2/2), so on average it is 1 (frequency times loss together, too): the
    drivers' levels are already in the specs, the variation only makes the years differ - together
    for all risks of a driver. A link with a chance "p" is a failure of controls (common_failure.py).
    """
    log_f = np.zeros(n_trials)
    log_i = np.zeros(n_trials)
    for link in links:
        z = shocks[link["id"]]
        if "p" in link:      # controls that fail together: it happens in the year or it does not
            more_f, more_i = common_failure.multipliers(link, z > stats.norm.isf(float(link["p"])))
            log_f += more_f
            log_i += more_i
            continue
        af = float(link.get("f") or 0.0) * float(link["sigma"])
        ai = float(link.get("i") or 0.0) * float(link["sigma"])
        log_f += af * z - af * af / 2
        # frequency and loss move with the same shock; the extra -af*ai keeps E[frequency x loss] = 1,
        # so the expected annual loss stays the estimate's
        log_i += ai * z - ai * ai / 2 - af * ai
    return np.exp(log_f), np.exp(log_i)


def simulate_with_consequences(frequency: Dict[str, Any], severity, n_trials: int,
                               rng: np.random.Generator, stratify: bool = False,
                               cover: Optional[Dict[str, Any]] = None):
    """Like simulate_annual_loss for a consequences.Severity; also returns the annual loss per term key."""
    counts = (_counts_at(frequency, stratified(batch_edges(n_trials), rng)) if stratify
              else sample_frequency(frequency, n_trials, rng))
    losses, parts = severity.sample(int(counts.sum()), rng)
    trial_index = np.repeat(np.arange(n_trials), counts)
    total = np.bincount(trial_index, weights=losses, minlength=n_trials)
    return total, {**{k: np.bincount(trial_index, weights=v, minlength=n_trials) for k, v in parts.items()},
                   **_recovered(trial_index, losses, n_trials, cover)}


def sample_percentile(losses: np.ndarray, p: float) -> float:
    """
    The p-th percentile of simulated years as the analytic engine and closing define it: the smallest
    simulated loss that at least p% of the years do not exceed. Always a loss that was simulated,
    never a value between two (which at a jump would be an amount that cannot occur).
    """
    return float(np.percentile(losses, p, method="inverted_cdf"))


def worst_share(total: np.ndarray, level: float) -> Tuple[float, np.ndarray, float]:
    """
    (VaR, weights, years) for exactly the worst (100 - level)% of the years: each year above the VaR
    counts fully, and the years at the VaR share what is left, so that the weights add up to
    `years` = n (1 - level/100) even when many years have the same loss. TVaR = weights . total / years.
    """
    total = np.asarray(total, dtype=float)
    years = total.size * (1 - level / 100)
    var = sample_percentile(total, level)
    above, at = total > var, total == var
    weights = above.astype(float)
    if at.any():
        weights[at] = max(years - float(above.sum()), 0.0) / float(at.sum())
    return var, weights, years


def loss_statistics(losses: np.ndarray,
                    percentiles: Iterable[float] = DEFAULT_PERCENTILES,
                    tail_level: float = 99) -> Dict[str, float]:
    """
    Key figures for a simulated annual-loss sample:
    mean (expected annual loss), std, chosen percentiles (VaR),
    TVaR / expected shortfall at `tail_level`, and P(loss > 0).
    """
    losses = np.asarray(losses, dtype=float)
    result = {
        "mean": float(losses.mean()),
        "std": float(losses.std()),
        "max": float(losses.max()),
        "prob_any_loss": float((losses > 0).mean()),
    }
    for p in percentiles:
        result[f"p{p:g}"] = sample_percentile(losses, p)
    var, weights, years = worst_share(losses, tail_level)   # the mean of exactly the worst years
    result[f"tvar{tail_level:g}"] = float(weights @ losses / years) if years > 0 else var
    return result


BATCHES = 20   # batches for the standard errors of simulated percentiles


def sampling_errors(losses: np.ndarray, percentiles: Iterable[float] = DEFAULT_PERCENTILES,
                    tail_level: float = 99, batches: int = BATCHES,
                    stratified_draws: bool = False) -> Dict[str, Optional[float]]:
    """
    The standard error of each figure of `loss_statistics` that comes from a sample: how far it may
    be from the figure an endless simulation would give. The mean's is std / sqrt(n); a percentile's
    and the TVaR's come from batch means: the years are split into `batches` groups, the figure is
    worked out in each, and the spread of those (divided by sqrt(batches)) is the error of the figure
    from all the years. A batch must hold some tail years, so with too few years a figure gets None.

    With stratified_draws (see stratified(): the batches are then the strata's batches), a batch's
    own percentile is spread less than the percentile of all the years, and the batches' spread
    understates the error (by a quarter at P99, in tests). So the larger of that and a linearised
    error is given: the spread over the batches of the share of years at or below the percentile of
    all the years, divided by the density there (and for the TVaR, of the mean of VaR + (loss -
    VaR)+ / (1 - level)). The mean's (std / sqrt(n)) is then on the safe side.
    """
    losses = np.asarray(losses, dtype=float)
    n = losses.size
    out: Dict[str, Optional[float]] = {"mean": float(losses.std(ddof=1) / np.sqrt(n)) if n > 1 else None}
    groups = np.array_split(losses, batches) if n >= batches else []
    for p in percentiles:
        enough = len(groups) and n / batches * (1 - p / 100) >= 5
        out[f"p{p:g}"] = (float(np.std([sample_percentile(g, p) for g in groups], ddof=1) / np.sqrt(batches))
                          if enough else None)
        if enough and stratified_draws:
            out[f"p{p:g}"] = max(out[f"p{p:g}"] or 0.0, _linearised(losses, groups, p / 100))
    if len(groups) and n / batches * (1 - tail_level / 100) >= 5:
        tvars = []
        for g in groups:
            _, weights, years = worst_share(g, tail_level)
            tvars.append(weights @ g / years)
        out[f"tvar{tail_level:g}"] = float(np.std(tvars, ddof=1) / np.sqrt(batches))
        if stratified_draws:
            q = tail_level / 100
            var = sample_percentile(losses, tail_level)
            beyond = [float(np.mean(var + np.maximum(g - var, 0.0) / (1 - q))) for g in groups]
            out[f"tvar{tail_level:g}"] = max(out[f"tvar{tail_level:g}"] or 0.0,
                                             float(np.std(beyond, ddof=1) / np.sqrt(batches)))
    else:
        out[f"tvar{tail_level:g}"] = None
    return out


def _linearised(losses: np.ndarray, groups: List[np.ndarray], q: float) -> float:
    """The standard error of the q-quantile from the batches' shares at or below it, over the density there."""
    at = float(np.quantile(losses, q))
    d = min((1 - q) / 2, q / 2, 0.02)
    width = float(np.quantile(losses, q + d) - np.quantile(losses, q - d))
    if not width > 0:   # an atom (e.g. no loss at all): the percentile does not move
        return 0.0
    shares = [float(np.mean(g <= at)) for g in groups]
    return float(np.std(shares, ddof=1) / np.sqrt(len(groups))) * width / (2 * d)


def tail_contributions(parts: Dict[str, np.ndarray], level: float = 99) -> Dict[str, Any]:
    """
    Euler allocation of TVaR (expected shortfall) at `level`: each part's contribution is its
    average loss in the tail years, exactly the worst (100 - level)% of the years (worst_share: the
    years at the total's VaR count with the share that is left). The tail is the same as in
    `loss_statistics`, so the contributions add up exactly to the total's TVaR. A part with no losses in the tail contributes nothing, however large its own
    tail is. Each contribution comes with its standard error, from the tail years alone.
    """
    if not 0 < level < 100:
        raise ValueError("level must be between 0 and 100")
    if not parts:
        raise ValueError("there is nothing to allocate")
    total = np.sum(list(parts.values()), axis=0)
    var, weights, share = worst_share(total, level)
    tail = weights > 0
    years = int(tail.sum())
    w = weights[tail]
    contributions = {}
    for key, losses in parts.items():
        in_tail = np.asarray(losses, dtype=float)[tail]
        mean = float(w @ in_tail / share)
        contributions[key] = {
            "contribution": mean,
            "std_error": float(np.sqrt(w @ (in_tail - mean) ** 2 / share) / np.sqrt(share)) if years > 1 else None,
        }
    return {"level": level, "var": var, "tvar": float(w @ total[tail] / share), "tail_years": years,
            "contributions": contributions}


def allocation_breakdown(alloc: Dict[str, Any], risks: Dict[str, Dict[str, Any]],
                         business_units: Dict[str, Dict[str, Any]], means: Dict[str, float]) -> Dict[str, Any]:
    """
    An allocation of TVaR to the risks (tail_contributions, or euler.contributions) with the same
    contributions added up per business unit (own risks, and with the units below) and per category.
    Each risk is in one unit and one category, so the contributions of the risks, of the units' own
    risks and of the categories each add up to the total's TVaR.
    """
    tvar, mine = alloc["tvar"], alloc["contributions"]
    children: Dict[Optional[str], List[str]] = {}
    for bu_id, bu in business_units.items():
        children.setdefault(bu.get("parent_id"), []).append(bu_id)

    def below(unit_id: str) -> set:
        out, stack = set(), [unit_id]
        while stack:
            current = stack.pop()
            if current not in out:
                out.add(current)
                stack.extend(children.get(current, []))
        return out

    def share(value: float) -> Optional[float]:
        return value / tvar if tvar > 0 else None

    def row(ids: List[str]) -> Dict[str, Any]:
        value = sum(mine[i]["contribution"] for i in ids)
        return {"risk_count": len(ids), "contribution": value, "share": share(value)}

    rows = []
    for rid, c in mine.items():
        r = risks[rid]
        rows.append({"id": rid, "name": r["name"], "business_unit_id": r.get("business_unit_id"),
                     "category": r.get("category") or None, "std_error": None, **c,
                     "share": share(c["contribution"]), "mean": means[rid]})
    rows.sort(key=lambda r: r["contribution"], reverse=True)
    units = []
    for bu_id, bu in business_units.items():
        own = [rid for rid in mine if risks[rid].get("business_unit_id") == bu_id]
        under = below(bu_id)
        rolled = [rid for rid in mine if risks[rid].get("business_unit_id") in under]
        if rolled:
            units.append({"id": bu_id, "name": bu["name"], "parent_id": bu.get("parent_id"),
                          "own": row(own), "rolled_up": row(rolled)})
    units.sort(key=lambda u: u["rolled_up"]["contribution"], reverse=True)
    by_category: Dict[Optional[str], List[str]] = {}
    for rid in mine:
        by_category.setdefault(risks[rid].get("category") or None, []).append(rid)
    categories = sorted(({"category": k, **row(v)} for k, v in by_category.items()),
                        key=lambda c: c["contribution"], reverse=True)
    mean_by_category: Dict[Optional[str], float] = {}
    for rid in mine:
        key = risks[rid].get("category") or None
        mean_by_category[key] = mean_by_category.get(key, 0.0) + float(means[rid])
    own_units = [u["own"]["contribution"] for u in units]
    concentration_ = {
        "tail": {"risks": concentration.measure(c["contribution"] for c in mine.values()),
                 "categories": concentration.measure(c["contribution"] for c in categories),
                 "business_units": concentration.measure(own_units)},
        "expected_loss": {"risks": concentration.measure(float(means[rid]) for rid in mine),
                          "categories": concentration.measure(mean_by_category.values())},
    }
    return {"level": alloc["level"], "var": alloc["var"], "tvar": tvar, "tail_years": alloc.get("tail_years"),
            "risks": rows, "business_units": units, "categories": categories, "concentration": concentration_}


def loss_exceedance_curve(losses: np.ndarray, n_points: int = 20) -> List[Dict[str, float]]:
    """
    Points on the loss exceedance curve: for each loss threshold,
    the probability that annual loss exceeds it.
    """
    losses = np.asarray(losses, dtype=float)
    positive = losses[losses > 0]
    if positive.size == 0:
        return []
    thresholds = np.quantile(positive, np.linspace(0, 0.999, n_points))
    return [{"loss": float(t), "prob_exceed": float((losses > t).mean())}
            for t in np.unique(thresholds)]


class SimulationResult:
    """
    Holds simulated annual losses per risk and offers roll-ups.
    """
    def __init__(self, n_trials: int, seed: Optional[int],
                 risk_losses: Dict[str, np.ndarray], risks: Dict[str, Dict[str, Any]],
                 business_units: Dict[str, Dict[str, Any]],
                 term_losses: Optional[Dict[str, np.ndarray]] = None,
                 term_info: Optional[Dict[str, Dict[str, Any]]] = None,
                 correlation: Optional[Dict[str, Any]] = None, stratified_draws: bool = False):
        self.correlation = correlation  # what was applied (pairs with achieved loss correlation)
        self.stratified_draws = stratified_draws   # see stratified()
        self.term_losses = term_losses or {}   # annual consequence losses per customer/service key
        self.term_info = term_info or {}
        self.n_trials = n_trials
        self.seed = seed
        self.risk_losses = risk_losses
        self.risks = risks
        self.business_units = business_units
        self.policies: List[Dict[str, Any]] = []        # insurance in force (domain/insurance.py)
        self.recovered: Dict[str, np.ndarray] = {}      # per risk and year, what the per-event terms recover

    def _descendants(self, unit_id: str) -> List[str]:
        """unit_id plus all of its (grand)children."""
        children: Dict[Optional[str], List[str]] = {}
        for bu_id, bu in self.business_units.items():
            children.setdefault(bu.get("parent_id"), []).append(bu_id)
        out, stack = [], [unit_id]
        while stack:
            current = stack.pop()
            if current in out:
                continue  # guard against cycles
            out.append(current)
            stack.extend(children.get(current, []))
        return out

    def unit_losses(self, unit_id: str, include_children: bool = True) -> np.ndarray:
        units = set(self._descendants(unit_id) if include_children else [unit_id])
        total = np.zeros(self.n_trials)
        for risk_id, losses in self.risk_losses.items():
            if self.risks[risk_id].get("business_unit_id") in units:
                total += losses
        return total

    def total_losses(self) -> np.ndarray:
        total = np.zeros(self.n_trials)
        for losses in self.risk_losses.values():
            total += losses
        return total

    def prob_exceed(self, losses: np.ndarray) -> Callable[[float], float]:
        return lambda x: float((losses > x).mean())

    def tail_allocation(self, level: float = 99) -> Dict[str, Any]:
        """
        Who causes the bad years: TVaR at `level` split over the risks (Euler allocation), and the
        same contributions added up per business unit and per category (see allocation_breakdown).
        """
        alloc = tail_contributions(self.risk_losses, level)
        means = {rid: float(losses.mean()) for rid, losses in self.risk_losses.items()}
        return {"engine": "monte_carlo", "n_trials": self.n_trials, "seed": self.seed,
                **allocation_breakdown(alloc, self.risks, self.business_units, means)}

    def report(self, percentiles: Iterable[float] = DEFAULT_PERCENTILES,
               appetites: Optional[List[Dict[str, Any]]] = None,
               objectives: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """JSON-serialisable summary of the whole simulation (with appetites: whether each is kept)."""
        percentiles = tuple(percentiles)
        per_risk = []
        for risk_id, losses in self.risk_losses.items():
            risk = self.risks[risk_id]
            per_risk.append({
                "id": risk_id,
                "name": risk["name"],
                "business_unit_id": risk.get("business_unit_id"),
                **loss_statistics(losses, percentiles),
            })
        per_risk.sort(key=lambda r: r["mean"], reverse=True)

        per_unit = []
        for bu_id, bu in self.business_units.items():
            own = self.unit_losses(bu_id, include_children=False)
            rolled = self.unit_losses(bu_id, include_children=True)
            per_unit.append({
                "id": bu_id,
                "name": bu["name"],
                "parent_id": bu.get("parent_id"),
                "own": loss_statistics(own, percentiles),
                "rolled_up": loss_statistics(rolled, percentiles),
            })

        total = self.total_losses()
        # Diversification: sum of stand-alone P99s vs. P99 of the total
        standalone_p99 = sum(sample_percentile(x, 99) for x in self.risk_losses.values())
        total_stats = loss_statistics(total, percentiles)
        report: Dict[str, Any] = {
            "n_trials": self.n_trials,
            "seed": self.seed,
            "total": total_stats,
            # how far each total figure may be from an endless simulation's (see sampling_errors)
            "total_std_errors": sampling_errors(total, percentiles, stratified_draws=self.stratified_draws),
            "diversification_benefit_p99": standalone_p99 - total_stats["p99"],
            "loss_exceedance_curve": loss_exceedance_curve(total),
            "risks": per_risk,
            "business_units": per_unit,
        }
        if self.term_losses:
            stats: Dict[str, Dict[str, Any]] = {}
            for k, v in self.term_losses.items():
                stats[k] = loss_statistics(v, percentiles)
                cap = self.term_info.get(k, {}).get("annual_cap")
                if cap is not None:
                    stats[k]["capped"] = loss_statistics(np.minimum(v, cap), percentiles)
            report["consequences"] = consequence_report(stats, self.term_info, totals_capped=True)
        if self.correlation:
            report["correlation"] = self.correlation
        if self.policies:
            from .insurance import simulated_block
            report["insurance"] = simulated_block(self.policies, self.risk_losses, self.recovered, percentiles,
                                                  appetites, self.stratified_draws, self.n_trials, self.seed)
        if appetites:
            from .appetite import evaluate
            report["appetite"] = []
            for a in appetites:
                losses = self.unit_losses(a["business_unit_id"]) if a.get("business_unit_id") else total
                report["appetite"].append(evaluate(a, self.prob_exceed(losses), loss_statistics(losses, percentiles),
                                                   loss_exceedance_curve(losses)))
        if objectives:
            from .objectives import evaluate as evaluate_objective
            report["objectives"] = []
            for o in objectives:
                ids = [rid for rid in o["risk_ids"] if rid in self.risk_losses]
                losses = sum((self.risk_losses[rid] for rid in ids), np.zeros(self.n_trials))
                report["objectives"].append(evaluate_objective(
                    o, loss_statistics(losses, percentiles), self.prob_exceed(losses),
                    loss_exceedance_curve(losses), len(ids)))
        return report


def cap_excess(terms: Dict[str, np.ndarray], info: Dict[str, Dict[str, Any]]) -> Dict[str, np.ndarray]:
    """
    Per customer with an annual penalty cap: what its penalties are above the cap in each simulated year
    (0 in most years). Taking this off the years' losses makes the totals respect the caps.
    """
    out = {}
    for key, v in terms.items():
        cap = info.get(key, {}).get("annual_cap")
        if cap is not None and isinstance(v, np.ndarray):
            excess = np.maximum(v - float(cap), 0.0)
            if excess.any():
                out[key] = excess
    return out


def take_off_caps(losses: Dict[str, np.ndarray], parts: Dict[str, Dict[str, np.ndarray]],
                  terms: Dict[str, np.ndarray], info: Dict[str, Dict[str, Any]],
                  recovered: Optional[Dict[str, np.ndarray]] = None) -> None:
    """
    Takes the penalties above each customer's annual cap off the risks' annual losses, in place: in a year
    the excess is shared among the risks in proportion to their penalties to that customer that year. It comes
    off what a policy's per-event terms recover of the risk too (`recovered`), at most all of it: the insurer
    pays no penalty that was never owed. That is the least the insurer pays, so the net loss is not understated.
    """
    for key, excess in cap_excess(terms, info).items():
        total = terms[key]
        safe = np.where(total > 0, total, 1.0)
        for rid, p in parts.items():
            if key in p:
                share = excess * p[key] / safe
                losses[rid] = losses[rid] - share
                if recovered and rid in recovered:
                    recovered[rid] = np.maximum(recovered[rid] - share, 0.0)


def consequence_report(stats_by_key: Dict[str, Dict[str, float]],
                       info: Dict[str, Dict[str, Any]], totals_capped: bool = False) -> Dict[str, Any]:
    """Annual consequence losses per customer and per service, largest expected loss first."""
    out: Dict[str, Any] = {"customers": [], "services": []}
    for key, s in stats_by_key.items():
        i = info[key]
        out["customers" if i["kind"] == "customer" else "services"].append(
            {"id": i["id"], "name": i["name"], "risk_count": i["risk_count"],
             **({"annual_cap": i["annual_cap"]} if "annual_cap" in i else {}), **s})
    capped = [r for r in out["customers"] if "capped" in r]
    if capped:
        # each customer's penalties are capped exactly
        out["annual_caps"] = {
            "expected_reduction": sum(r["mean"] - r["capped"]["mean"] for r in capped),
            "totals_capped": totals_capped,
            "note": ("Penalties to a customer with an annual cap are shown before and after the cap. The totals "
                     "of the organisation and its units take the caps off (each year's excess is shared among the "
                     "risks by their penalties to that customer); expected_reduction is how much on average."
                     if totals_capped else
                     "Penalties to a customer with an annual cap are shown before and after the cap. This exact "
                     "calculation does not take the caps off the totals of the risks and the organisation: they "
                     "are an upper bound, by expected_reduction on average. The simulation (reports, closing) "
                     "takes them off.")}
    for side in ("customers", "services"):
        out[side].sort(key=lambda r: r["mean"], reverse=True)
    return out


def term_index(risks: Dict[str, Dict[str, Any]], residual: bool):
    """The consequence terms of all risks, grouped by key (customer:<id> / service:<id>)."""
    from .consequences import Severity
    severities = {rid: Severity.from_risk(r, residual) for rid, r in risks.items()}
    info: Dict[str, Dict[str, Any]] = {}
    for sev in severities.values():
        seen = set()
        for t in sev.terms:
            entry = info.setdefault(t["key"], {"kind": t["kind"], "id": t["id"], "name": t["name"], "risk_count": 0})
            entry["risk_count"] += t["key"] not in seen   # a key can have a term per outcome of a failover
            seen.add(t["key"])
            if t.get("annual_cap") is not None:
                entry["annual_cap"] = float(t["annual_cap"])
    return severities, info


def _stable_key(text: str) -> int:
    """Deterministic 32-bit integer from a string (unlike hash())."""
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "little")


MAX_RISK_EVENTS = 20_000_000    # simulated events of one risk (they are in memory at the same time)
MAX_EVENTS = 300_000_000        # simulated events of all risks
MAX_CELLS = 100_000_000         # simulated years times risks


def expected_count(freq: Dict[str, Any], n_trials: int) -> float:
    """The expected number of events in this many years."""
    return n_trials * float(freq["p"] if freq["type"] == "bernoulli" else freq["rate"])


def check_simulation_size(risks: Dict[str, Dict[str, Any]], n_trials: int, residual: bool) -> None:
    """
    Refuses a simulation that would take too much memory or time, before anything is simulated.
    (Closing a period has its own limits and simulates in another way, see closing.py.)
    """
    total = 0.0
    for risk in risks.values():
        freq = (residual and risk.get("residual_frequency")) or risk["frequency"]
        validate_frequency(freq)
        events = expected_count(freq, n_trials)
        if events > MAX_RISK_EVENTS:
            raise ValidationError(f"The risk '{risk.get('name')}' has too many events for {n_trials:,} trials. "
                                  "Use fewer trials.")
        total += events
    if total > MAX_EVENTS or n_trials * len(risks) > MAX_CELLS:
        raise ValidationError(f"This simulation is too large ({len(risks)} risks, {n_trials:,} trials). "
                              "Use fewer trials.")


def _simulate_years(frequency: Dict[str, Any], impact: Dict[str, Any], severity, n: int, rng: np.random.Generator,
                    multipliers: Optional[Tuple[np.ndarray, np.ndarray]], stratify: bool = False,
                    cover: Optional[Dict[str, Any]] = None):
    """One risk: (annual losses, {term key: annual losses}); with a cover also {RECOVERED: per year}."""
    if multipliers is not None:
        return simulate_driven(frequency, severity if severity.has_consequences else impact, n, rng, *multipliers,
                               stratify=stratify, cover=cover)
    if severity.has_consequences:
        return simulate_with_consequences(frequency, severity, n, rng, stratify, cover)
    # unchanged path, so risks without consequences keep exactly the same random numbers
    return _annual(frequency, impact, n, rng, stratify, cover)


PIECE_EVENTS = 5_000_000   # events simulated at a time when the years are split


def _pieces(events: float, n: int, frequency_multiplier: Optional[np.ndarray]) -> np.ndarray:
    """
    Limits of the pieces of the years, each with about PIECE_EVENTS expected events. The
    drivers' bad years have more events, so pieces with such years have fewer years.
    """
    pieces = math.ceil(events / PIECE_EVENTS)
    if frequency_multiplier is None:
        return np.unique(np.linspace(0, n, min(pieces, n) + 1).astype(int))
    expected = np.cumsum(frequency_multiplier) * (events / n)
    limits = np.arange(1, math.ceil(float(expected[-1]) / PIECE_EVENTS)) * PIECE_EVENTS
    return np.unique(np.concatenate([[0], np.searchsorted(expected, limits), [n]]))


def simulate_each(risks: Dict[str, Dict[str, Any]], n_trials: int, seed: Optional[int], residual: bool,
                  correlations: Optional[Sequence[Tuple[str, str, float]]],
                  use: Callable[[str, np.ndarray, Dict[str, np.ndarray]], None],
                  split: bool = False, tick: Optional[Callable[[], None]] = None,
                  stratify: bool = False, covers: Optional[Dict[str, Dict[str, Any]]] = None,
                  copula: Any = None) -> Optional[Dict[str, Any]]:
    """
    Simulates one risk at a time and gives its annual losses to `use` (risk id, losses, {term key:
    losses}), which need not keep them. Risks with correlations come last, because their years are
    reordered together, among years with (almost) the same driver shocks (see dependence.py).
    Returns what was done about the correlations (None without any).

    With `split`, risks with more than PIECE_EVENTS events are simulated some years at a time, so
    the events take no more memory. The others get the same losses either way. `tick` is called
    after each piece and each risk, and can raise an exception to stop. With `stratify`, the
    draws are stratified (see stratified()); a closing does not, so its figures stay as they were.
    `covers` (risk id -> a policy's terms) adds what the per-event terms recover of each year's events
    to its parts, under RECOVERED; the losses themselves are the same with or without it.
    """
    covers = covers or {}
    shared_rng = np.random.default_rng(seed)
    severities, _ = term_index(risks, residual)
    pairs = [(a, b, float(r)) for a, b, r in correlations or [] if a in risks and b in risks and a != b]
    correlated = {rid for a, b, _ in pairs for rid in (a, b)}
    waiting: Dict[str, np.ndarray] = {}
    waiting_parts: Dict[str, Dict[str, np.ndarray]] = {}
    shocks: Dict[str, np.ndarray] = {}   # one standard normal per driver and simulated year
    moved_by = {rid: [x for x in r.get("drivers") or [] if float(x.get("sigma") or 0) > 0] + common_failure.links(r, residual)
                for rid, r in risks.items()}
    for mine in moved_by.values():
        for link in mine:
            if link["id"] not in shocks:
                d_rng = (np.random.default_rng([seed, _stable_key("driver:" + link["id"])])
                         if seed is not None else shared_rng)
                shocks[link["id"]] = (stats.norm.ppf(stratified(batch_edges(n_trials), d_rng)) if stratify
                                      else d_rng.standard_normal(n_trials))
    for risk_id, risk in risks.items():
        freq = (residual and risk.get("residual_frequency")) or risk["frequency"]
        imp = (residual and risk.get("residual_impact")) or risk["impact"]
        # With a seed, each risk gets its own stream derived from its ID, so
        # adding/changing one risk (or switching inherent/residual) does not
        # change the random numbers drawn for the others.
        rng = (np.random.default_rng([seed, _stable_key(risk_id)])
               if seed is not None else shared_rng)
        links = moved_by[risk_id]
        multipliers = driver_multipliers(links, shocks, n_trials) if links else None
        events = expected_count(freq, n_trials)
        if split and events > PIECE_EVENTS:
            losses = np.zeros(n_trials)
            parts: Dict[str, np.ndarray] = {}
            edges = _pieces(events, n_trials, multipliers[0] if multipliers else None)
            for a, b in zip(edges[:-1], edges[1:]):
                here = (multipliers[0][a:b], multipliers[1][a:b]) if multipliers is not None else None
                losses[a:b], some = _simulate_years(freq, imp, severities[risk_id], int(b - a), rng, here, stratify,
                                                    covers.get(risk_id))
                for key, values in some.items():  # a piece without events has none
                    parts.setdefault(key, np.zeros(n_trials))[a:b] = values
                if tick:
                    tick()
        else:
            losses, parts = _simulate_years(freq, imp, severities[risk_id], n_trials, rng, multipliers, stratify,
                                            covers.get(risk_id))
        if risk_id in correlated:
            waiting[risk_id], waiting_parts[risk_id] = losses, parts
        else:
            use(risk_id, losses, parts)
        if tick:
            tick()
    if not pairs:
        return None
    from . import dependence
    rng = np.random.default_rng([seed, _stable_key("correlation")]) if seed is not None else shared_rng
    def key_of(risk_id: str) -> Optional[np.ndarray]:
        """The risk's yearly multiplier of its expected loss, from its varying drivers."""
        links = moved_by[risk_id]
        if not links:
            return None
        log_f, log_i = (np.log(m) for m in driver_multipliers(links, shocks, n_trials))
        key = log_f + log_i
        # a driver that only changes how the loss is split: frequency up and loss per event down
        return key if np.ptp(key) > dependence.FLAT else log_f

    copula = copula or dependence.GAUSSIAN
    perms, adjusted = dependence.reorder(waiting, pairs, rng, key_of, copula)
    for rid, perm in perms.items():
        waiting[rid] = waiting[rid][perm]
        waiting_parts[rid] = {k: v[perm] for k, v in waiting_parts[rid].items()}
    done = {"applied": True, "adjusted": adjusted, "pairs": dependence.achieved(waiting, pairs)}
    if not copula.is_default:   # only then, so reports of the Gaussian copula are as they were
        done["copula"] = {**copula.as_dict(), "name": copula.name()}
    for rid in list(waiting):
        use(rid, waiting.pop(rid), waiting_parts.pop(rid))
        if tick:
            tick()
    return done


def run_simulation(risks: Dict[str, Dict[str, Any]],
                   business_units: Dict[str, Dict[str, Any]],
                   n_trials: int = 10_000, seed: Optional[int] = None,
                   residual: bool = True,
                   correlations: Optional[List[Tuple[str, str, float]]] = None,
                   stratify: bool = True, policies: Optional[List[Dict[str, Any]]] = None,
                   copula: Any = None) -> SimulationResult:
    """
    Simulates every risk on its own; with `correlations` (risk a, risk b,
    coefficient) the annual losses are then reordered across trials so that
    bad years coincide as given, on top of the drivers (see dependence.py). Pairs naming a risk that
    is not in `risks` are ignored.

    With residual=True a risk's `residual_frequency` / `residual_impact`
    (after controls) is used when present, otherwise the inherent
    `frequency` / `impact`. The draws are stratified (see stratified()) unless stratify=False.
    `policies` (insurance in force, see domain/insurance.py) add the net figures to the report.
    `copula` (dependence.Copula, default Gaussian) joins the correlated risks' bad years.
    """
    if n_trials <= 0:
        raise ValueError("n_trials must be positive")
    check_simulation_size(risks, n_trials, residual)
    _, info = term_index(risks, residual)
    found: Dict[str, Tuple[np.ndarray, Dict[str, np.ndarray]]] = {}

    def keep(risk_id: str, losses: np.ndarray, parts: Dict[str, np.ndarray]) -> None:
        found[risk_id] = losses, parts

    from .insurance import per_event
    policies = [p for p in policies or [] if any(rid in risks for rid in p["risk_ids"])]
    covers = {rid: p for p in policies if per_event(p) for rid in p["risk_ids"] if rid in risks}
    correlation = simulate_each(risks, n_trials, seed, residual, correlations, keep, stratify=stratify, covers=covers,
                                copula=copula)
    losses = {risk_id: found[risk_id][0] for risk_id in risks}  # in the order of the risks, so sums are always the same
    terms: Dict[str, Any] = {}
    recovered: Dict[str, np.ndarray] = {}
    for risk_id in risks:
        for key, v in found[risk_id][1].items():
            if key == RECOVERED:
                recovered[risk_id] = v
            else:
                terms[key] = terms.get(key, 0) + v
    # the customers' annual penalty caps: what is paid above them is taken off the risks' years
    take_off_caps(losses, {rid: found[rid][1] for rid in risks}, terms, info, recovered)
    result = SimulationResult(n_trials, seed, losses, risks, business_units, terms, info, correlation, stratify)
    result.policies, result.recovered = policies, recovered
    return result
