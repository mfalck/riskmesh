"""
When a KRI began to behave differently: a lasting change of level, and about when.

The CUSUM of the deviations from the mean is largest at the month where the level changed. Months resemble each other,
and then a CUSUM wanders far by itself, so how far is too far is found by simulating series without a change that
resemble each other as much as these do (an autoregression of order one, fitted beside the change). A KRI that rises
slowly also has a high CUSUM: a change is only said when a step describes the series better than a line does. So two rises
one after the other can pass for one long rise, and are then not named.

A KRI that wanders, where each month mostly starts from the last one, has no level, and no change is named for it.

Each part before and after a change is looked at again for more. When no single change is found, two at once are looked
for in the same way: something that lasted a while and went back. The month is an estimate, and is given with the range
of months that fit nearly as well.
"""

import math
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

LEAST = 24          # measurements
SIDE = 6            # on each side of a change
LEVEL = 0.01        # how often a series without a change may be said to have one, in one look
DRAWS = 999
WANDERS = 0.65       # months more alike than this: the KRI wanders, and has no level to change
LONGEST = 240       # measurements in which two changes at once are looked for
MOST = 3            # changes that are named


def _cusum(y: np.ndarray) -> np.ndarray:
    """For each possible change (rows of y are series) the squared CUSUM, scaled so every place counts the same."""
    n = y.shape[1]
    s = np.cumsum(y - y.mean(axis=1, keepdims=True), axis=1)[:, SIDE - 1:n - SIDE]
    k = np.arange(SIDE, n - SIDE + 1)
    return s ** 2 * n / (k * (n - k))


