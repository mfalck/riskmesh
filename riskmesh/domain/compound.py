"""
The numerical core of the analytic engine: compound losses and sums of independent losses.

A loss can be anything from a few kroner to billions, within one risk and even more within
a portfolio, and no single evenly spaced grid is fine enough for the small amounts and wide
enough for the large ones. So:

1. Points. The loss of one event becomes points with a probability (`discretise`), spaced by
   less than 0.1% of the amount and reaching out to 1 in 10^15. The mass is exact, and so is
   the mean: the last point is the average of everything beyond it.
2. Grids. The annual loss is computed on a series of grids, each ten times finer than the one
   before, until what is left below the next one has no probability worth mentioning. An
   annual loss of at most L cannot contain an event above L, so a fine grid simply leaves the
   larger events out. What would wrap around from above is damped by exponential tilting
   (Grübel & Hermesmeier 1999). Where the year cannot be good (many events), the grids start
   at a loss the year exceeds with probability 1 - 10^-18 instead of at zero, so that a
   million events a year need no larger grid than ten.
3. Onto a grid. A point between two grid points is shared between them so that its mean is
   kept. Rounding to the nearest instead loses (or adds) up to half a step *per event*, always
   in the same direction when the losses are small.
4. Moments. Mean and standard deviation are exact formulas. The tail beyond what the grids
   hold (about once in 10^9 years) enters TVaR through its exact mean.
5. Check. Everything is computed twice, with different steps. If the percentiles differ by
   more than half of TOLERANCE, the step there is too large, or the mean or variance of the
   grids is not the exact one, finer grids are tried; if that is not enough, AccuracyError is
   raised. This is an error estimate, not a proof: tests/test_compound.py compares the
   results with exact solutions.

Fixed losses, and risks with at most one event a year, need no grid: they are exact.
"""

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from .errors import ValidationError
from .risk_model import (
    DEFAULT_PERCENTILES,
    Mixture,
    PrimarySecondary,
    Sum,
    build_impact_distribution,
    validate_frequency,
)

TOLERANCE = 0.005          # a percentile is at most this far off (as a share of the amount; with
                           # gains as well as losses, of the amount plus the standard deviation)...
PROBABILITY_TOLERANCE = 0.01   # ...or its exceedance probability is, as a share of that (where the curve is flat)
MEAN_TOLERANCE = 0.001     # the mean of the grids must be the exact mean, within this
VARIANCE_TOLERANCE = 0.01  # and their variance the exact variance (of the losses that are on them)
NEGLIGIBLE = 1e-5          # a spread this small, as a share of the mean, does not have to be right
POINTS = 2 ** 14           # grid points per level
MAX_POINTS = 2 ** 20       # the finest that is tried before giving up
MAX_EVENTS = 1e9           # expected events a year; above this the rounding error of the FFT counts

TAIL_EPS = 1e-15           # probability (per event) of the last point
YEAR_EPS = 1e-9            # probability (per year) of a loss beyond the grids
FLOOR_EPS = 1e-18          # probability that the year is better than where the grids start
BODY_EPS = 1e-6            # positive losses less likely than this get no finer grid
STEP = 1 / 1000            # largest distance between points, as a share of the amount
CELLS = 2048               # also at least this many points where the probability is
SCALE = 10                 # each grid is this much finer than the one before
ROUNDING = 1e-16           # rounding error of the FFT, before the tilt is taken out again
MAX_LEVELS = 60
CHECK_AT = (0.5, 0.8, 0.9, 0.95, 0.99, 0.995, 0.999)


class AccuracyError(ValidationError):
    """The analytic engine cannot calculate this accurately enough (HTTP 422)."""


# =========================================================================
# Points
# =========================================================================

@dataclass(frozen=True, eq=False)
class Part:
    """One of the independent amounts that make up the loss of an event: points, and the exact moments."""
    x: np.ndarray
    p: np.ndarray
    mean: float
    var: float  # infinity if there is none

    def thinned(self, probability: float) -> "Part":
        """This amount with the given probability, otherwise 0."""
        x = np.concatenate([[0.0], self.x])
        p = np.concatenate([[1.0 - probability], probability * self.p])
        order = np.argsort(x, kind="stable")
        order = order[p[order] > 0]
        mean = probability * self.mean
        var = probability * (self.var + self.mean ** 2) - mean ** 2 if probability > 0 else 0.0
        return Part(x[order], p[order], mean, var)


def fixed_part(value: float) -> Part:
    return Part(np.array([value]), np.array([1.0]), value, 0.0)


