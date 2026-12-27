"""
Decision trees for small tables of numbers: a random forest, gradient boosting and an isolation forest.

Written here on numpy, and not taken from a machine learning package: the tables are a few hundred rows at most, and
a package would be one more to install and keep safe. The methods are the ordinary ones:

- Random forest (Breiman 2001): the average of trees that each see a random draw of the rows and, at every split, a
  random part of the columns.
- Gradient boosting (Friedman 2001) for squared error: small trees one after another, each fitted to what those
  before it got wrong, and each counted only in part.
- Isolation forest (Liu, Ting & Zhou 2008): how few random cuts it takes to set a row apart from the others. The
  score is 2 to the power of -(average cuts / what is usual); near 1 is easily set apart, 0.5 is ordinary.

Everything is drawn with a seed, so the same data gives the same answer.
"""

from typing import Any, List, Optional, Tuple

import numpy as np

Node = Tuple[Any, ...]   # (value,) for a leaf, else (column, cut, left, right)


def _grow(x: np.ndarray, y: np.ndarray, depth: int, leaf: int, columns: int, rng: np.random.Generator) -> Node:
    n = len(y)
    if depth == 0 or n < 2 * leaf or np.ptp(y) < 1e-12:
        return (float(y.mean()),)
    chosen = np.sort(rng.permutation(x.shape[1])[:columns])
    part = x[:, chosen]
    order = np.argsort(part, axis=0, kind="stable")
    values, answers = np.take_along_axis(part, order, axis=0), y[order]
    left = np.cumsum(answers, axis=0)[:-1]
    count = np.arange(1, n)[:, None]
    # the more the two sides' means differ, the more a cut explains
    gain = left ** 2 / count + (y.sum() - left) ** 2 / (n - count)
    allowed = (values[1:] > values[:-1]) & (count >= leaf) & (n - count >= leaf)
    if not allowed.any():
        return (float(y.mean()),)
    row, col = np.unravel_index(int(np.argmax(np.where(allowed, gain, -np.inf))), gain.shape)
    cut = float((values[row, col] + values[row + 1, col]) / 2)
    below = part[:, col] <= cut
    if not below.any() or below.all():   # two values so close that the middle is one of them
        return (float(y.mean()),)
    return (int(chosen[col]), cut, _grow(x[below], y[below], depth - 1, leaf, columns, rng),
            _grow(x[~below], y[~below], depth - 1, leaf, columns, rng))


def _answer(node: Node, row: np.ndarray) -> float:
    while len(node) > 1:
        node = node[2] if row[node[0]] <= node[1] else node[3]
    return float(node[0])


class Forest:
    """A random forest for a number."""

    def __init__(self, x: np.ndarray, y: np.ndarray, trees: int = 50, depth: int = 4, leaf: int = 4, seed: int = 42):
        rng = np.random.default_rng(seed)
        columns = max(1, round(x.shape[1] / 2))
        self.trees: List[Node] = []
        for _ in range(trees):
            rows = rng.integers(0, len(y), len(y))
            self.trees.append(_grow(x[rows], y[rows], depth, leaf, columns, rng))

    def predict(self, row: np.ndarray) -> float:
        return sum(_answer(t, row) for t in self.trees) / len(self.trees)


class Boosting:
    """Gradient boosting for a number: many small trees, each correcting the ones before."""

    def __init__(self, x: np.ndarray, y: np.ndarray, trees: int = 60, depth: int = 2, leaf: int = 4,
                 rate: float = 0.08, seed: int = 42):
        rng = np.random.default_rng(seed)
        self.start, self.rate = float(y.mean()), rate
        self.trees: List[Node] = []
        left = y - self.start
        for _ in range(trees):
            rows = rng.permutation(len(y))[:max(2 * leaf, round(0.7 * len(y)))]
            tree = _grow(x[rows], left[rows], depth, leaf, x.shape[1], rng)
            left = left - rate * np.array([_answer(tree, r) for r in x])
            self.trees.append(tree)

    def predict(self, row: np.ndarray) -> float:
        return self.start + self.rate * sum(_answer(t, row) for t in self.trees)


def _usual_cuts(n: int) -> float:
    """The cuts it takes on average to set a row apart from n ordinary ones."""
    return 0.0 if n < 2 else 1.0 if n == 2 else 2.0 * (np.log(n - 1) + 0.5772156649) - 2.0 * (n - 1) / n


def isolation_scores(x: np.ndarray, trees: int = 200, seed: int = 42, sample: Optional[int] = None) -> np.ndarray:
    """How easily each row is set apart from the others by random cuts, 0 to 1 (0.5: as an ordinary row)."""
    rng = np.random.default_rng(seed)
    n = len(x)
    size = min(sample or 256, n)
    deepest = int(np.ceil(np.log2(max(size, 2))))
    total = np.zeros(n)

    def walk(inside: np.ndarray, rows: np.ndarray, cuts: int) -> None:
        """Cuts the drawn rows `inside` at random, and counts for all `rows` how many cuts they pass."""
        if len(rows) == 0:
            return
        spread = np.ptp(x[inside], axis=0) if len(inside) else np.zeros(x.shape[1])
        usable = np.nonzero(spread > 0)[0]
        if cuts >= deepest or len(inside) <= 1 or len(usable) == 0:
            total[rows] += cuts + _usual_cuts(len(inside))
            return
        c = int(usable[rng.integers(len(usable))])
        cut = rng.uniform(x[inside, c].min(), x[inside, c].max())
        a, b = x[inside, c] <= cut, x[rows, c] <= cut
        walk(inside[a], rows[b], cuts + 1)
        walk(inside[~a], rows[~b], cuts + 1)
    for _ in range(trees):
        walk(rng.permutation(n)[:size], np.arange(n), 0)
    return np.asarray(2.0 ** (-total / trees / max(_usual_cuts(size), 1e-9)))
