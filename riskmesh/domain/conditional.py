"""
Exact annual losses of risks that share drivers, without simulation (conditional FFT).

A driver that varies from year to year has one standard normal shock Z a year; a risk it drives
has its frequency multiplied by exp(af Z - af^2/2) and every loss of that year by
exp(ai Z - ai^2/2 - af ai), with af and ai its sensitivities times the driver's sigma (see
risk_model.driver_multipliers, which Monte Carlo uses). Given the shocks, the risks are
independent, and each one's annual loss is a compound distribution (compound.py) with a scaled
frequency, times the loss multiplier. So the total is a mixture over the shocks of sums of
independent risks.

The mixture is an integral over the shocks, taken with Gauss-Hermite quadrature: a few dozen
shock levels, each with its weight, so the far tail of the shock is covered too. Drivers that drive
no risk together are independent of each other: each group of drivers (linked by risks that
several of them drive) gets its own quadrature, and the groups are added up as independent sums.
A group with several drivers needs points in each direction, so the number of points per driver
is less; a group too large for that raises AccuracyError (use Monte Carlo).

A driver that scales the loss needs more than a few shock levels: a narrow loss (a fixed amount,
say) times the multiplier at a few levels is a staircase, and its percentiles fall on the steps.
So each level stands for its share of the shocks (the Gauss-Hermite weights split the normal
distribution into cells, each around its level), and where a risk's loss is scaled, that cell is
split into sub-cells of equal probability, close enough that the multiplier changes by at most a
step (log) within one: the coarsest of SPLIT_STEPS with which the risk's annual loss over the
shocks is the same as with half of it (a wide loss needs few sub-cells, a narrow one many). At a sub-cell the frequency is the one at the level (one
compound distribution for all its sub-cells) and the loss multiplier its exact mean over the
sub-cell. A driver that only scales frequency keeps its Gauss-Hermite levels as they are.

The quadrature is the only new approximation (each distribution is checked by compound.py). It
uses the fewest points per driver that integrate the group's expected loss given the shocks, and
its square and cube, within TOLERANCE of their exact values (closed forms, as the shocks are
normal); if no number of points does, AccuracyError is raised and Monte Carlo can be used.

Correlations. Monte Carlo gives correlated risks' annual losses, given their drivers, the order of
normal scores with the given correlations (a Gaussian copula, see dependence.py). The same model
without simulation: the scores' correlation matrix is written as common factors, R = B B' on the
off-diagonal (each risk's own part makes the diagonal 1), with as few factors as fit within
FACTOR_TOLERANCE (at most MOST_FACTORS). Given the factors F, the scores are independent, and a
risk's annual loss given F is its annual loss (given its drivers) with its rank moved: its
distribution function G becomes Phi((Phi^-1(G) - b.F) / sqrt(1 - |b|^2)). So, given the factors,
the risks are independent again, and the total is a mixture over the factors (again Gauss-Hermite
quadrature) of sums of independent risks; drivers are integrated inside, for each level of the
factors. A risk alone keeps its exact annual loss. The points per factor are the fewest with
which the quadrature gives each risk's probability of being in its worst 10%, 1% and 0.1% within
PROBABILITY_TOLERANCE, and the probability that two risks are both in their worst 10% or 1% within
JOINT_TOLERANCE of the exact one (bivariate normal); correlations too strong for that, or needing
too many factors, raise AccuracyError (use Monte Carlo).

Tail dependence (dependence.Copula). With the t-copula, a group of correlated risks' scores are
normal scores divided by one common S = sqrt(W / nu), W chi-squared with nu degrees of freedom.
Given the factors and S, the risks are again independent, and a risk's distribution function G
becomes Phi((T^-1(G) S - b.F) / sqrt(1 - |b|^2)), T the t distribution with nu degrees of freedom.
So S is one more dimension to integrate: Gauss-Legendre quadrature over log W between the
chi-squared's SCALE_RANGE and 1 - SCALE_RANGE quantiles, each point weighted by the density (the
small values of W, which make the tail, need points of their own; Gauss-Laguerre over W misses
them). With tail stress, the stressed years have their own loadings (from
the stressed correlations), so a group's levels are those of the ordinary years with weight
1 - STRESSED_YEARS and those of the stressed years with weight STRESSED_YEARS. The points are
checked as above, against the exact tail probabilities of the t-copula (one integral over W of the
bivariate normal's, written with Owen's T) and of the mixture; if no number of points within
MOST_POINTS does, AccuracyError is raised and the figures are simulated.
"""

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from numpy.polynomial.hermite_e import hermegauss
from numpy.polynomial.legendre import leggauss
from scipy import integrate
from scipy.special import ndtr, ndtri, owens_t, stdtrit
from scipy.stats import chi2

from . import analytic, common_failure
from .compound import CHECK_AT, YEAR_EPS, AccuracyError, LossDistribution, _merge, add_up
from .compound import TOLERANCE as COMPOUND_TOLERANCE
from .decisions import scale_frequency

VERSION = "conditional-4"        # bump when results change, so stored runs are not reused
                                 # (4: the t-copula and tail stress; the Gaussian copula is as in 3)
STEPS = (6, 8, 12, 16, 24, 32)   # points per driver tried, fewest first
MOST_FAILURES = 6                # failures of controls that act together in a group of risks; more: simulate
MOST_POINTS = 300                # points (combinations of shock levels) for a group of drivers; more: simulate
TOLERANCE = 1e-4                 # the quadrature's moments are this close to the exact ones (share)
FACTOR_TOLERANCE = 0.005         # the factors' correlations are at most this far from the given ones
MOST_FACTORS = 3                 # common factors for a group of correlated risks; more: simulate
MOST_SHARE = 0.95                # at most this share of a risk's own bad luck is common (|b|^2)
PROBABILITY_TOLERANCE = 0.01     # a risk's tail probabilities from the quadrature (share)
JOINT_TOLERANCE = 0.02           # two risks in their tails together (share)
ALONE_LEVELS = (0.9, 0.99, 0.999)
JOINT_LEVELS = (0.9, 0.99)
SPLIT_STEPS = (0.64, 0.32, 0.16, 0.08, 0.04, 0.02, 0.01, 0.005)  # how much a loss multiplier may change
                                 # (log) within a sub-cell, tried coarsest first (see Joint._split_step)
MOST_SPLIT = 256                 # sub-cells of one cell in one direction at most
MOST_LEVELS = 2000               # levels (sub-cells) of a group at most; more: the sub-cells get wider
FAR = 6.0                        # shocks this far out count for the width of a cell in the tail
RARE = 1e-7                      # levels of the factors less likely than this are left out (see _factor_grid)
SCALE_STEPS = (8, 12, 16, 20, 24)  # points for the t-copula's common scale, tried fewest first
SCALE_RANGE = 1e-7                 # the scale's quadrature covers W between these quantiles
MOST_TAIL_POINTS = 800             # levels of a group with tail dependence at most (factors x scale x regimes)

