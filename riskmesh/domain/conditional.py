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
"""

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from numpy.polynomial.hermite_e import hermegauss
from scipy import integrate
from scipy.special import ndtr, ndtri

from . import analytic
from .compound import YEAR_EPS, AccuracyError, LossDistribution, _merge, add_up
from .decisions import scale_frequency

VERSION = "conditional-2"        # bump when results change, so stored runs are not reused
STEPS = (6, 8, 12, 16, 24, 32)   # points per driver tried, fewest first
MOST_POINTS = 300                # points (combinations of shock levels) for a group of drivers; more: simulate
TOLERANCE = 1e-4                 # the quadrature's moments are this close to the exact ones (share)
FACTOR_TOLERANCE = 0.005         # the factors' correlations are at most this far from the given ones
MOST_FACTORS = 3                 # common factors for a group of correlated risks; more: simulate
MOST_SHARE = 0.95                # at most this share of a risk's own bad luck is common (|b|^2)
PROBABILITY_TOLERANCE = 0.01     # a risk's tail probabilities from the quadrature (share)
JOINT_TOLERANCE = 0.02           # two risks in their tails together (share)
ALONE_LEVELS = (0.9, 0.99, 0.999)
JOINT_LEVELS = (0.9, 0.99)
RARE = 1e-7                      # levels of the factors less likely than this are left out (see _factor_grid)

Pair = Tuple[str, str, float]


def varying_links(risk: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The risk's links to drivers that vary from year to year and move it."""
    return [link for link in risk.get("drivers") or []
            if float(link.get("sigma") or 0) > 0 and (link.get("f") or link.get("i"))]


def driver_groups(risks: Dict[str, Dict[str, Any]]) -> List[Tuple[List[str], List[str]]]:
    """[(driver ids, risk ids)]: the drivers that act together (through a risk), and their risks."""
    parent: Dict[str, str] = {}

    def find(d: str) -> str:
        while parent[d] != d:
            parent[d] = parent[parent[d]]
            d = parent[d]
        return d
    for risk in risks.values():
        ids = [link["id"] for link in varying_links(risk)]
        for d in ids:
            parent.setdefault(d, d)
        for d in ids[1:]:
            parent[find(d)] = find(ids[0])
    groups: Dict[str, Tuple[List[str], List[str]]] = {}
    for d in sorted(parent):
        groups.setdefault(find(d), ([], []))[0].append(d)
    for rid in sorted(risks):
        ids = [link["id"] for link in varying_links(risks[rid])]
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


