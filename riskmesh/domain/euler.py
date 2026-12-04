"""
Exact contributions to the tail: TVaR (expected shortfall) of a sum of independent risks split over
the risks (Euler allocation), without simulation.

A risk's contribution is its expected loss in the tail years, E[X_i | S in the tail], where the tail
is the worst (1 - q) of the years of the total S (the atom at VaR counted in part, so that the tail
has exactly that weight). Then the contributions add up to the total's TVaR. With independent risks:

    E[X_i w(S)] = sum over x of  x P(X_i = x) E[w(x + S_-i)]

where S_-i is the sum of the other risks and w the weight of a year in the tail (1 above VaR, a
part at VaR, 0 below). On one common grid this is a convolution of x P(X_i = x) with the
distribution of S_-i, so it is done with the fast Fourier transform. S_-i is the product of the
transforms of the other risks, taken from products of the risks before and after i (no division,
which would be unstable where a transform is near 0).

Each risk's distribution comes from the analytic engine (compound.py), so the losses per event and
their number are exact. The common grid adds a discretisation, which keeps each risk's mean; the
TVaR it gives is checked against the analytic engine's, and a difference larger than TOLERANCE
raises AccuracyError (Monte Carlo can then be used). Losses so rare that a risk's points leave them
out (`tail_mean`) are counted as in the tail.

Monte Carlo is only needed when risks are correlated, or drivers vary from year to year.
"""

from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

from .compound import AccuracyError, LossDistribution, add_up

POINTS = 2 ** 16      # points on the common grid (the transforms have twice as many, so nothing wraps)
TOLERANCE = 0.01      # the grid's TVaR is at most this far from the analytic engine's (as a share)


def _on_grid(d: LossDistribution, low: float, h: float, n: int) -> Tuple[np.ndarray, np.ndarray, float]:
    """
    The risk's probabilities and first moments (x P) on the grid low + k h, k < n, each point's mass
    split between its two neighbours so that the mean is kept. Mass beyond the grid is returned as
    its part of the mean (it is in the tail).
    """
    p, m = np.zeros(n), np.zeros(n)
    y = (d.x - low) / h
    inside = y <= n - 1
    beyond = float(np.dot(d.x[~inside], d.pmf[~inside]))
    y, x, mass = np.maximum(y[inside], 0.0), d.x[inside], d.pmf[inside]
    k = np.minimum(np.floor(y).astype(int), n - 2)
    upper = y - k
    for idx, share in ((k, 1.0 - upper), (k + 1, upper)):
        np.add.at(p, idx, mass * share)
        np.add.at(m, idx, mass * share * x)
    return p, m, beyond + d.tail_mean