Pair = Tuple[str, str, float]


def varying_links(risk: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The risk's links to drivers that vary from year to year and move it."""
    return [link for link in risk.get("drivers") or []
            if float(link.get("sigma") or 0) > 0 and (link.get("f") or link.get("i"))]


def driver_groups(risks: Dict[str, Dict[str, Any]], residual: bool = False) -> List[Tuple[List[str], List[str]]]:
    """
    [(driver ids, risk ids)]: the drivers that act together (through a risk), and their risks. With residual, the
    failures of controls too (common_failure.py), which act in the same way.
    """
    parent: Dict[str, str] = {}

    def find(d: str) -> str:
        while parent[d] != d:
            parent[d] = parent[parent[d]]
            d = parent[d]
        return d
    movers = {rid: [link["id"] for link in varying_links(r) + common_failure.links(r, residual)] for rid, r in risks.items()}
    for ids in movers.values():
        for d in ids:
            parent.setdefault(d, d)
        for d in ids[1:]:
            parent[find(d)] = find(ids[0])
    groups: Dict[str, Tuple[List[str], List[str]]] = {}
    for d in sorted(parent):
        groups.setdefault(find(d), ([], []))[0].append(d)
    for rid in sorted(risks):
        ids = movers[rid]
        if ids:
            groups[find(ids[0])][1].append(rid)
    return list(groups.values())


def _grid(counts: Sequence[int]) -> Tuple[np.ndarray, np.ndarray]:
    """Shock levels (rows of standard normals, counts[i] levels for the i-th) and their weights (sum 1)."""
    rules = [hermegauss(n) for n in counts]
    grids = np.meshgrid(*[z for z, _ in rules], indexing="ij")
    weights = np.meshgrid(*[w / w.sum() for _, w in rules], indexing="ij")
    return (np.stack([g.ravel() for g in grids], axis=1),
            np.prod(np.stack([g.ravel() for g in weights], axis=1), axis=1))


def _factor_grid(counts: Sequence[int]) -> Tuple[np.ndarray, np.ndarray]:
    """
    As _grid, without the levels less likely than RARE: there a risk's annual loss is moved so far
    into its tail that its points (which reach to about once in 10^9 years) no longer describe it.
    What they would add is far below the accuracy checked (factor_points does so without them).
    """
    shocks, weights = _grid(counts)
    keep = weights >= RARE
    return shocks[keep], weights[keep] / weights[keep].sum()


def _nodes(k: int, per_driver: int) -> Tuple[np.ndarray, np.ndarray]:
    """Shock levels (rows of k standard normals) and their weights (sum 1)."""
    return _grid([per_driver] * k)


def _edge(below: float, above: float) -> float:
    """The shock with probability `below` under it and `above` over it (accurate in both tails)."""
    if below <= 0:
        return -math.inf
    if above <= 0:
        return math.inf
    return float(ndtri(below)) if below < 0.5 else -float(ndtri(above))


def _between(lo: float, hi: float) -> float:
    """P(lo < Z < hi) for a standard normal Z (accurate in both tails)."""
    return float(ndtr(-lo) - ndtr(-hi)) if lo > 0 else float(ndtr(hi) - ndtr(lo))


def _cells(n: int, spread: float, step: float) -> List[List[Tuple[float, float, float]]]:
    """
    For the n-point rule in one direction: each level's cell, split into sub-cells of equal
    probability so that exp(spread Z) changes by about `step` (log) within one: [(lo, hi, share)].
    """
    _, w = hermegauss(n)
    w = w / w.sum()
    below = np.concatenate([[0.0], np.cumsum(w)])
    above = np.concatenate([np.cumsum(w[::-1])[::-1], [0.0]])
    z, _ = hermegauss(n)
    out = []
    for i in range(n):
        lo, hi = _edge(below[i], above[i]), _edge(below[i + 1], above[i + 1])
        width = min(hi, FAR) - max(lo, -FAR) if max(lo, -FAR) < min(hi, FAR) else 1.0
        parts = int(min(max(math.ceil(spread * width / step), 1), MOST_SPLIT)) if spread > 0 else 1
        edges = [_edge(below[i] + w[i] * t / parts, above[i + 1] + w[i] * (parts - t) / parts) for t in range(parts + 1)]
        edges[0], edges[-1] = lo, hi
        out.append([(edges[t], edges[t + 1], 1.0 / parts) for t in range(parts)])
    return out


Levels = Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]


def _levels(n: int, spread: np.ndarray, step: float) -> Levels:
    """
    A group's levels with n points per driver: for each, its point's shocks (where the frequency
    is taken), its weight, its sub-cell (lo and hi in each direction), over which a loss
    multiplier is integrated, and its point's number (as in _nodes). spread: per driver, the
    largest loss sensitivity on it; step: how much a loss multiplier may change within a sub-cell.
    """
    k = len(spread)
    z, w = hermegauss(n)
    w = w / w.sum()
    scale = 1.0
    while True:
        cells = [_cells(n, float(s) * scale, step) for s in spread]
        count = sum(math.prod(len(cells[d][i[d]]) for d in range(k)) for i in np.ndindex(*([n] * k)))
        if count <= MOST_LEVELS or scale < 1e-3:
            break
        scale /= 2
    shocks, weights, lo, hi, points = [], [], [], [], []
    for number, i in enumerate(np.ndindex(*([n] * k))):
        point = [float(z[d]) for d in i]
        weight = math.prod(float(w[d]) for d in i)
        for sub in np.ndindex(*[len(cells[d][i[d]]) for d in range(k)]):
            parts = [cells[d][i[d]][sub[d]] for d in range(k)]
            shocks.append(point)
            weights.append(weight * math.prod(p[2] for p in parts))
            lo.append([p[0] for p in parts])
            hi.append([p[1] for p in parts])
            points.append(number)
    return (np.array(shocks).reshape(-1, k), np.array(weights), np.array(lo).reshape(-1, k),
            np.array(hi).reshape(-1, k), np.array(points))


def _close(a: float, b: float, mean: float) -> bool:
    """Two percentiles that agree within compound.TOLERANCE (or are both negligible)."""
    return abs(a - b) <= COMPOUND_TOLERANCE * max(abs(a), abs(b), 1e-9 * abs(mean))


def _cell_mean(a: float, lo: float, hi: float) -> float:
    """E[exp(aZ - a^2/2) | lo < Z < hi] for a standard normal Z."""
    if a == 0:
        return 1.0
    inside = _between(lo, hi)
    return _between(lo - a, hi - a) / inside if inside > 0 else math.exp(a * (lo if math.isfinite(lo) else hi) - a * a / 2)