def _strongest(y: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """The strongest change of each row: (its share of all variation, where it is)."""
    c = _cusum(y)
    at = np.argmax(c, axis=1)
    total = np.maximum(((y - y.mean(axis=1, keepdims=True)) ** 2).sum(axis=1), 1e-300)
    return c[np.arange(len(c)), at] / total, at + SIDE


def _alike(rest: np.ndarray, more: int = 0) -> float:
    """How much a month resembles the one before (first autocorrelation), corrected for being too low in short series
    and after levels were fitted (`more`: for two changes whose places were chosen together)."""
    below = float(rest @ rest)
    r = float(rest[1:] @ rest[:-1]) / below if below > 0 else 0.0
    n = len(rest)
    return min(max((r * n + 3 + more) / (n - 6 - more), 0.0), 0.98)


def _finer(y: np.ndarray, k: int) -> np.ndarray:
    """
    The levels before and after k, with the strongest further change in one of them, if there is room. Months must not
    look alike because of a second change (down, and later up again), or it would hide the first.
    """
    best, out = 0.0, np.r_[np.full(k, y[:k].mean()), np.full(len(y) - k, y[k:].mean())]
    plain = out.copy()
    for a, b in ((0, k), (k, len(y))):
        if b - a >= 2 * SIDE:
            c = _cusum(y[None, a:b])[0]
            j = a + SIDE + int(np.argmax(c))
            if c.max() > best:
                best, out = float(c.max()), plain.copy()
                out[a:j], out[j:b] = y[a:j].mean(), y[j:b].mean()
    return out


def _without_change(n: int, r: float, seed: int) -> np.ndarray:
    """DRAWS series of n months without a change, each month resembling the one before by r."""
    noise = np.random.default_rng(seed).normal(size=(DRAWS, n))
    out = np.empty_like(noise)
    out[:, 0] = noise[:, 0] / math.sqrt(1 - r * r)
    for i in range(1, n):
        out[:, i] = r * out[:, i - 1] + noise[:, i]
    return out


def _pairs(y: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """For each row and each pair of changes at a and b, the share of the variation that the three levels explain."""
    n = y.shape[1]
    s = np.pad(np.cumsum(y - y.mean(axis=1, keepdims=True), axis=1), ((0, 0), (1, 0)))
    total = np.maximum(((y - y.mean(axis=1, keepdims=True)) ** 2).sum(axis=1, keepdims=True), 1e-300)
    return (s[:, a] ** 2 / a + (s[:, b] - s[:, a]) ** 2 / (b - a) + s[:, b] ** 2 / (n - b)) / total


def _two(y: np.ndarray, seed: int) -> List[Tuple[int, float, Tuple[int, int]]]:
    """
    Two changes that only show together: up, and later down again. Alone, each is hidden by the other.
    """
    n = len(y)
    if n < 3 * SIDE or n > LONGEST or float(np.ptp(y)) == 0:
        return []
    a, b = np.array([(i, j) for i in range(SIDE, n - 2 * SIDE + 1) for j in range(i + SIDE, n - SIDE + 1)]).T
    share = _pairs(y[None, :], a, b)[0]
    best = int(np.argmax(share))
    i, j = int(a[best]), int(b[best])
    rest = y - np.r_[np.full(i, y[:i].mean()), np.full(j - i, y[i:j].mean()), np.full(n - j, y[j:].mean())]
    left, whole = float(rest @ rest), float(((y - y.mean()) ** 2).sum())
    if left <= 1e-12 * whole:
        return [(i, 0.0, (i, i)), (j, 0.0, (j, j))]
    t = np.arange(n) - (n - 1) / 2
    line = y - y.mean() - t * float(t @ y) / float(t @ t)
    r = _alike(rest, 4)
    if r > WANDERS or n * math.log(float(line @ line) / left) < 4 * math.log(n):
        return []
    drawn = _without_change(n, r, seed)
    top = np.concatenate([_pairs(drawn[k:k + 100], a, b).max(axis=1) for k in range(0, DRAWS, 100)])
    chance = (1 + int(np.sum(top >= share[best]))) / (DRAWS + 1)
    if chance > LEVEL:
        return []
    near = share >= share[best] - 6.0 * left / (n - 5) * (1 + r) / (1 - r) / whole
    return [(i, chance, (int(a[near].min()), int(a[near].max()))), (j, chance, (int(b[near].min()), int(b[near].max())))]


def _one(y: np.ndarray, seed: int) -> Tuple[int, float, Tuple[int, int]] | None:
    n = len(y)
    if n < 2 * SIDE + 2 or float(np.ptp(y)) == 0:
        return None
    share, at = _strongest(y[None, :])
    k = int(at[0])
    step = np.r_[np.full(k, y[:k].mean()), np.full(n - k, y[k:].mean())]
    left = float(((y - step) ** 2).sum())
    if left <= 1e-12 * float(((y - y.mean()) ** 2).sum()):
        return k, 0.0, (k, k)
    t = np.arange(n) - (n - 1) / 2
    line = y - y.mean() - t * float(t @ y) / float(t @ t)
    # a line has one parameter less than a step, whose place is also chosen
    if n * math.log(float(line @ line) / left) < 2 * math.log(n):
        return None
    r = _alike(y - _finer(y, k))
    if r > WANDERS:
        return None
    chance = (1 + int(np.sum(_strongest(_without_change(n, r, seed))[0] >= share[0]))) / (DRAWS + 1)
    if chance > LEVEL:
        return None
    # the places that fit nearly as well, with the uncertainty that months alike each other leave
    c = _cusum(y[None, :])[0]
    noise_level = left / (n - 3) * (1 + r) / (1 - r)
    near = np.flatnonzero(c >= c.max() - 6.0 * noise_level) + SIDE
    return k, chance, (int(near[0]), int(near[-1]))


def changes(values: Sequence[float]) -> List[Dict[str, Any]]:
    """
    The lasting changes of level, in order of time: `at` (the first measurement at the new level), the range
    `earliest`-`latest`, the levels `before` and `after`, and `chance`: how often a series without one looks like that.
    """
    y = np.asarray(values, dtype=float)
    if len(y) < LEAST:
        return []
    found: List[Tuple[int, float, Tuple[int, int]]] = []
    parts = [(0, len(y))]
    while parts and len(found) < MOST:
        a, b = parts.pop(0)
        one = _one(y[a:b], seed=a + 1)
        if one:
            k, chance, (first, last) = one
            found.append((a + k, chance, (a + first, a + last)))
            parts += [(a, a + k), (a + k, b)]
        elif not found:
            found = [(a + k, chance, (a + first, a + last)) for k, chance, (first, last) in _two(y[a:b], seed=a + 1)]
    found.sort()
    edges = [0, *(f[0] for f in found), len(y)]
    return [{"at": k, "earliest": near[0], "latest": near[1], "chance": chance,
             "before": float(y[edges[i]:k].mean()), "after": float(y[k:edges[i + 2]].mean())}
            for i, (k, chance, near) in enumerate(found)]