def _edges(dist) -> np.ndarray:
    """Cell edges: closely spaced as a share of the amount, and where the probability is."""
    lo, hi = (float(v) for v in dist.support())
    for eps in (TAIL_EPS, 1e-13, 1e-11, 1e-9):
        # scipy cannot do the extreme ones for every distribution, and can be far off without saying so
        bottom = lo if np.isfinite(lo) else float(dist.ppf(eps))
        top = hi if np.isfinite(hi) else float(dist.isf(eps))
        if (np.isfinite(bottom) and np.isfinite(top) and bottom < top
                and (bottom == lo or eps / 100 < dist.cdf(bottom) < eps * 100)
                and (top == hi or eps / 100 < dist.sf(top) < eps * 100)):
            break
    else:
        raise AccuracyError("the distribution has no finite extreme percentiles")
    a, b = float(dist.ppf(1e-4)), float(dist.isf(1e-4))
    if not (np.isfinite(a) and np.isfinite(b)):
        raise AccuracyError("the distribution has no finite percentiles")
    edges = [np.linspace(a, b, CELLS + 1), np.array([bottom, top])]
    largest = max(abs(bottom), abs(top))
    if bottom > 0:
        smallest = bottom
    elif bottom == 0:
        smallest = float(dist.ppf(1e-9))
    else:
        smallest = (b - a) / CELLS
    smallest = max(smallest, largest * 1e-30)
    n = int(np.ceil(np.log(largest / smallest) / STEP)) + 1 if largest > smallest else 1
    magnitude = np.geomspace(smallest, largest, max(n, 2))
    edges += [magnitude] + ([-magnitude, np.zeros(1)] if bottom < 0 else [])
    out = np.unique(np.concatenate(edges))
    return out[(out >= bottom) & (out <= top)]


def _discretise(dist) -> Part:
    mean = float(dist.mean())
    if not np.isfinite(mean):
        raise AccuracyError("the distribution has no finite average")
    edges = _edges(dist)
    cdf, sf = np.asarray(dist.cdf(edges), dtype=float), np.asarray(dist.sf(edges), dtype=float)
    if not (np.all(np.isfinite(cdf)) and np.all(np.isfinite(sf))):
        raise AccuracyError("the distribution cannot be calculated")
    # differences of whichever is the smaller, so a small probability in the tail keeps its digits
    p = np.where(cdf[1:] < 0.5, np.diff(cdf), -np.diff(sf))
    p = np.clip(p, 0.0, None)
    x = (edges[1:] + edges[:-1]) / 2
    low, high = max(float(cdf[0]), 0.0), max(float(sf[-1]), 0.0)
    bottom, top = float(edges[0]), float(edges[-1])
    total = p.sum() + low + high
    if abs(total - 1) > 1e-6:
        raise AccuracyError("the probabilities of the distribution do not add up to 1")
    size = float(np.dot(np.abs(x), p)) + abs(top) * high + abs(bottom) * low
    gap = mean - float(np.dot(x, p) + top * high + bottom * low)
    # what is beyond the last point, put on its average. A plausible one is not far beyond the
    # point itself; if it has to be, the distribution's mean or probabilities are wrong.
    if gap > 1e-6 * size and high > 0 and gap / high <= 1e3 * max(abs(top), top - bottom):
        top, gap = top + gap / high, 0.0
    elif gap < -1e-6 * size and low > 0 and -gap / low <= 1e3 * max(abs(bottom), top - bottom):
        bottom, gap = bottom + gap / low, 0.0
    if abs(gap) > 1e-4 * size:
        raise AccuracyError("the average of the distribution does not fit its probabilities")
    x, p = np.concatenate([[bottom], x, [top]]), np.concatenate([[low], p, [high]]) / total
    keep = p > 0
    x, p = x[keep], p[keep]
    with np.errstate(over="ignore", invalid="ignore"):
        var = float(np.dot((x - mean) ** 2, p))
        beyond = 10 * ((top - mean) ** 2 * high + (bottom - mean) ** 2 * low)
        if not beyond <= 1e-4 * var:  # the variance depends on what is beyond the points
            exact = float(dist.var())
            var = exact if exact >= var or np.isinf(exact) else var
    return Part(x, p, mean, var)