def _scaled(d: LossDistribution, k: float) -> LossDistribution:
    """The annual loss with every loss times k."""
    return LossDistribution(d.x * k, d.pmf, d.mean * k, d.var * k * k, d.prob_no_event, d.tail_mean * k)


def mix(dists: Sequence[LossDistribution], weights: Any) -> LossDistribution:
    """The mixture: with probability weights[j], the loss has distribution dists[j]."""
    x = np.concatenate([d.x for d in dists])
    p = np.concatenate([d.pmf * w for d, w in zip(dists, weights)])
    order = np.argsort(x, kind="stable")
    x, p = _merge(x[order], p[order])
    mean = sum(w * d.mean for d, w in zip(dists, weights))
    second = sum(w * (d.var + d.mean ** 2) for d, w in zip(dists, weights))
    return LossDistribution(x, p, mean, second - mean ** 2,
                            sum(w * d.prob_no_event for d, w in zip(dists, weights)),
                            sum(w * d.tail_mean for d, w in zip(dists, weights)))


def _one(risk: Dict[str, Any], residual: bool, kf: float, ki: float) -> LossDistribution:
    freq, impact = analytic._specs(risk, residual)
    if abs(kf - 1) > 1e-12:
        freq = scale_frequency(freq, kf)
    d = analytic.annual_loss((freq, impact))
    return _scaled(d, ki) if abs(ki - 1) > 1e-12 else d


class Exposure:
    """
    For the check: each risk's expected annual loss m, and its expected loss given the shocks as
    m exp(a.z - c) (frequency times loss multiplier), as rows a and numbers c; and each risk's
    sensitivities of frequency (af) and loss (ai) to each driver, times its sigma.
    """

    def __init__(self, risks: Dict[str, Dict[str, Any]], ids: List[str], drivers: List[str], residual: bool):
        column = {d: j for j, d in enumerate(drivers)}
        k = len(drivers)
        self.m: np.ndarray = np.zeros(len(ids))
        self.af: np.ndarray = np.zeros((len(ids), k))
        self.ai: np.ndarray = np.zeros((len(ids), k))
        for r, rid in enumerate(ids):
            self.m[r] = analytic.annual_loss(analytic._specs(risks[rid], residual)).mean
            for link in varying_links(risks[rid]):
                af = float(link.get("f") or 0.0) * float(link["sigma"])
                ai = float(link.get("i") or 0.0) * float(link["sigma"])
                self.af[r, column[link["id"]]] += af
                self.ai[r, column[link["id"]]] += ai
        self.a: np.ndarray = self.af + self.ai
        self.c: np.ndarray = (self.af ** 2 / 2 + self.ai ** 2 / 2 + self.af * self.ai).sum(axis=1)

    @property
    def spread(self) -> np.ndarray:
        """Per driver, the largest loss sensitivity on it."""
        return np.abs(self.ai).max(axis=0)


