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
"""

import math
from typing import Any, Dict, Iterable, List, Sequence, Tuple

import numpy as np
from numpy.polynomial.hermite_e import hermegauss

from . import analytic
from .compound import AccuracyError, LossDistribution, _merge, add_up
from .decisions import scale_frequency

VERSION = "conditional-1"        # bump when results change, so stored runs are not reused
STEPS = (6, 8, 12, 16, 24, 32)   # points per driver tried, fewest first
MOST_POINTS = 300                # points (combinations of shock levels) for a group of drivers; more: simulate
TOLERANCE = 1e-4                 # the quadrature's moments are this close to the exact ones (share)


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


def _nodes(k: int, per_driver: int) -> Tuple[np.ndarray, np.ndarray]:
    """Shock levels (rows of k standard normals) and their weights (sum 1)."""
    z, w = hermegauss(per_driver)
    w = w / w.sum()
    grids = np.meshgrid(*([z] * k), indexing="ij")
    weights = np.meshgrid(*([w] * k), indexing="ij")
    return (np.stack([g.ravel() for g in grids], axis=1),
            np.prod(np.stack([g.ravel() for g in weights], axis=1), axis=1))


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


class Group:
    """Drivers that act together, their risks, and the shock levels with their weights."""

    def __init__(self, drivers: List[str], ids: List[str], shocks: np.ndarray, weights: np.ndarray):
        self.drivers, self.ids, self.shocks, self.weights = drivers, ids, shocks, weights
        self.column = {d: j for j, d in enumerate(drivers)}


class Joint:
    """
    The annual losses of risks whose drivers vary from year to year, for any set of them: each
    risk's own, and sums. Risks without varying drivers are independent of everything; the risks
    of one group of drivers are independent given the shocks (see the module).
    """

    def __init__(self, risks: Dict[str, Dict[str, Any]], residual: bool = True):
        self.risks, self.residual = risks, residual
        self.groups: List[Group] = []
        for drivers, ids in driver_groups(risks):
            n = points_for(len(drivers), *_exposure(risks, ids, drivers, residual))
            self.groups.append(Group(drivers, ids, *_nodes(len(drivers), n)))
        self.group_of = {rid: g for g in self.groups for rid in g.ids}
        self._at: Dict[Tuple[str, int], LossDistribution] = {}
        self._sums: Dict[Tuple[str, ...], LossDistribution] = {}   # a group's risks in a set, over the shocks

    def at(self, rid: str, j: int) -> LossDistribution:
        """The risk's annual loss at the j-th shock level of its group."""
        if (rid, j) not in self._at:
            g = self.group_of[rid]
            kf, ki = _multipliers(self.risks[rid], g.column, g.shocks[j])
            self._at[(rid, j)] = _one(self.risks[rid], self.residual, kf, ki)
        return self._at[(rid, j)]

    def annual_loss(self, rid: str) -> LossDistribution:
        """One risk's annual loss over all years (its drivers' variation included)."""
        if rid not in self.group_of:
            return _one(self.risks[rid], self.residual, 1.0, 1.0)
        return self._of_group(self.group_of[rid], [rid])

    def _of_group(self, g: Group, mine: List[str]) -> LossDistribution:
        key = tuple(mine)
        if key not in self._sums:
            n = len(g.weights)
            self._sums[key] = mix([self.at(mine[0], j) if len(mine) == 1 else
                                   add_up([self.at(rid, j) for rid in mine]) for j in range(n)], g.weights)
        return self._sums[key]

    def parts(self, ids: Iterable[str]) -> List[LossDistribution]:
        """Independent annual losses that add up to the sum of these risks."""
        ids = set(ids)
        out = [_one(self.risks[rid], self.residual, 1.0, 1.0) for rid in sorted(ids) if rid not in self.group_of]
        for g in self.groups:
            mine = [rid for rid in g.ids if rid in ids]
            if mine:
                out.append(self._of_group(g, mine))
        return out

    def total(self, ids: Iterable[str]) -> LossDistribution:
        return add_up(self.parts(ids))

    def tail_contributions(self, ids: Iterable[str], level: float = 99) -> Dict[str, Any]:
        """TVaR at `level` of the sum of these risks, split over them (see euler.with_drivers)."""
        from . import euler
        ids = set(ids)
        independent = {rid: _one(self.risks[rid], self.residual, 1.0, 1.0)
                       for rid in sorted(ids) if rid not in self.group_of}
        groups = []
        for g in self.groups:
            mine = [rid for rid in g.ids if rid in ids]
            if mine:
                groups.append((g.weights, [{rid: self.at(rid, j) for rid in mine} for j in range(len(g.weights))]))
        return euler.with_drivers(independent, groups, self.total(ids), level)

    def describe(self) -> List[Dict[str, Any]]:
        """For the report: each group of drivers, its risks and its number of shock levels."""
        return [{"drivers": g.drivers, "risk_count": len(g.ids), "points": len(g.weights)} for g in self.groups]
