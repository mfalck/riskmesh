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

Risks that depend on each other through drivers that vary, or correlations, are split the same way
when the dependence can be integrated out (nested(), see domain/conditional.py).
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


# A tree of annual losses for nested(): ("leaf", key, annual loss or a function giving it),
# ("sum", [independent parts]) or ("mix", weights, [parts]): with probability weights[j], parts[j].
Tree = Tuple[Any, ...]
SMALL = 64   # a sum with at most this many leaves keeps their transforms while it is split


def _leaves(node: Tree) -> int:
    return 1 if node[0] == "leaf" else sum(_leaves(c) for c in node[-1])


def _dist(node: Tree) -> LossDistribution:
    d = node[2]
    return d() if callable(d) else d


def nested(tree: Tree, total: LossDistribution, level: float = 99, points: int = POINTS) -> Dict[str, Any]:
    """
    As contributions(), for risks that depend on each other through common shocks that are
    integrated out (domain/conditional.py). `tree` is a sum of independent parts and mixtures
    over a shock's levels, each level again a sum (see Tree); `total` the exact total. Given the
    shocks above it, a risk is independent of everything beside it in the tree, and a mixture's
    shocks act only on the parts below it. So a risk's contribution is, for each path of shock
    levels down to it, the weight of the path times its expected loss in the tail (as in
    contributions(), with the transform of everything else given those shocks), all on one grid
    with the tail weight of the whole total. Losses are computed again when needed rather than
    kept, so the memory does not grow with the number of shock levels.
    """
    if not 0 < level < 100:
        raise ValueError("level must be between 0 and 100")
    q = level / 100
    lows: Dict[str, float] = {}

    def find_lows(node: Tree) -> None:
        if node[0] == "leaf":
            lows[node[1]] = min(lows.get(node[1], 0.0), float(_dist(node).x.min()))
        else:
            for c in node[-1]:
                find_lows(c)
    find_lows(tree)
    if not lows:
        raise ValueError("there is nothing to allocate")
    low = sum(lows.values())
    h = max(float(total.x[-1]) - low, 1e-9) / (points - 1)
    size, length = 2 * points, points + 1

    def placed(node: Tree) -> Tuple[np.ndarray, np.ndarray, float]:
        p, m, beyond = _on_grid(_dist(node), lows[node[1]], h, points)
        return np.fft.rfft(p, size), m, beyond

    def expand(node: Tree) -> Tuple[np.ndarray, Any]:
        """(transform, what is below it): for a leaf its placed loss, otherwise the children expanded."""
        if node[0] == "leaf":
            info = placed(node)
            return info[0], info
        below = [expand(c) for c in node[-1]]
        if node[0] == "sum":
            return np.prod([b[0] for b in below], axis=0), below
        mixed: np.ndarray = np.zeros(length, dtype=complex)
        for w, b in zip(node[1], below):
            mixed = mixed + float(w) * b[0]
        return mixed, below

    def transform(node: Tree) -> np.ndarray:
        if node[0] == "leaf":
            return placed(node)[0]
        if node[0] == "sum":
            out = np.ones(length, dtype=complex)
            for c in node[1]:
                out = out * transform(c)
            return out
        mixture: np.ndarray = np.zeros(length, dtype=complex)
        for w, c in zip(node[1], node[2]):
            mixture = mixture + float(w) * transform(c)
        return mixture

    weight = _tail_weight(transform(tree), size, points, q)
    out: Dict[str, Dict[str, float]] = {}

    def contribute(node: Tree, rest: np.ndarray, scale: float, known: Any = None) -> None:
        if node[0] == "leaf":
            _, m, beyond = known if known is not None else placed(node)
            g = np.fft.irfft(np.fft.rfft(m, size) * rest, size)[:points]
            c = out.setdefault(node[1], {"contribution": 0.0})
            c["contribution"] += scale * (float(np.dot(g, weight)) + beyond) / (1 - q)
            return
        if node[0] == "mix":
            for j, (w, c) in enumerate(zip(node[1], node[2])):
                contribute(c, rest, scale * float(w), known[j][1] if known is not None else None)
            return
        children = node[1]
        if known is None and _leaves(node) <= SMALL:
            known = expand(node)[1]
        spectra = [k[0] for k in known] if known is not None else [transform(c) for c in children]
        before, after = _products(spectra, length)
        for i, c in enumerate(children):
            contribute(c, rest * before[i] * after[i + 1], scale, known[i][1] if known is not None else None)

    contribute(tree, np.ones(length, dtype=complex), 1.0)
    return _finish(out, total, level)