def _level_multipliers(af: np.ndarray, ai: np.ndarray, shocks: np.ndarray, weights: np.ndarray,
                       lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """
    At each level (with these weights): the multipliers on frequency and on loss (rows 0 and 1) for
    these sensitivities. The loss multiplier is scaled so that their product has mean 1 over the
    levels, as it has over the shocks: the frequency is taken at the level's point, not over its
    sub-cell, which the means would otherwise notice a little.
    """
    kf = np.exp(shocks @ af - float(af @ af) / 2)
    ki = np.ones(len(shocks))
    for d in np.flatnonzero(ai):
        ki *= np.array([_cell_mean(float(ai[d]), float(lo_), float(hi_)) for lo_, hi_ in zip(lo[:, d], hi[:, d])])
    return np.vstack([kf, ki / float(weights @ (kf * ki))])


def _moments_agree(e: Exposure, shocks: np.ndarray, weights: np.ndarray) -> bool:
    """
    Whether the quadrature integrates the group's expected loss given the shocks, M(z), and its
    square and cube exactly enough: E[M^k] has a closed form, as the shocks are normal. (At the
    points; the sub-cells of a loss multiplier only make it finer.)
    """
    m, a, c = e.m, e.a, e.c
    at = np.exp(shocks @ a.T - c) @ m            # M at each point
    if not at.any():
        return True
    for k in (1, 2, 3):
        if k == 3 and len(m) > 25:
            break   # too many terms; the square checks the spread
        exact = 0.0
        for idx in np.ndindex(*([len(m)] * k)):
            s = a[list(idx)].sum(axis=0)
            exact += float(np.prod(m[list(idx)])) * math.exp(float(s @ s) / 2 - float(c[list(idx)].sum()))
        if abs(float(weights @ at ** k) - exact) > TOLERANCE * exact:
            return False
    return True


def points_for(k: int, e: Exposure) -> int:
    """The fewest points per driver whose quadrature is exact enough (AccuracyError if none is)."""
    for n in STEPS:
        if n ** k > MOST_POINTS:
            break
        if _moments_agree(e, *_nodes(k, n)):
            return n
    raise AccuracyError(f"{k} drivers act together through their risks, with too strong an effect to "
                        "calculate without simulation")


def _sensitivities(risk: Dict[str, Any], column: Dict[str, int]) -> Tuple[np.ndarray, np.ndarray]:
    """The risk's sensitivities of frequency and loss to each driver of its group, times its sigma."""
    af, ai = np.zeros(len(column)), np.zeros(len(column))
    for link in varying_links(risk):
        af[column[link["id"]]] += float(link.get("f") or 0.0) * float(link["sigma"])
        ai[column[link["id"]]] += float(link.get("i") or 0.0) * float(link["sigma"])
    return af, ai


# ---------------------------------------------------------------------------------------------
# Correlations as common factors
# ---------------------------------------------------------------------------------------------

def correlation_groups(pairs: Sequence[Pair]) -> List[Tuple[List[str], List[Pair]]]:
    """[(risk ids, their pairs)]: risks that are correlated with each other, directly or through others."""
    parent: Dict[str, str] = {}

    def find(r: str) -> str:
        while parent[r] != r:
            parent[r] = parent[parent[r]]
            r = parent[r]
        return r
    for a, b, _ in pairs:
        parent.setdefault(a, a)
        parent.setdefault(b, b)
        parent[find(b)] = find(a)
    groups: Dict[str, Tuple[List[str], List[Pair]]] = {}
    for r in sorted(parent):
        groups.setdefault(find(r), ([], []))[0].append(r)
    for pair in pairs:
        groups[find(pair[0])][1].append(pair)
    return list(groups.values())


def _principal(target: np.ndarray, k: int) -> np.ndarray:
    """k factors whose loadings B give B B' close to the target off the diagonal (principal axes)."""
    off = ~np.eye(len(target), dtype=bool)
    share = np.abs(np.where(off, target, 0.0)).max(axis=1)
    b = np.zeros((len(target), k))
    for _ in range(5000):
        s = target.copy()
        np.fill_diagonal(s, share)
        values, vectors = np.linalg.eigh(s)
        b = vectors[:, ::-1][:, :k] * np.sqrt(np.clip(values[::-1][:k], 0.0, None))
        new = np.minimum((b * b).sum(axis=1), MOST_SHARE)
        if np.abs(new - share).max() < 1e-12:
            break
        share = new
    return b


def loadings(ids: Sequence[str], pairs: Sequence[Pair]) -> np.ndarray:
    """Each risk's loadings on the fewest common factors that give the pairs' correlations."""
    from .dependence import correlation_matrix
    target, _ = correlation_matrix(ids, pairs)   # the nearest valid one, as Monte Carlo uses
    off = ~np.eye(len(ids), dtype=bool)
    for k in range(1, min(MOST_FACTORS, max(len(ids) - 1, 1)) + 1):
        b = _principal(target, k)
        if np.abs((b @ b.T - target)[off]).max() <= FACTOR_TOLERANCE:
            return b
    raise AccuracyError(f"the correlations of {len(ids)} risks need more than {MOST_FACTORS} common factors, "
                        "or are too strong")


def _both_beyond(r: float, c: float) -> float:
    """P(X > c and Y > c) for standard normals with correlation r."""
    if abs(r) < 1e-12:
        return float(ndtr(-c)) ** 2
    s = math.sqrt(1 - r * r)
    value, _ = integrate.quad(lambda x: math.exp(-x * x / 2) / math.sqrt(2 * math.pi) * float(ndtr((r * x - c) / s)),
                              c, np.inf, epsabs=1e-14, epsrel=1e-10)
    return float(value)


def factor_points(b: np.ndarray) -> int:
    """The fewest points per factor with which the risks' tails come out right (see the module)."""
    k = b.shape[1]
    own = np.sqrt(1 - (b * b).sum(axis=1))
    implied = b @ b.T
    both = [(i, j) for i in range(len(b)) for j in range(i + 1, len(b))]
    exact = {(c, i, j): _both_beyond(float(implied[i, j]), c)
             for c in (float(ndtri(q)) for q in JOINT_LEVELS) for i, j in both}
    for n in STEPS:
        if n ** k > MOST_POINTS:
            break
        f, w = _factor_grid([n] * k)
        shift = f @ b.T
        ok = True
        for q in ALONE_LEVELS:
            c = float(ndtri(q))
            beyond = ndtr((shift - c) / own)   # each risk in its worst 1 - q, at each level of the factors
            if np.abs(w @ beyond / (1 - q) - 1).max() > PROBABILITY_TOLERANCE:
                ok = False
                break
            if q in JOINT_LEVELS and any(abs(float(w @ (beyond[:, i] * beyond[:, j])) - exact[(c, i, j)])
                                         > JOINT_TOLERANCE * exact[(c, i, j)] for i, j in both):
                ok = False
                break
        if ok:
            return n
    raise AccuracyError(f"{len(b)} risks are correlated too strongly to calculate without simulation")


def _t_scores(q: np.ndarray, nu: float) -> np.ndarray:
    """
    The t quantiles of q, with the ends set here: scipy's versions differ there (nan or inf at 1, and
    the wrong sign at 0). Below 1e-100 there is no probability left to place.
    """
    inside = (q > 1e-100) & (q < 1.0)
    scores = stdtrit(nu, np.where(inside, q, 0.5))
    return np.asarray(np.where(inside, scores, np.where(q < 0.5, -np.inf, np.inf)), dtype=float)


def given(d: LossDistribution, shift: float, own: float, scale: float = 1.0,
          nu: Optional[float] = None) -> LossDistribution:
    """
    The annual loss given the common factors: its rank among the years moved by `shift` (in normal
    scores, with `own` the spread of the risk's own part), as the Gaussian copula of Monte Carlo.
    With the t-copula (nu degrees of freedom), `scale` is the common S at this level (see the module).
    """
    c = np.clip(d.cdf, 0.0, 1.0)
    if nu is None:
        cdf = ndtr((ndtri(c) - shift) / own)
    else:
        cdf = ndtr((_t_scores(c, nu) * scale - shift) / own)
    x, pmf = d.x, np.diff(cdf, prepend=0.0)
    beyond_before, beyond = 1.0 - float(c[-1]), max(1.0 - float(cdf[-1]), 0.0)
    tail = d.tail_mean
    if beyond_before > 1e-15 and d.tail_mean > 0:
        # the losses beyond the points: a point at their average, now with the probability they have here
        k = int(np.searchsorted(x, d.tail_mean / beyond_before))
        x, pmf, tail = np.insert(x, k, d.tail_mean / beyond_before), np.insert(pmf, k, beyond), 0.0
    mean = float(np.dot(x, pmf)) + tail
    var = float(np.dot((x - mean) ** 2, pmf))
    zero, zero_now = float(d.pmf[d.x == 0].sum()), float(pmf[x == 0].sum())
    none = d.prob_no_event * zero_now / zero if zero > 0 else d.prob_no_event
    if zero_now > 1 - YEAR_EPS and np.all(x >= 0):
        # a loss at all is rarer than the points reach (low levels of the factors): only its mean is kept
        return LossDistribution(np.zeros(1), np.ones(1), mean, var, none, mean)
    return LossDistribution(x, pmf, mean, var, none, tail)


def _both_beyond_t(r: float, c: float, nu: float) -> float:
    """P(X > c and Y > c) for the bivariate t with correlation r and nu degrees of freedom (c >= 0)."""
    a = math.sqrt(max(1 - r, 0.0) / (1 + r)) if r > -1 else math.inf

    def given_w(w: float) -> float:
        h = c * math.sqrt(w / nu)
        both = float(ndtr(-h)) - 2 * float(owens_t(h, a))   # bivariate normal, both beyond h (h >= 0)
        return both * float(chi2.pdf(w, nu))
    value, _ = integrate.quad(given_w, 0, np.inf, epsabs=1e-14, epsrel=1e-10, limit=400)
    return float(value)


class Block:
    """
    The levels of one group of correlated risks under a copula other than the plain Gaussian one
    (see the module): per level its weight, and each risk's shift and own spread, and the common scale.
    """

    def __init__(self, weights: np.ndarray, shift: np.ndarray, own: np.ndarray, scale: np.ndarray, factors: int = 0):
        self.weights, self.shift, self.own, self.scale = weights, shift, own, scale
        self.factors = factors


def _scale_nodes(n: int, nu: Optional[float]) -> Tuple[np.ndarray, np.ndarray]:
    """The common scale S = sqrt(W / nu) at n levels, and their weights (one level of 1 without the t-copula)."""
    if nu is None:
        return np.ones(1), np.ones(1)
    lo, hi = math.log(float(chi2.ppf(SCALE_RANGE, nu))), math.log(float(chi2.isf(SCALE_RANGE, nu)))
    x, w = leggauss(n)
    big_w = np.exp((x + 1) / 2 * (hi - lo) + lo)
    density = np.asarray(w * chi2.pdf(big_w, nu) * big_w, dtype=float)   # the density of log W
    return np.sqrt(big_w / nu), density / density.sum()


def _block(b: np.ndarray, nu: Optional[float], n: int, n_scale: int, p: float = 1.0) -> Block:
    """
    A group's levels for loadings b: the factors' levels (n per factor) times the scale's (n_scale),
    without the rarest, with weights that add up to p.
    """
    k = b.shape[1]
    f, wf = _grid([n] * k)
    s, ws = _scale_nodes(n_scale, nu)
    mine = np.sqrt(np.maximum(1.0 - (b * b).sum(axis=1), 1e-12))
    weights = np.outer(wf, ws).ravel()
    keep = weights >= RARE
    rows = np.repeat(f @ b.T, len(ws), axis=0)[keep]
    return Block(p * weights[keep] / weights[keep].sum(), rows, np.tile(mine, (len(rows), 1)),
                 np.tile(s, len(wf))[keep], k)


def _quantile(q: float, nu: Optional[float]) -> float:
    return float(ndtri(q)) if nu is None else float(stdtrit(nu, q))


def _regime_levels(b: np.ndarray, nu: Optional[float], room: int) -> Block:
    """
    The fewest levels (at most `room`) with which the tails of risks with loadings b come out right,
    as in factor_points but against the exact tail probabilities of this copula (AccuracyError if none do).
    """
    k, count = b.shape[1], len(b)
    implied = b @ b.T
    both = [(i, j) for i in range(count) for j in range(i + 1, count)]
    exact: Dict[Tuple[float, int, int], float] = {}
    for q in JOINT_LEVELS:
        c = _quantile(q, nu)
        for i, j in both:
            r = float(implied[i, j])
            exact[(q, i, j)] = _both_beyond(r, c) if nu is None else _both_beyond_t(r, c, nu)
    candidates = sorted((n ** k * m, n, m) for n in STEPS for m in (SCALE_STEPS if nu is not None else (1,)))
    for total, n, m in candidates:
        if total > room:
            break
        blk = _block(b, nu, n, m)
        ok = True
        for q in ALONE_LEVELS:
            c = _quantile(q, nu)
            beyond = ndtr((blk.shift - c * blk.scale[:, None]) / blk.own)
            if np.abs(blk.weights @ beyond / (1 - q) - 1).max() > PROBABILITY_TOLERANCE:
                ok = False
                break
            if q in JOINT_LEVELS and any(abs(float(blk.weights @ (beyond[:, i] * beyond[:, j])) - exact[(q, i, j)])
                                         > JOINT_TOLERANCE * exact[(q, i, j)] for i, j in both):
                ok = False
                break
        if ok:
            return blk
    raise AccuracyError(f"the tail dependence of {count} correlated risks is too strong to calculate without "
                        "simulation")


def block_levels(regimes: Sequence[Tuple[float, np.ndarray]], nu: Optional[float]) -> Block:
    """
    A group's levels: those of each regime (weight, loadings), each the fewest with which its tails
    come out right, together (a mixture: the weights of a regime's levels add up to its weight).
    """
    parts: List[Block] = []
    room = MOST_TAIL_POINTS
    for p, b in regimes:
        blk = _regime_levels(b, nu, room - (len(regimes) - 1 - len(parts)))
        room -= len(blk.weights)
        parts.append(Block(p * blk.weights, blk.shift, blk.own, blk.scale, blk.factors))
    return Block(np.concatenate([x.weights for x in parts]), np.vstack([x.shift for x in parts]),
                 np.vstack([x.own for x in parts]), np.concatenate([x.scale for x in parts]),
                 max(x.factors for x in parts))


def _product(blocks: Sequence[Block]) -> Block:
    """The levels of independent groups together (every combination), without the rarest."""
    out = blocks[0]
    for b in blocks[1:]:
        n, m = len(out.weights), len(b.weights)
        out = Block(np.repeat(out.weights, m) * np.tile(b.weights, n),
                    np.hstack([np.repeat(out.shift, m, axis=0), np.tile(b.shift, (n, 1))]),
                    np.hstack([np.repeat(out.own, m, axis=0), np.tile(b.own, (n, 1))]),
                    np.column_stack([np.repeat(out.scale.reshape(n, -1), m, axis=0),
                                     np.tile(b.scale.reshape(m, -1), (n, 1))]), out.factors + b.factors)
    keep = out.weights >= RARE
    return Block(out.weights[keep] / out.weights[keep].sum(), out.shift[keep], out.own[keep],
                 out.scale.reshape(len(out.weights), -1)[keep], out.factors)


# ---------------------------------------------------------------------------------------------
# The joint annual losses
# ---------------------------------------------------------------------------------------------

def _failure_states(chances: Sequence[float]) -> Tuple[np.ndarray, np.ndarray]:
    """Every combination of independent failures (rows of 0 and 1), and how likely it is."""
    states = np.array(list(np.ndindex(*([2] * len(chances)))), dtype=float)
    p = np.array(chances)
    return states, np.prod(np.where(states > 0, p, 1.0 - p), axis=1)


class Group:
    """
    Drivers that act together, their risks, and the shock levels with their weights: at each, the
    point where the frequency is taken and the sub-cell over which a loss multiplier is (see the module).
    """

    def __init__(self, drivers: List[str], ids: List[str], shocks: np.ndarray, weights: np.ndarray,
                 lo: np.ndarray, hi: np.ndarray, point: np.ndarray, chances: Optional[Dict[str, float]] = None):
        self.chances = chances or {}     # the failures of controls that act on these risks, and their chance a year
        if self.chances:                 # every level of the drivers in every combination of failures
            failed, chance = _failure_states(list(self.chances.values()))
            n, m, width = len(weights), len(chance), int(point.max()) + 1
            shocks, lo, hi = (np.tile(x, (m, 1)) for x in (shocks, lo, hi))
            point = np.tile(point, m) + np.repeat(np.arange(1, m + 1) * width, n)
            weights, self.failed = np.outer(chance, weights).ravel(), np.repeat(failed, n, axis=0)
        self.drivers, self.ids, self.shocks, self.weights, self.lo, self.hi = drivers, ids, shocks, weights, lo, hi
        self.point = point   # levels with the same point share their frequency
        self.column = {d: j for j, d in enumerate(drivers)}
        self._multipliers: Dict[str, np.ndarray] = {}

    def multipliers(self, rid: str, risk: Dict[str, Any]) -> np.ndarray:
        """The risk's multipliers on frequency and loss at each level (rows 0 and 1)."""
        if rid not in self._multipliers:
            af, ai = _sensitivities(risk, self.column)
            k = _level_multipliers(af, ai, self.shocks, self.weights, self.lo, self.hi)
            for link in common_failure.links(risk, True) if self.chances else ():
                more = common_failure.multipliers(link, self.failed[:, list(self.chances).index(link["id"])])
                k = k * np.exp(np.vstack(more))
            self._multipliers[rid] = k
        return self._multipliers[rid]


class Component:
    """
    Risks that depend on each other through correlations (and the drivers of those risks): their
    groups of drivers, their correlated risks without drivers (`loose`), each correlated risk's
    loadings on the common factors, and the factors' levels with their weights.
    """

    def __init__(self, ids: List[str], groups: List[Group], loose: List[str], factors: int,
                 shocks: np.ndarray, weights: np.ndarray, levels: Optional[Dict[str, Tuple[np.ndarray, ...]]] = None):
        self.ids, self.groups, self.loose, self.factors = ids, groups, loose, factors
        self.shocks, self.weights = shocks, weights
        # with a copula other than the plain Gaussian one: per risk, its shift, own spread and scale per level
        self.levels = levels


class Joint:
    """
    The annual losses of risks that depend on each other through drivers that vary from year to
    year, and correlations, for any set of them: each risk's own, and sums. Risks without either
    are independent of everything; the risks of a group of drivers are independent given its
    shocks, and correlated risks given the common factors (see the module).
    """

    def __init__(self, risks: Dict[str, Dict[str, Any]], residual: bool = True,
                 correlations: Iterable[Pair] = (), copula: Any = None):
        from .dependence import GAUSSIAN
        self.copula = copula or GAUSSIAN
        self.risks, self.residual = risks, residual
        self.pairs = [(a, b, float(r)) for a, b, r in correlations or ()
                      if a in risks and b in risks and a != b and float(r) != 0]
        self.groups: List[Group] = []
        self._at_point: Dict[Tuple[str, int], LossDistribution] = {}
        for movers, ids in driver_groups(risks, residual):
            drivers = [d for d in movers if not d.startswith(common_failure.PREFIX)]
            chances = {x["id"]: float(x["p"]) for rid in ids for x in common_failure.links(risks[rid], residual)}
            if len(chances) > MOST_FAILURES:
                raise AccuracyError(f"{len(chances)} failures of controls act together through their risks, too many to "
                                    "calculate without simulation")
            if not drivers:
                one = np.zeros((1, 0))
                self.groups.append(Group([], ids, one, np.ones(1), one, one, np.zeros(1, dtype=int), chances))
                continue
            e = Exposure(risks, ids, drivers, residual)
            n = points_for(len(drivers), e)
            if n ** len(drivers) * 2 ** len(chances) > MOST_POINTS:
                raise AccuracyError("drivers and failures of controls act together in too many combinations to calculate "
                                    "without simulation")
            column = {d: j for j, d in enumerate(drivers)}
            step = min([self._split_step(rid, column, n) for rid in ids] + [math.inf])
            self.groups.append(Group(drivers, ids, *_levels(n, e.spread, step), chances))
        self.group_of = {rid: g for g in self.groups for rid in g.ids}
        self.components: List[Component] = []
        self.loading: Dict[str, np.ndarray] = {}
        self.adjusted = False   # the pairs did not fit together: the nearest valid correlations are used
        self._factors()
        self.component_of = {rid: c for c in self.components for rid in c.ids}
        self._at: Dict[Tuple[str, int], LossDistribution] = {}
        self._plain: Dict[str, LossDistribution] = {}
        self._sums: Dict[Tuple[Any, ...], LossDistribution] = {}   # sums over the shocks, by their risks

    def _point(self, rid: str, number: int, kf: float) -> LossDistribution:
        """The risk's annual loss at the given point of its group's drivers (frequency only)."""
        key = (rid, number)
        if key not in self._at_point:
            self._at_point[key] = _one(self.risks[rid], self.residual, kf, 1.0)
        return self._at_point[key]

    def _split_step(self, rid: str, column: Dict[str, int], n: int) -> float:
        """
        How finely the risk's loss multiplier must be split (see the module): halved from
        SPLIT_STEPS[0] until the risk's annual loss over the shocks is the same, within
        compound.TOLERANCE at compound.CHECK_AT, as with half the step (inf: no split needed).
        """
        af, ai = _sensitivities(self.risks[rid], column)
        if not ai.any():
            return math.inf
        spread = np.abs(ai)

        def over_shocks(step: float) -> LossDistribution:
            shocks, weights, lo, hi, points = _levels(n, spread, step)
            kf, ki = _level_multipliers(af, ai, shocks, weights, lo, hi)
            return mix([_scaled(self._point(rid, int(points[j]), float(kf[j])), float(ki[j]))
                        for j in range(len(weights))], weights)
        coarse = over_shocks(SPLIT_STEPS[0])
        for step in SPLIT_STEPS[1:]:
            fine = over_shocks(step)
            if all(_close(fine.quantile(q), coarse.quantile(q), fine.mean) for q in CHECK_AT):
                return step
            coarse = fine
        return SPLIT_STEPS[-1]

    def _factors(self) -> None:
        """The correlated risks' components, loadings and factor levels."""
        from .dependence import correlation_matrix
        groups_of_pairs = correlation_groups(self.pairs)
        self.adjusted = any(correlation_matrix(ids, pairs)[1] for ids, pairs in groups_of_pairs)
        if not self.copula.is_default:
            self._tail_factors(groups_of_pairs)
            return
        blocks = [(ids, loadings(ids, pairs)) for ids, pairs in groups_of_pairs]
        if not blocks:
            return
        parent: Dict[str, str] = {}

        def find(r: str) -> str:
            parent.setdefault(r, r)
            while parent[r] != r:
                parent[r] = parent[parent[r]]
                r = parent[r]
            return r
        for g in self.groups:
            for rid in g.ids[1:]:
                parent[find(rid)] = find(g.ids[0])
        for ids, _ in blocks:
            for rid in ids[1:]:
                parent[find(rid)] = find(ids[0])
        roots = sorted({find(ids[0]) for ids, _ in blocks})
        for root in roots:
            mine = [(ids, b) for ids, b in blocks if find(ids[0]) == root]
            k = sum(b.shape[1] for _, b in mine)
            counts: List[int] = []
            for _, b in mine:
                counts += [factor_points(b)] * b.shape[1]
            if math.prod(counts) > MOST_POINTS:
                raise AccuracyError(f"{len(mine)} groups of correlated risks act together through their drivers, "
                                    "with too many common factors to calculate without simulation")
            col = 0
            for ids, b in mine:
                for r, rid in enumerate(ids):
                    vector = np.zeros(k)
                    vector[col:col + b.shape[1]] = b[r]
                    self.loading[rid] = vector
                col += b.shape[1]
            groups = [g for g in self.groups if find(g.ids[0]) == root]
            loose = sorted(rid for ids, _ in mine for rid in ids if rid not in self.group_of)
            ids = sorted(set(loose) | {rid for g in groups for rid in g.ids})
            self.components.append(Component(ids, groups, loose, k, *_factor_grid(counts)))

    def _components_of(self, blocks: Sequence[Tuple[List[str], Any]]) -> List[List[int]]:
        """Which blocks of correlated risks act together through their drivers (positions in blocks)."""
        parent: Dict[str, str] = {}

        def find(r: str) -> str:
            parent.setdefault(r, r)
            while parent[r] != r:
                parent[r] = parent[parent[r]]
                r = parent[r]
            return r
        for g in self.groups:
            for rid in g.ids[1:]:
                parent[find(rid)] = find(g.ids[0])
        for ids, _ in blocks:
            for rid in ids[1:]:
                parent[find(rid)] = find(ids[0])
        out: Dict[str, List[int]] = {}
        for i, (ids, _) in enumerate(blocks):
            out.setdefault(find(ids[0]), []).append(i)
        return [out[root] for root in sorted(out)]

    def _tail_factors(self, groups_of_pairs: Sequence[Tuple[List[str], List[Pair]]]) -> None:
        """As _factors, with the t-copula's scale and the stressed years (see the module)."""
        from .dependence import STRESSED_YEARS, correlation_matrix
        cop = self.copula
        nu = cop.nu
        blocks: List[Tuple[List[str], Block]] = []
        for ids, pairs in groups_of_pairs:
            base = loadings(ids, pairs)
            regimes = [(1.0, base)]
            if cop.tail_stress:
                stressed_pairs = cop.stressed(pairs)
                self.adjusted = self.adjusted or correlation_matrix(ids, stressed_pairs)[1]
                regimes = [(1.0 - STRESSED_YEARS, base), (STRESSED_YEARS, loadings(ids, stressed_pairs))]
            for r, rid in enumerate(ids):
                self.loading[rid] = base[r]
            blocks.append((ids, block_levels(regimes, nu)))
        for members in self._components_of(blocks):
            mine = [blocks[i] for i in members]
            if math.prod(len(b.weights) for _, b in mine) > MOST_TAIL_POINTS:
                raise AccuracyError(f"{len(mine)} groups of correlated risks act together through their drivers, "
                                    "with too many levels of their tail dependence to calculate without simulation")
            together = _product([b for _, b in mine])
            levels: Dict[str, Tuple[np.ndarray, ...]] = {}
            col = 0
            for g, (ids, _) in enumerate(mine):
                for rid in ids:
                    levels[rid] = (together.shift[:, col], together.own[:, col], together.scale[:, g])
                    col += 1
            groups = [g for g in self.groups if any(rid in g.ids for ids, _ in mine for rid in ids)]
            loose = sorted(rid for ids, _ in mine for rid in ids if rid not in self.group_of)
            ids_all = sorted(set(loose) | {rid for g in groups for rid in g.ids})
            self.components.append(Component(ids_all, groups, loose, together.factors,
                                             np.zeros((len(together.weights), 0)), together.weights, levels))

    @property
    def dependent(self) -> bool:
        """Whether anything makes these risks depend on each other."""
        return bool(self.groups or self.components)

    def plain(self, rid: str) -> LossDistribution:
        if rid not in self._plain:
            self._plain[rid] = _one(self.risks[rid], self.residual, 1.0, 1.0)
        return self._plain[rid]

    def at(self, rid: str, j: int) -> LossDistribution:
        """The risk's annual loss at the j-th shock level of its group."""
        if (rid, j) not in self._at:
            g = self.group_of[rid]
            kf, ki = g.multipliers(rid, self.risks[rid])[:, j]
            d = self._point(rid, int(g.point[j]), float(kf))
            self._at[(rid, j)] = _scaled(d, float(ki)) if abs(ki - 1) > 1e-12 else d
        return self._at[(rid, j)]

    def _given(self, rid: str, j: Optional[int], comp: Optional[Component], m: Optional[int]) -> LossDistribution:
        """The risk's annual loss at shock level j of its drivers and level m of the common factors."""
        d = self.at(rid, j) if j is not None else self.plain(rid)
        if comp is None or m is None or rid not in self.loading:
            return d
        if comp.levels is not None:
            shift, own, scale = comp.levels[rid]
            return given(d, float(shift[m]), float(own[m]), float(scale[m]), self.copula.nu)
        b = self.loading[rid]
        return given(d, float(b @ comp.shocks[m]), math.sqrt(max(1.0 - float(b @ b), 1e-12)))

    def annual_loss(self, rid: str) -> LossDistribution:
        """One risk's annual loss over all years (its drivers' variation included; correlations change nothing)."""
        if rid not in self.group_of:
            return self.plain(rid)
        return self._of_group(self.group_of[rid], [rid])

    def _of_group(self, g: Group, mine: List[str], comp: Optional[Component] = None,
                  m: Optional[int] = None) -> LossDistribution:
        """These risks of a group of drivers, over its shocks (at level m of the factors, if given)."""
        key = ("g", tuple(mine))
        if m is None and key in self._sums:
            return self._sums[key]
        moved = [rid for rid in mine if m is not None and rid in self.loading]
        still = [rid for rid in mine if rid not in moved]
        levels = []
        for j in range(len(g.weights)):
            parts = [self._given(rid, j, comp, m) for rid in moved]
            if still:
                parts.append(self._still(g, still, j))
            levels.append(parts[0] if len(parts) == 1 else add_up(parts))
        out = mix(levels, g.weights)
        if m is None:
            self._sums[key] = out
        return out

    def _still(self, g: Group, still: List[str], j: int) -> LossDistribution:
        """The sum of risks of a group that the factors do not move, at its j-th shock level."""
        key = ("s", tuple(still), j)
        if key not in self._sums:
            self._sums[key] = self.at(still[0], j) if len(still) == 1 else add_up([self.at(rid, j) for rid in still])
        return self._sums[key]

    def _split(self, comp: Component, ids: set) -> Tuple[List[Tuple[Group, List[str]]], List[str], bool]:
        """A component's groups with risks among ids, its loose risks among them, and whether factors count."""
        groups = [(g, [rid for rid in g.ids if rid in ids]) for g in comp.groups]
        groups = [(g, mine) for g, mine in groups if mine]
        loose = [rid for rid in comp.loose if rid in ids]
        moved = sum(rid in self.loading for rid in ids & set(comp.ids))
        return groups, loose, moved >= 2   # the factors change nothing about one risk alone

    def _component(self, comp: Component, ids: set) -> List[LossDistribution]:
        """Independent annual losses that add up to the sum of these risks of a component."""
        groups, loose, together = self._split(comp, ids)
        if not together:
            return [self._of_group(g, mine) for g, mine in groups] + [self.plain(rid) for rid in loose]
        moved = [(g, mine) for g, mine in groups if any(rid in self.loading for rid in mine)]
        out = [self._of_group(g, mine) for g, mine in groups if (g, mine) not in moved]
        key = ("c", tuple(sorted(ids & set(comp.ids))))
        if key not in self._sums:
            levels = []
            for m in range(len(comp.weights)):
                parts = ([self._of_group(g, mine, comp, m) for g, mine in moved]
                         + [self._given(rid, None, comp, m) for rid in loose])
                levels.append(parts[0] if len(parts) == 1 else add_up(parts))
            self._sums[key] = mix(levels, comp.weights)
        return out + [self._sums[key]]

    def parts(self, ids: Iterable[str]) -> List[LossDistribution]:
        """Independent annual losses that add up to the sum of these risks."""
        ids = set(ids)
        out = [self.plain(rid) for rid in sorted(ids) if rid not in self.group_of and rid not in self.component_of]
        for g in self.groups:
            mine = [rid for rid in g.ids if rid in ids]
            if mine and mine[0] not in self.component_of:
                out.append(self._of_group(g, mine))
        for comp in self.components:
            if ids & set(comp.ids):
                out += self._component(comp, ids)
        return out

    def total(self, ids: Iterable[str]) -> LossDistribution:
        return add_up(self.parts(ids))

    def _tree(self, g: Group, mine: List[str], comp: Optional[Component] = None, m: Optional[int] = None) -> Tuple:
        def leaf(rid: str, j: int) -> Tuple:
            return ("leaf", rid, lambda: self._given(rid, j, comp, m))
        return ("mix", g.weights, [("sum", [leaf(rid, j) for rid in mine]) for j in range(len(g.weights))])

    def tail_contributions(self, ids: Iterable[str], level: float = 99) -> Dict[str, Any]:
        """TVaR at `level` of the sum of these risks, split over them (see euler.nested)."""
        from . import euler
        ids = set(ids)
        top: List[Tuple] = [("leaf", rid, self.plain(rid)) for rid in sorted(ids)
                            if rid not in self.group_of and rid not in self.component_of]
        for g in self.groups:
            mine = [rid for rid in g.ids if rid in ids]
            if mine and mine[0] not in self.component_of:
                top.append(self._tree(g, mine))
        for comp in self.components:
            if not ids & set(comp.ids):
                continue
            groups, loose, together = self._split(comp, ids)
            if not together:
                top += [self._tree(g, mine) for g, mine in groups] + [("leaf", rid, self.plain(rid)) for rid in loose]
                continue
            moved = [(g, mine) for g, mine in groups if any(rid in self.loading for rid in mine)]
            top += [self._tree(g, mine) for g, mine in groups if (g, mine) not in moved]

            def level_m(m: int, comp: Component = comp, moved: List = moved, loose: List[str] = loose) -> Tuple:
                return ("sum", [self._tree(g, mine, comp, m) for g, mine in moved]
                        + [("leaf", rid, (lambda rid=rid: self._given(rid, None, comp, m))) for rid in loose])
            top.append(("mix", comp.weights, [level_m(m) for m in range(len(comp.weights))]))
        return euler.nested(("sum", top), self.total(ids), level)

    def describe(self) -> List[Dict[str, Any]]:
        """For the report: each group of drivers, its risks and its number of shock levels."""
        return [{"drivers": g.drivers, "risk_count": len(g.ids), "points": len(g.weights)} for g in self.groups if g.drivers]

    def describe_failures(self) -> List[Dict[str, Any]]:
        """For the report: each failure of controls, its chance a year and how many risks it hits."""
        return [{"id": f[len(common_failure.PREFIX):], "chance": p,
                 "risk_count": sum(any(x["id"] == f for x in common_failure.links(self.risks[rid], True)) for rid in g.ids)}
                for g in self.groups for f, p in g.chances.items()]

    def _means(self, rid: str, comp: Component, m: int) -> np.ndarray:
        """The risk's expected annual loss at each shock level of its drivers (one if none), at factor level m."""
        g = self.group_of.get(rid)
        return np.array([self._given(rid, j, comp, m).mean for j in range(len(g.weights))] if g else
                        [self._given(rid, None, comp, m).mean])

    def loss_correlation(self, a: str, b: str) -> float:
        """The correlation of the two risks' annual losses (drivers and correlations included), as Monte Carlo's `achieved`."""
        va, vb = self.annual_loss(a).var, self.annual_loss(b).var
        if not va > 0 or not vb > 0:
            return 0.0
        ga, gb = self.group_of.get(a), self.group_of.get(b)
        comp = self.component_of.get(a)
        if comp is None or comp is not self.component_of.get(b):
            levels: List[Tuple[float, Optional[Component], Optional[int]]] = [(1.0, None, None)]
        else:
            levels = [(float(w), comp, m) for m, w in enumerate(comp.weights)]
        both = 0.0
        for w, c, m in levels:
            if c is None or m is None:
                ma = np.array([self.at(a, j).mean for j in range(len(ga.weights))] if ga else [self.plain(a).mean])
                mb = np.array([self.at(b, j).mean for j in range(len(gb.weights))] if gb else [self.plain(b).mean])
            else:
                ma, mb = self._means(a, c, m), self._means(b, c, m)
            if ga is not None and ga is gb:   # the same shocks of their drivers
                both += w * float(ga.weights @ (ma * mb))
            else:
                wa = ga.weights if ga is not None else np.ones(1)
                wb = gb.weights if gb is not None else np.ones(1)
                both += w * float(wa @ ma) * float(wb @ mb)
        mean_a, mean_b = self.annual_loss(a).mean, self.annual_loss(b).mean
        return (both - mean_a * mean_b) / math.sqrt(va * vb)

    def describe_correlations(self) -> List[Dict[str, Any]]:
        """For the report: each group of correlated risks, its common factors and their levels."""
        return [{"risk_count": sum(rid in self.loading for rid in c.ids), "factors": c.factors,
                 "points": len(c.weights)} for c in self.components]

    def copula_note(self) -> Optional[str]:
        """A sentence on the copula when it is not the plain Gaussian one (None otherwise)."""
        if self.copula.is_default or not self.components:
            return None
        return (f"The correlated risks are joined by a {self.copula.name()}; it is integrated over too "
                "(one more dimension per group of correlated risks).")