@lru_cache(maxsize=128)
def _discretise_json(key: str) -> Tuple[Part, ...]:
    spec = json.loads(key)
    dist = build_impact_distribution(spec)
    if dist is None:
        return (fixed_part(float(spec["value"])),)
    if isinstance(dist, PrimarySecondary):
        (primary,), (secondary,) = discretise(dist.primary_spec), discretise(dist.secondary_spec)
        return (primary,) if dist.probability == 0 else (primary, secondary.thinned(dist.probability))
    if isinstance(dist, Mixture):
        return (_mixture(dist),)
    if isinstance(dist, Sum):  # independent amounts that are added: exactly what the parts are (each as likely)
        from .risk_model import sum_parts
        return tuple(sum_parts(dist))
    return (_discretise(dist),)


def one_event(parts: Sequence[Part]) -> "LossDistribution":
    """The sum of independent amounts (the loss of exactly one event) as a distribution."""
    return compound({"type": "bernoulli", "p": 1.0}, parts)


def _mixture(dist: Mixture) -> Part:
    """One kind of event or another: the points of each kind, weighted by its share."""
    xs, ps, means, squares = [], [], [], []
    for w, spec in zip(dist.weights, dist.specs):
        parts = discretise(spec)
        if len(parts) == 1:
            part = parts[0]
        else:  # several amounts added per event (a primary and secondary loss, consequences): added up first
            loss = one_event(parts)
            part = Part(loss.x, loss.pmf, loss.mean, loss.var)
        xs.append(part.x)
        ps.append(w * part.p)
        means.append(w * part.mean)
        squares.append(w * (part.var + part.mean ** 2))
    x, p = np.concatenate(xs), np.concatenate(ps)
    order = np.argsort(x, kind="stable")
    order = order[p[order] > 0]
    mean = float(sum(means))
    return Part(x[order], p[order], mean, max(float(sum(squares)) - mean ** 2, 0.0))


def discretise(spec: Dict[str, Any]) -> Tuple[Part, ...]:
    """An impact (or duration) spec as points: the independent amounts that are added up."""
    return _discretise_json(json.dumps(spec, sort_keys=True))