def contributions(losses: Dict[str, LossDistribution], level: float = 99,
                  points: int = POINTS) -> Dict[str, Any]:
    """
    {"level", "var", "tvar", "contributions": {key: {"contribution": ...}}} for independent annual
    losses, in the same form as risk_model.tail_contributions (without standard errors: nothing is
    sampled). The contributions add up to tvar, which is the analytic engine's.
    """
    if not 0 < level < 100:
        raise ValueError("level must be between 0 and 100")
    if not losses:
        raise ValueError("there is nothing to allocate")
    q = level / 100
    keys: Sequence[str] = list(losses)
    total = add_up([losses[k] for k in keys])
    lows = {k: float(min(losses[k].x.min(), 0.0)) for k in keys}
    low = sum(lows.values())
    h = max(float(total.x[-1]) - low, 1e-9) / (points - 1)
    size = 2 * points

    grids: Dict[str, np.ndarray] = {}
    spectra: List[np.ndarray] = []
    outside: Dict[str, float] = {}
    for k in keys:
        p, m, beyond = _on_grid(losses[k], lows[k], h, points)
        grids[k] = m
        outside[k] = beyond
        spectra.append(np.fft.rfft(p, size))
    # products of the transforms of the risks before and after each risk
    _, after = _products(spectra, size // 2 + 1)

    weight = _tail_weight(after[0], size, points, q)

    out: Dict[str, Dict[str, float]] = {}
    before: np.ndarray = np.ones(size // 2 + 1, dtype=complex)
    for i, k in enumerate(keys):
        others = before * after[i + 1]
        g = np.fft.irfft(np.fft.rfft(grids[k], size) * others, size)[:points]
        out[k] = {"contribution": (float(np.dot(g, weight)) + outside[k]) / (1.0 - q)}
        before = before * spectra[i]
    return _finish(out, total, level)


def _tail_weight(spectrum: np.ndarray, size: int, points: int, q: float) -> np.ndarray:
    """The weight of each grid point in the tail of the total with this transform (see the module)."""
    total_grid = np.clip(np.fft.irfft(spectrum, size)[:points], 0.0, None)
    cdf = np.cumsum(total_grid)
    at = min(int(np.searchsorted(cdf, q - 1e-12)), points - 1)   # VaR on the grid
    above = max(float(cdf[-1] - cdf[at]), 0.0)
    part = (max(1.0 - q - above, 0.0) / total_grid[at]) if total_grid[at] > 0 else 0.0
    weight = np.zeros(points)
    weight[at + 1:] = 1.0
    weight[at] = min(part, 1.0)
    return weight


def _finish(out: Dict[str, Dict[str, float]], total: LossDistribution, level: float) -> Dict[str, Any]:
    """Checks the grid's TVaR against the exact one and shares out the small difference."""
    q = level / 100
    exact_tvar = total.tvar(q)
    grid_tvar = sum(c["contribution"] for c in out.values())
    if exact_tvar > 0 and abs(grid_tvar - exact_tvar) > TOLERANCE * exact_tvar:
        raise AccuracyError(f"the contributions to TVaR {level:g}% could not be calculated accurately "
                            f"({grid_tvar:,.0f} against {exact_tvar:,.0f})")
    if grid_tvar > 0:  # the small difference of the grid, shared out so that they add up to the TVaR
        for c in out.values():
            c["contribution"] *= exact_tvar / grid_tvar
    return {"level": level, "var": total.quantile(q), "tvar": exact_tvar, "contributions": out}


def _products(spectra: Sequence[np.ndarray], length: int) -> Tuple[List[np.ndarray], List[np.ndarray]]:
    """before[i]: the product of the transforms before i; after[i]: of those from i on."""
    before = [np.ones(length, dtype=complex)]
    for s in spectra:
        before.append(before[-1] * s)
    after = [np.ones(length, dtype=complex)]
    for s in reversed(spectra):
        after.append(after[-1] * s)
    after.reverse()
    return before, after


def with_drivers(independent: Dict[str, LossDistribution],
                 groups: Sequence[Tuple[Any, Sequence[Dict[str, LossDistribution]]]],
                 total: LossDistribution, level: float = 99, points: int = POINTS) -> Dict[str, Any]:
    """
    As contributions(), for risks that share drivers that vary (domain/conditional.py): `groups`
    are (weights, [{risk: annual loss at that shock level}]) per group of drivers, `total` the
    exact total. Given its group's shocks, a risk is independent of the rest of its group, and
    the other groups and risks are independent of it anyway; so its contribution is the weighted
    sum over its group's shock levels of contributions as above, all on one grid, with the tail
    weight of the whole total.
    """
    if not 0 < level < 100:
        raise ValueError("level must be between 0 and 100")
    q = level / 100
    lows = {k: float(min(d.x.min(), 0.0)) for k, d in independent.items()}
    for _, nodes in groups:
        for k in nodes[0]:
            lows[k] = float(min(min(node[k].x.min() for node in nodes), 0.0))
    if not lows:
        raise ValueError("there is nothing to allocate")
    low = sum(lows.values())
    h = max(float(total.x[-1]) - low, 1e-9) / (points - 1)
    size, length = 2 * points, points + 1

    def placed(k: str, d: LossDistribution) -> Tuple[np.ndarray, np.ndarray, float]:
        p, m, beyond = _on_grid(d, lows[k], h, points)
        return np.fft.rfft(p, size), m, beyond

    alone = {k: placed(k, d) for k, d in independent.items()}
    nodes_placed = []
    components = [spectrum for spectrum, _, _ in alone.values()]
    for weights, nodes in groups:
        here = [(float(w), {k: placed(k, d) for k, d in node.items()}) for w, node in zip(weights, nodes)]
        mixture = np.zeros(length, dtype=complex)
        for w, node in here:
            mixture += w * np.prod([spectrum for spectrum, _, _ in node.values()], axis=0)
        nodes_placed.append(here)
        components.append(mixture)
    before, after = _products(components, length)
    weight = _tail_weight(after[0], size, points, q)

    def tail_part(m: np.ndarray, others: np.ndarray, beyond: float) -> float:
        return (float(np.dot(np.fft.irfft(np.fft.rfft(m, size) * others, size)[:points], weight)) + beyond) / (1 - q)

    out: Dict[str, Dict[str, float]] = {}
    for i, (k, (_, m, beyond)) in enumerate(alone.items()):
        out[k] = {"contribution": tail_part(m, before[i] * after[i + 1], beyond)}
    for gi, here in enumerate(nodes_placed):
        c = len(alone) + gi
        rest = before[c] * after[c + 1]
        for w, node in here:
            keys = list(node)
            b, a = _products([node[k][0] for k in keys], length)
            for j, k in enumerate(keys):
                _, m, beyond = node[k]
                out.setdefault(k, {"contribution": 0.0})["contribution"] += w * tail_part(m, rest * b[j] * a[j + 1], beyond)
    return _finish(out, total, level)