def _exposure(risks: Dict[str, Dict[str, Any]], ids: List[str], drivers: List[str], residual: bool
              ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    For the check: each risk's expected annual loss m, and its expected loss given the shocks as
    m exp(a.z - c) (frequency times loss multiplier), as rows a and numbers c.
    """
    column = {d: j for j, d in enumerate(drivers)}
    m, a, c = np.zeros(len(ids)), np.zeros((len(ids), len(drivers))), np.zeros(len(ids))
    for r, rid in enumerate(ids):
        m[r] = analytic.annual_loss(analytic._specs(risks[rid], residual)).mean
        for link in varying_links(risks[rid]):
            af = float(link.get("f") or 0.0) * float(link["sigma"])
            ai = float(link.get("i") or 0.0) * float(link["sigma"])
            a[r, column[link["id"]]] += af + ai
            c[r] += af * af / 2 + ai * ai / 2 + af * ai
    return m, a, c


def _moments_agree(m: np.ndarray, a: np.ndarray, c: np.ndarray, shocks: np.ndarray, weights: np.ndarray) -> bool:
    """
    Whether the quadrature integrates the group's expected loss given the shocks, M(z), and its
    square and cube exactly enough: E[M^k] has a closed form, as the shocks are normal.
    """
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


def points_for(k: int, m: np.ndarray, a: np.ndarray, c: np.ndarray) -> int:
    """The fewest points per driver whose quadrature is exact enough (AccuracyError if none is)."""
    for n in STEPS:
        if n ** k > MOST_POINTS:
            break
        if _moments_agree(m, a, c, *_nodes(k, n)):
            return n
    raise AccuracyError(f"{k} drivers act together through their risks, with too strong an effect to "
                        "calculate without simulation")


def _multipliers(risk: Dict[str, Any], column: Dict[str, int], z: np.ndarray) -> Tuple[float, float]:
    """The risk's multipliers on frequency and loss at these shocks (as risk_model.driver_multipliers)."""
    log_f = log_i = 0.0
    for link in varying_links(risk):
        af = float(link.get("f") or 0.0) * float(link["sigma"])
        ai = float(link.get("i") or 0.0) * float(link["sigma"])
        s = float(z[column[link["id"]]])
        log_f += af * s - af * af / 2
        log_i += ai * s - ai * ai / 2 - af * ai
    return math.exp(log_f), math.exp(log_i)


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


def given(d: LossDistribution, shift: float, own: float) -> LossDistribution:
    """
    The annual loss given the common factors: its rank among the years moved by `shift` (in normal
    scores, with `own` the spread of the risk's own part), as the Gaussian copula of Monte Carlo.
    """
    c = np.clip(d.cdf, 0.0, 1.0)
    cdf = ndtr((ndtri(c) - shift) / own)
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


# ---------------------------------------------------------------------------------------------
# The joint annual losses
# ---------------------------------------------------------------------------------------------

class Group:
    """Drivers that act together, their risks, and the shock levels with their weights."""

    def __init__(self, drivers: List[str], ids: List[str], shocks: np.ndarray, weights: np.ndarray):
        self.drivers, self.ids, self.shocks, self.weights = drivers, ids, shocks, weights
        self.column = {d: j for j, d in enumerate(drivers)}


class Component:
    """
    Risks that depend on each other through correlations (and the drivers of those risks): their
    groups of drivers, their correlated risks without drivers (`loose`), each correlated risk's
    loadings on the common factors, and the factors' levels with their weights.
    """

    def __init__(self, ids: List[str], groups: List[Group], loose: List[str], factors: int,
                 shocks: np.ndarray, weights: np.ndarray):
        self.ids, self.groups, self.loose, self.factors = ids, groups, loose, factors
        self.shocks, self.weights = shocks, weights


class Joint:
    """
    The annual losses of risks that depend on each other through drivers that vary from year to
    year, and correlations, for any set of them: each risk's own, and sums. Risks without either
    are independent of everything; the risks of a group of drivers are independent given its
    shocks, and correlated risks given the common factors (see the module).
    """

    def __init__(self, risks: Dict[str, Dict[str, Any]], residual: bool = True,
                 correlations: Iterable[Pair] = ()):
        self.risks, self.residual = risks, residual
        self.pairs = [(a, b, float(r)) for a, b, r in correlations or ()
                      if a in risks and b in risks and a != b and float(r) != 0]
        self.groups: List[Group] = []
        for drivers, ids in driver_groups(risks):
            n = points_for(len(drivers), *_exposure(risks, ids, drivers, residual))
            self.groups.append(Group(drivers, ids, *_nodes(len(drivers), n)))
        self.group_of = {rid: g for g in self.groups for rid in g.ids}
        self.components: List[Component] = []
        self.loading: Dict[str, np.ndarray] = {}
        self.adjusted = False   # the pairs did not fit together: the nearest valid correlations are used
        self._factors()
        self.component_of = {rid: c for c in self.components for rid in c.ids}
        self._at: Dict[Tuple[str, int], LossDistribution] = {}
        self._plain: Dict[str, LossDistribution] = {}
        self._sums: Dict[Tuple[Any, ...], LossDistribution] = {}   # sums over the shocks, by their risks

    def _factors(self) -> None:
        """The correlated risks' components, loadings and factor levels."""
        from .dependence import correlation_matrix
        groups_of_pairs = correlation_groups(self.pairs)
        self.adjusted = any(correlation_matrix(ids, pairs)[1] for ids, pairs in groups_of_pairs)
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
            kf, ki = _multipliers(self.risks[rid], g.column, g.shocks[j])
            self._at[(rid, j)] = _one(self.risks[rid], self.residual, kf, ki)
        return self._at[(rid, j)]

    def _given(self, rid: str, j: Optional[int], comp: Optional[Component], m: Optional[int]) -> LossDistribution:
        """The risk's annual loss at shock level j of its drivers and level m of the common factors."""
        d = self.at(rid, j) if j is not None else self.plain(rid)
        if comp is None or m is None or rid not in self.loading:
            return d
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
        return [{"drivers": g.drivers, "risk_count": len(g.ids), "points": len(g.weights)} for g in self.groups]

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