def _merge(x: np.ndarray, p: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    Fewer points: neighbours closer than STEP, with little probability, become their average
    (so the mean is kept). A point with much probability of its own stays exactly where it is.
    """
    keep = p > 0
    x, p = x[keep], p[keep]
    if len(x) <= CELLS:
        return x, p
    size = np.floor(np.log(np.abs(np.where(x == 0, 1.0, x))) / STEP)
    level = np.floor(np.cumsum(p) * 2 * CELLS)
    start = np.ones(len(x), dtype=bool)
    start[1:] = ((size[1:] != size[:-1]) | (np.sign(x[1:]) != np.sign(x[:-1])) | (level[1:] != level[:-1])
                 | (p[:-1] * 2 * CELLS > 1))
    first = np.flatnonzero(start)
    mass = np.add.reduceat(p, first)
    # averaged as distances from the first point, so that a single point keeps its exact value
    count = np.diff(np.append(first, len(x)))
    origin = x[first]
    return origin + np.add.reduceat((x - np.repeat(origin, count)) * p, first) / mass, mass


# =========================================================================
# The annual loss
# =========================================================================

class LossDistribution:
    """
    An annual-loss distribution as points with a probability. `mean` and `var` are exact;
    `tail_mean` is the part of the mean from losses so rare that the points leave them out.
    """

    def __init__(self, x: np.ndarray, pmf: np.ndarray, mean: float, var: float,
                 prob_no_event: float, tail_mean: float = 0.0):
        self.x = x
        self.pmf = pmf
        self.mean = float(mean)
        self.var = max(float(var), 0.0)
        self.prob_no_event = prob_no_event  # exact P(no event at all), also if an event can cost 0
        self.tail_mean = float(tail_mean)
        self.cdf = np.minimum(np.cumsum(pmf), 1.0)

    def _index(self, q: float) -> int:
        return min(int(np.searchsorted(self.cdf, q - 1e-12)), len(self.x) - 1)

    def step_at(self, x: float) -> float:
        """The distance between the points around a loss (0 for a single point)."""
        if len(self.x) < 2:
            return 0.0
        k = min(max(int(np.searchsorted(self.x, x)), 1), len(self.x) - 1)
        return float(self.x[k] - self.x[k - 1])

    def quantile(self, q: float) -> float:
        return float(self.x[self._index(q)])

    def tvar(self, q: float) -> float:
        """Expected shortfall: mean of the worst (1-q) of outcomes (atom at VaR split exactly)."""
        k = self._index(q)
        tail = float(np.dot(self.x[k + 1:], self.pmf[k + 1:])) + self.tail_mean
        tail += float(self.x[k]) * max(1.0 - q - float(self.pmf[k + 1:].sum()), 0.0)
        return tail / (1.0 - q)

    def prob_exceed(self, x: float) -> float:
        """P(annual loss > x)."""
        k = int(np.searchsorted(self.x, x + 1e-9 * max(abs(x), 1e-9), side="right"))
        return float(max(1.0 - self.cdf[k - 1], 0.0)) if k else 1.0

    def prob_at_most(self, x: float) -> float:
        k = int(np.searchsorted(self.x, x, side="right"))
        return float(self.cdf[k - 1]) if k else 0.0

    def statistics(self, percentiles: Iterable[float] = DEFAULT_PERCENTILES,
                   tail_level: float = 99) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "mean": self.mean,
            "std": self.var ** 0.5 if np.isfinite(self.var) else None,  # None: it is infinite
            "max": self.quantile(1 - BODY_EPS),  # exceeded once in a million years
            "prob_any_loss": 1.0 - self.prob_no_event,
        }
        for p in percentiles:
            out[f"p{p:g}"] = self.quantile(p / 100)
        out[f"tvar{tail_level:g}"] = self.tvar(tail_level / 100)
        out["grid_step"] = self.step_at(self.quantile(0.99))
        return out

    def exceedance_curve(self, n_points: int = 20) -> List[Dict[str, float]]:
        """Like the Monte Carlo curve: thresholds at quantiles of the positive losses."""
        zero = int(np.searchsorted(self.x, 0.0, side="right"))  # the first positive loss
        p0 = float(self.cdf[zero - 1]) if zero else 0.0
        if p0 >= 1.0 - 1e-12 or zero >= len(self.x):
            return []
        out, seen = [], set()
        for q in np.linspace(0, 0.999, n_points):
            k = max(zero, self._index(p0 + q * (1.0 - p0)))
            if k not in seen:
                seen.add(k)
                out.append({"loss": float(self.x[k]), "prob_exceed": float(max(1.0 - self.cdf[k], 0.0))})
        return out


def nothing() -> LossDistribution:
    """No loss at all."""
    return LossDistribution(np.zeros(1), np.ones(1), 0.0, 0.0, 1.0)


# =========================================================================
# Grids
# =========================================================================

class _Step:
    """A grid step of 1, 2 or 5 times a power of ten, so that round amounts are on the grid."""

    def __init__(self, at_least: float):
        if not (np.isfinite(at_least) and 1e-200 < at_least < 1e200):
            raise AccuracyError("the losses are too large or too small to calculate")
        exponent = int(np.floor(np.log10(at_least))) - 1
        self.factor, self.exponent = next(
            (f, e) for e in (exponent, exponent + 1, exponent + 2) for f in (1, 2, 5)
            if self.size(f, e) >= at_least)
        self.h = self.size(self.factor, self.exponent)

    @staticmethod
    def size(factor: Any, exponent: int) -> Any:
        return factor * 10.0 ** exponent if exponent >= 0 else factor / 10.0 ** -exponent

    def finer(self) -> "_Step":
        out = object.__new__(_Step)
        out.factor, out.exponent = self.factor, self.exponent - 1
        out.h = self.size(out.factor, out.exponent)
        return out

    def values(self, index: np.ndarray) -> np.ndarray:
        return self.size(index.astype(float) * self.factor, self.exponent)


class _Placed:
    """Points that are put on one grid after another."""

    def __init__(self, x: np.ndarray, p: np.ndarray):
        self.x, self.p = x, p
        self.mass = np.concatenate([[0.0], np.cumsum(p)])
        self.beyond_first = np.concatenate([[0.0], np.cumsum(p * (x - x[0]))])

    def transform(self, h: float, n: int, tilt: float, base: int = 0) -> np.ndarray:
        """
        Transform of the points on a grid (tilted, as steps from `base`). Each point is shared
        between its two neighbours so that the mean is kept; those beyond the grid are left out.
        """
        # on a coarse grid most points are in the first cell, so these are taken together
        near = int(np.searchsorted(self.x, h * (base + 1))) if self.x[0] >= h * base else 0
        far = max(near, int(np.searchsorted(self.x, h * (base + n - 2), side="right")))
        u = self.x[near:far] / h - base
        nearest = np.rint(u)
        u = np.where(np.abs(u - nearest) < 1e-7, nearest, u)
        k = np.floor(u)
        share = u - k
        k = k.astype(np.int64)
        w = self.p[near:far] * np.exp(-tilt * k)
        out = np.zeros(n)  # bincount gives integers when there is nothing to count
        out += np.bincount(k % n, weights=w * (1 - share), minlength=n)
        out += np.bincount((k + 1) % n, weights=w * share * np.exp(-tilt), minlength=n)
        if near:
            mass = self.mass[near]
            moved = self.beyond_first[near] / h + (self.x[0] / h - base) * mass
            out[0] += mass - moved
            out[1] += moved * np.exp(-tilt)
        return np.fft.rfft(out)


# (step, points, tilt per step) -> (transform of the tilted annual loss, index of the first grid point)
_Spectrum = Callable[[float, int, float], Tuple[np.ndarray, int]]


def _solve(spectrum: _Spectrum, width: float, at_start: float, n: int) -> Tuple[np.ndarray, np.ndarray]:
    """
    Points and cumulative probabilities from grids that are each SCALE times finer than the one
    before. The first is `width` wide. `at_start` is the probability of exactly where they start.
    """
    step = _Step(width * 1.01 / (n - 4))
    k = np.arange(n)
    levels = []
    tilt = 0.0  # nothing can wrap around on the first one
    for _ in range(MAX_LEVELS):
        with np.errstate(over="ignore", invalid="ignore"):
            transform, first = spectrum(step.h, n, tilt)
            pmf = np.roll(np.fft.irfft(transform, n=n), -(first % n))
            cdf = np.cumsum(pmf * np.exp(tilt * k))[:n - 1]
        if not np.all(np.isfinite(cdf)):
            raise AccuracyError("the grid is too coarse")
        levels.append((step.values(first + k[:n - 1]), cdf))
        below = float(cdf[n // SCALE])
        if below - at_start < BODY_EPS:
            break
        step = step.finer()
        # A tilt of T over the grid damps what wraps around (what is above the grid) by e^-T, and
        # multiplies the rounding error by e^T: this one makes the two equal
        above = min(max(1.0 - below, 1e-12), 1.0)
        tilt = 0.5 * float(np.log(above / ROUNDING)) / n
    xs, cs = levels[-1]
    parts_x, parts_c, end = [xs], [cs], xs[-1]
    for xs, cs in reversed(levels[:-1]):
        above = xs > end
        parts_x.append(xs[above])
        parts_c.append(cs[above])
        end = xs[-1]
    return np.concatenate(parts_x), np.clip(np.maximum.accumulate(np.concatenate(parts_c)), 0.0, 1.0)


def _checked(spectrum: _Spectrum, start: float, width: float, zero: float, mean: float, var: float,
             prob_no_event: float, tail_mean: float, size: float, spread: float,
             at_start: float = 0.0) -> LossDistribution:
    """
    Solves with finer and finer grids until two in a row agree, and the mean and the variance are
    right. The grids start at `start` and the first is `width` wide. `zero` is P(loss = 0), `at_start` that
    of exactly `start` when that is not 0 (a loss that is certain to come), `size`
    the mean of the absolute losses, and `spread` the variance without the losses in `tail_mean`.
    """
    def solve(n: int) -> Optional[LossDistribution]:
        try:
            x, cdf = _solve(spectrum, width, zero if start == 0 else at_start, n)
        except AccuracyError:  # too coarse
            return None
        # what the grids leave out (about YEAR_EPS) has no point of its own: it is in tail_mean
        return LossDistribution(x, np.diff(cdf, prepend=0.0), mean, var, prob_no_event, tail_mean)

    coarse, n, problem = solve(POINTS // 2), POINTS, "the grids are too coarse"
    while n <= MAX_POINTS:
        fine = solve(n)
        if fine is None or coarse is None:
            coarse, n = fine, 4 * n
            continue
        on_grids = float(np.dot(fine.x, fine.pmf))
        error = abs(on_grids + tail_mean - mean)
        extra = abs(float(np.dot((fine.x - on_grids) ** 2, fine.pmf)) - spread)
        if not error <= MEAN_TOLERANCE * size:
            problem = f"the average is off by {error / size:.2%}"
        elif not extra <= VARIANCE_TOLERANCE * spread + (NEGLIGIBLE * size) ** 2:
            problem = f"the standard deviation is off by {extra ** 0.5 / size:.1e} of the average"
        else:
            wrong = [q for q in CHECK_AT if not _agrees(fine, coarse, q, zero, spread ** 0.5)]
            if not wrong:
                x, p = _merge(fine.x, fine.pmf)
                return LossDistribution(x, p, mean, var, prob_no_event, tail_mean)
            problem = f"P{100 * wrong[0]:g} cannot be determined within {TOLERANCE:.1%}"
        coarse, n = fine, 4 * n
    raise AccuracyError(f"not accurate enough: {problem}")


def _agrees(fine: LossDistribution, coarse: LossDistribution, q: float, zero: float, std: float) -> bool:
    """Whether two grids give the same percentile, within half of what is promised."""
    value = coarse.quantile(q)
    at_most = fine.prob_at_most(0.0)
    below = fine.prob_at_most(-fine.step_at(0.0) / 2)
    if value == 0 and at_most - zero <= q <= below + zero:
        return True  # exactly 0, however coarse the grid: P(loss < 0) is between at_most - zero and below
    slack = TOLERANCE / 2 * abs(value)
    if fine.x[0] < 0:  # with gains as well as losses, a percentile can be near 0
        slack += TOLERANCE / 2 * std
    if slack > 0 and fine.step_at(value) > slack:
        return False  # both can be at the same round amount and still be too coarse
    slack += 1e-6 * abs(fine.mean)
    margin = PROBABILITY_TOLERANCE / 2 * (1 - q)
    return fine.prob_at_most(value - slack) <= q + margin and fine.prob_at_most(value + slack) >= q - margin


# =========================================================================
# Compound losses: a random number of events
# =========================================================================

def _expected_events(freq: Dict[str, Any]) -> float:
    return float(freq["p"] if freq["type"] == "bernoulli" else freq["rate"])


def _log_pgf(freq: Dict[str, Any], minus: Any) -> Any:
    """log E[z^N] as a function of 1 - z, a number or an array (Poisson and negbin)."""
    if freq["type"] == "poisson":
        return -float(freq["rate"]) * minus
    k = float(freq["shape"])
    return -k * np.log1p(float(freq["rate"]) / k * minus)


def _count_points(freq: Dict[str, Any]) -> Tuple[np.ndarray, np.ndarray]:
    """The number of events as points: every count, or narrow ranges of them if there are very many."""
    if freq["type"] == "poisson":
        dist = stats.poisson(float(freq["rate"]))
    else:
        k = float(freq["shape"])
        dist = stats.nbinom(k, k / (k + float(freq["rate"])))
    lo, hi = float(dist.ppf(TAIL_EPS)), float(dist.isf(TAIL_EPS))
    if not (np.isfinite(lo) and np.isfinite(hi)):
        raise AccuracyError("the number of events is too large to calculate")
    lo = max(lo - 1, -1.0)  # each point is the counts above one edge, up to and including the next
    if hi - lo <= POINTS:
        edges = np.arange(lo, hi + 1)
    else:
        a, b = float(dist.ppf(1e-4)), float(dist.isf(1e-4))
        edges = np.unique(np.floor(np.concatenate(
            [[lo, hi], np.arange(max(lo, -1.0), max(lo, -1.0) + CELLS), np.linspace(a, b, 8 * CELLS),
             np.geomspace(max(lo, 1.0), hi, int(np.log(hi / max(lo, 1.0)) / STEP) + 2)])))
        edges = edges[(edges >= lo) & (edges <= hi)]
    cdf, sf = dist.cdf(edges), dist.sf(edges)
    p = np.clip(np.where(cdf[1:] < 0.5, np.diff(cdf), -np.diff(sf)), 0.0, None)
    x = (edges[1:] + edges[:-1] + 1) / 2
    if abs(p.sum() - 1) > 1e-9:
        raise AccuracyError("the number of events cannot be calculated")
    return x, p / p.sum()


def _moments(part: Part, cut: float, sign: int) -> Tuple[float, float, float]:
    """Mean, mean square and maximum of the positive (or negative) side of a part, up to `cut`."""
    v = sign * part.x
    keep = (v > 0) & (v <= cut)
    v, p = v[keep], part.p[keep]
    return float(np.dot(v, p)), float(np.dot(v * v, p)), float(v.max()) if len(v) else 0.0


def _together(moments: Sequence[Tuple[float, float, float]]) -> Tuple[float, float, float]:
    """The same for the sum of independent parts."""
    mean = sum(m for m, _, _ in moments)
    return mean, sum(s - m * m for m, s, _ in moments) + mean * mean, sum(b for _, _, b in moments)


def _bernstein(variance: float, largest: float, eps: float) -> float:
    """How far a sum of independent amounts up to `largest` is above its mean at most, except with probability eps."""
    log = np.log(1 / eps)
    a = largest * log / 3
    return float(a + np.sqrt(a * a + 2 * variance * log))


def _cut(parts: Sequence[Part], eps: float) -> float:
    """An amount that each part exceeds (in size) with a probability of at most eps."""
    out = 0.0
    for part in parts:
        size = np.abs(part.x)
        order = np.argsort(size, kind="stable")
        beyond = np.cumsum(part.p[order][::-1])[::-1]  # P(size >= this point)
        k = int(np.searchsorted(-beyond, -eps))        # the first point with at most eps at or beyond it
        out = max(out, float(size[order][max(k - 1, 0)]))
    return out


def _join_fixed(parts: Sequence[Part]) -> List[Part]:
    """Fixed amounts are added to each other and to one of the others, so they need no grid."""
    fixed = [p for p in parts if len(p.x) == 1]
    rest = [p for p in parts if len(p.x) > 1]
    amount = sum(float(p.x[0]) for p in fixed)
    if not rest:
        return [fixed_part(amount)]
    if amount:
        rest[0] = Part(rest[0].x + amount, rest[0].p, rest[0].mean + amount, rest[0].var)
    return rest


def compound(freq: Dict[str, Any], parts: Sequence[Part]) -> LossDistribution:
    """The annual loss of a risk whose events each cost the sum of the (independent) parts."""
    validate_frequency(freq)
    events = _expected_events(freq)
    parts = _join_fixed(parts)
    mean_x, var_x = sum(p.mean for p in parts), sum(p.var for p in parts)
    if events == 0 or all(not np.any(p.x) for p in parts):
        out = nothing()
        out.prob_no_event = _prob_no_event(freq)
        return out
    mean = events * mean_x
    if freq["type"] == "poisson":
        var_n = events
    elif freq["type"] == "negbin":
        var_n = events + events ** 2 / float(freq["shape"])
    else:
        var_n = events * (1 - events)
    var = events * var_x + var_n * mean_x ** 2
    if not np.isfinite(mean):
        raise AccuracyError("the losses are too large to calculate")
    none = _prob_no_event(freq)

    if len(parts) == 1 and freq["type"] == "bernoulli":  # exact
        one = parts[0].thinned(events)
        return LossDistribution(one.x, one.p, mean, var, none)
    if len(parts) == 1 and len(parts[0].x) == 1:          # exact
        count, p = _count_points(freq)
        x = count * parts[0].x[0]
        if x[-1] < x[0]:  # a fixed gain
            x, p = x[::-1], p[::-1]
        return LossDistribution(x, p, mean, var, none)
    if events > MAX_EVENTS:
        raise AccuracyError(f"more than {MAX_EVENTS:,.0f} events a year; give it as a yearly loss instead")

    # Leave out events so large that even one a year is less likely than YEAR_EPS
    cut = _cut(parts, min(1e-6, YEAR_EPS / (events * len(parts))))
    kept = []
    for part in parts:
        keep = np.abs(part.x) <= cut
        kept.append(Part(part.x[keep], part.p[keep], part.mean, part.var))
    mass = [float(p.p.sum()) for p in kept]
    inside = sum(float(np.dot(p.x, p.p)) * float(np.prod(mass[:i] + mass[i + 1:])) for i, p in enumerate(kept))
    points_mean = sum(float(np.dot(p.x, p.p)) for p in parts)
    tail_mean = events * (points_mean - inside)

    # Where the annual loss can be: at most (and at least) this, except with a negligible probability
    up, down = (_together([_moments(p, cut, sign) for p in kept]) for sign in (1, -1))
    if freq["type"] == "bernoulli":
        low, high = -down[2], up[2]
    else:
        most = least = events
        if freq["type"] == "negbin":  # a Poisson with a gamma-distributed rate
            shape = float(freq["shape"])
            most = float(stats.gamma.isf(YEAR_EPS / 10, shape, scale=events / shape))
            least = max(float(np.nan_to_num(stats.gamma.ppf(FLOOR_EPS, shape, scale=events / shape))), 0.0)
        high = most * up[0] + _bernstein(most * up[1], up[2], YEAR_EPS / 10)
        low = 0.0
        # The sum of non-negative amounts X is below its mean by more than sqrt(2 ln(1/eps) E[sum X^2])
        # with a probability of at most eps; leaving out the largest amounts often gives a better floor
        if least > 2 * np.log(1 / FLOOR_EPS) and up[2] > 0:
            for c in np.geomspace(up[2] * 1e-6, up[2], 50):
                m, s, _ = _together([_moments(p, c, 1) for p in kept])
                low = max(low, least * m - float(np.sqrt(2 * np.log(1 / FLOOR_EPS) * least * s)))
        if down[2] > 0:
            low -= most * down[0] + _bernstein(most * down[1], down[2], FLOOR_EPS)

    placed = [_Placed(part.x, part.p) for part in kept]

    def spectrum(h: float, n: int, tilt: float) -> Tuple[np.ndarray, int]:
        z = np.ones(n // 2 + 1, dtype=complex)
        for points in placed:
            z *= points.transform(h, n, tilt)
        first = int(np.floor(low / h))
        if freq["type"] == "bernoulli":
            return (1.0 - events + events * z) * np.exp(tilt * first), first
        return np.exp(_log_pgf(freq, 1.0 - z) + tilt * first), first

    # an event can cost exactly 0; with gains, two can also cancel out, but that only adds to P(loss = 0)
    free = float(np.prod([p.p[p.x == 0].sum() for p in kept]))
    zero = (1.0 - events + events * free if freq["type"] == "bernoulli"
            else float(np.exp(_log_pgf(freq, 1.0 - free))))
    size = events * sum(float(np.dot(np.abs(p.x), p.p)) for p in parts)
    kept_mean = [float(np.dot(p.x, p.p)) for p in kept]
    kept_var = sum(float(np.dot(p.x ** 2, p.p)) - m * m for p, m in zip(kept, kept_mean))
    spread = events * kept_var + var_n * sum(kept_mean) ** 2
    return _checked(spectrum, low, high - low, zero, mean, var, none, tail_mean, size, spread)


def _prob_no_event(freq: Dict[str, Any]) -> float:
    if freq["type"] == "bernoulli":
        return 1.0 - float(freq["p"])
    return float(np.exp(_log_pgf(freq, 1.0)))


# =========================================================================
# Sums of independent losses
# =========================================================================

def add_up(losses: Sequence[LossDistribution]) -> LossDistribution:
    """The sum of independent annual losses."""
    none = float(np.prod([d.prob_no_event for d in losses])) if losses else 1.0
    losses = [d for d in losses if np.any(d.x) or d.mean]
    if any(not np.any(d.x) for d in losses):
        # losses all too rare for points (only a mean, in tail_mean): nothing to add on the grids
        rare = [d for d in losses if not np.any(d.x)]
        out = add_up([d for d in losses if np.any(d.x)])
        return LossDistribution(out.x, out.pmf, out.mean + sum(d.mean for d in rare), out.var + sum(d.var for d in rare),
                                none, out.tail_mean + sum(d.tail_mean for d in rare))
    if len(losses) < 2:
        out = losses[0] if losses else nothing()
        return LossDistribution(out.x, out.pmf, out.mean, out.var, none, out.tail_mean)
    mean, var = sum(d.mean for d in losses), sum(d.var for d in losses)
    tail_mean = sum(d.tail_mean for d in losses)
    parts = [Part(d.x, d.pmf, d.mean, d.var) for d in losses]
    cut = _cut(parts, YEAR_EPS / len(parts))
    kept = []
    for part in parts:
        keep = np.abs(part.x) <= cut
        tail_mean += float(np.dot(part.x[~keep], part.p[~keep]))
        kept.append((part.x[keep], part.p[keep]))
    offset = [float(x[0]) for x, _ in kept]
    centre = [float(np.dot(x - a, p)) for (x, p), a in zip(kept, offset)]
    spread = sum(float(np.dot((x - a - m) ** 2, p)) for (x, p), a, m in zip(kept, offset, centre))
    largest = [float(x[-1]) - a for (x, _), a in zip(kept, offset)]
    width = min(sum(centre) + _bernstein(spread, max(largest), YEAR_EPS), sum(largest))

    placed = [_Placed(x, p) for x, p in kept]

    def spectrum(h: float, n: int, tilt: float) -> Tuple[np.ndarray, int]:
        out = np.ones(n // 2 + 1, dtype=complex)
        first = 0
        for points, a in zip(placed, offset):
            base = int(np.floor(a / h + 1e-7))
            first += base
            out *= points.transform(h, n, tilt, base)
        # the parts are steps from their own base; the sum is put at its place on the (circular) grid
        shift = np.exp(-2j * np.pi * (first % n) / n * np.arange(n // 2 + 1)) if first % n else 1.0
        return out * shift, first

    # each part starts up to one step above its base
    width += 0.0 if not any(offset) else width * len(losses) / POINTS
    zero = float(np.prod([p[x == 0].sum() for x, p in kept]))
    size = sum(float(np.dot(np.abs(d.x), d.pmf)) + abs(d.tail_mean) for d in losses)
    lump = float(np.prod([p[x == a].sum() for (x, p), a in zip(kept, offset)]))
    return _checked(spectrum, sum(offset), width, zero, mean, var, none, tail_mean, size, spread, lump)
