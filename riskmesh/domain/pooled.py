"""
Exact percentiles, and TVaR, of millions of simulated years that come in blocks, without
keeping all of them.

Definition. Pq is the smallest simulated loss x for which at least q of all the years together
have a loss of at most x: the value with rank ceil(q * years). It is always a simulated loss, and
never a value between two. The analytic engine uses the same definition on its distribution.

Memory. For each percentile, only the years in a narrow bracket around it are kept; those below
and above are counted (and, above P99, added up for TVaR). As blocks are added the bracket becomes
narrower, but stays wide enough for all ranks that can be asked for after the last block: their
distance from q is at most Z standard errors of the final number of years, plus the change that
more years can make, K standard errors (about 1 in 10^11 for each bracket). This is not trusted:
the rank of every value returned is known exactly, so if it is outside a bracket, PoolError is
raised. The result is never an approximation.

Uncertainty. The interval of a percentile goes from one simulated loss to another, chosen by
their ranks with the binomial distribution (the sign-test interval). Nothing is assumed about the
losses: with independent years it contains the true percentile with a probability of at least
LEVEL, also with atoms, at a jump and where the curve is flat. Next to a jump it simply reaches
across it. A percentile of 0 has the interval [0, 0] only when that many years really are 0.

Several looks. A closing looks at its figures after each stage, and stops when they are certain
enough. With a separate chance of 0.1% to miss at each of three looks, that would be up to 0.28% in
all at a jump. So the chance is divided by the number of stages (Bonferroni): all the
intervals of a figure, at all the looks, are right together with a probability of at least LEVEL.

Correlations. The step that correlates risks reorders the years of a block (see dependence.py), so
the years of a *sum* of correlated risks are not independent of each other. The share of years
below an amount can then vary more than the binomial distribution says: twice its variance for P50
with a correlation of -0.9 between two equal risks, and half with +0.9. The blocks are still
independent. So for such a sum (`dependent`), each amount is also tested with the shares of years
at or below it in the blocks (a t-test of their mean against q, inverted), and the interval is
the wider of the two. Shares of thousands of years are close to normally distributed whatever the
losses are, so this also holds at a jump; it is approximate, and checked in tests/test_pooled.py.
A limit that would be outside what was kept is given as unknown.
"""

import math
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from .errors import ConflictError

LEVEL = 0.999              # of the intervals of a figure, at all looks together
K = 7.0                    # see above
DEPENDENT = 2.5            # brackets are this much wider for sums of correlated risks


class PoolError(ConflictError):
    """A rank outside what was kept: the percentile is unknown (and is never guessed)."""


def rank_of(percent: int, years: int) -> int:
    """The rank (from 1) of a percentile: ceil(percent / 100 * years), without rounding errors."""
    return max(1, -(-percent * years // 100))


@lru_cache(maxsize=256)
def interval_ranks(percent: int, years: int, level: float) -> Tuple[int, int]:
    """
    Ranks r and s with P(value r <= the true percentile <= value s) >= level. r = 0 or
    s = years + 1 means that there are too few years for a limit on that side.
    """
    q, alpha = percent / 100, (1 - level) / 2
    return int(stats.binom.ppf(alpha, years, q)), int(stats.binom.ppf(1 - alpha, years, q)) + 1


def _compressed(values: np.ndarray, counts: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Equal neighbours of sorted values become one with their counts added."""
    first = np.ones(len(values), dtype=bool)
    first[1:] = values[1:] != values[:-1]
    if first.all():
        return values, counts
    at = np.flatnonzero(first)
    return values[at], np.add.reduceat(counts, at)


class _Part:
    """Kept years, sorted: those of one block, or of all blocks together."""

    def __init__(self) -> None:
        self.years = 0
        self.below = 0             # years below the bracket
        self.values: np.ndarray = np.zeros(0)
        self.counts: np.ndarray = np.zeros(0, dtype=np.int32)

    def at_most(self, amounts: np.ndarray) -> np.ndarray:
        """How many of the years are at most each amount (amounts in the bracket)."""
        upto = np.concatenate([[0], np.cumsum(self.counts)])
        return self.below + upto[np.searchsorted(self.values, amounts, side="right")]


class _Bracket:
    """The years around one percentile."""

    def __init__(self, percent: int, dependent: bool):
        self.percent = percent
        self.dependent = dependent                 # then the blocks are kept apart
        self.low, self.high = -math.inf, math.inf  # both included
        self.above = 0             # years above `high`, and their sum
        self.above_sum = 0.0
        self.parts: List[_Part] = []

    def add(self, values: np.ndarray, counts: np.ndarray, years: int) -> None:
        i = int(np.searchsorted(values, self.low, side="left"))
        j = int(np.searchsorted(values, self.high, side="right"))
        if self.dependent or not self.parts:
            self.parts.append(_Part())
        part = self.parts[-1]
        part.years += years
        part.below += int(counts[:i].sum())
        self.above += int(counts[j:].sum())
        self.above_sum += float(np.dot(values[j:], counts[j:]))
        both = np.concatenate([part.values, values[i:j]])
        order = np.argsort(both, kind="stable")
        part.values, part.counts = _compressed(both[order], np.concatenate([part.counts, counts[i:j]])[order])

    def together(self) -> _Part:
        if len(self.parts) == 1:
            return self.parts[0]
        out = _Part()
        out.years, out.below = sum(p.years for p in self.parts), sum(p.below for p in self.parts)
        both = np.concatenate([p.values for p in self.parts])
        order = np.argsort(both, kind="stable")
        out.values, out.counts = _compressed(both[order], np.concatenate([p.counts for p in self.parts])[order])
        return out

    def narrow(self, width: float) -> None:
        """Keeps only the ranks within `width` standard errors of the percentile."""
        all_ = self.together()
        q = self.percent / 100
        middle, half = q * all_.years, width * math.sqrt(q * (1 - q) * all_.years) + 4
        upto = all_.below + np.cumsum(all_.counts)  # the highest rank of each value
        i = int(np.searchsorted(upto, middle - half))
        j = int(np.searchsorted(upto, middle + half)) + 1
        if i >= len(all_.values):  # cannot happen with a correct bracket; the ranks asked for will say so
            return
        low = float(all_.values[i]) if i > 0 else self.low
        high = float(all_.values[j - 1]) if j < len(all_.values) else self.high
        for part in self.parts:
            a = int(np.searchsorted(part.values, low, side="left"))
            b = int(np.searchsorted(part.values, high, side="right"))
            part.below += int(part.counts[:a].sum())
            self.above += int(part.counts[b:].sum())
            self.above_sum += float(np.dot(part.values[b:], part.counts[b:]))
            # copies: a slice would keep all of the old array in memory
            part.values, part.counts = part.values[a:b].copy(), part.counts[a:b].copy()
        self.low, self.high = low, high

    def value(self, rank: int, all_: Optional[_Part] = None) -> float:
        all_ = all_ or self.together()
        upto = all_.below + np.cumsum(all_.counts)
        if not (len(upto) and all_.below < rank <= int(upto[-1])):
            raise PoolError(f"P{self.percent} cannot be calculated: rank {rank} is not among the years that were kept. "
                            "Nothing was stored. This is an error in the calculation; please report it.")
        return float(all_.values[int(np.searchsorted(upto, rank))])

    def over(self, value: float) -> Tuple[int, float]:
        """How many years are above a value in the bracket, and their sum."""
        number, total = self.above, self.above_sum
        for part in self.parts:
            i = int(np.searchsorted(part.values, value, side="right"))
            number += int(part.counts[i:].sum())
            total += float(np.dot(part.values[i:], part.counts[i:]))
        return number, total

    def by_blocks(self, level: float) -> Tuple[Optional[float], Optional[float]]:
        """
        The amounts whose shares of years in the blocks do not rule out that they are the
        percentile. None: there are too few blocks, or the limit may be outside the bracket.
        """
        n, q = len(self.parts), self.percent / 100
        if n < 2:
            return None, None
        amounts = self.together().values
        mean, square = np.zeros(len(amounts)), np.zeros(len(amounts))
        for part in self.parts:
            share = part.at_most(amounts) / part.years
            mean += share / n
            square += share * share / n
        error = np.sqrt(np.maximum(square - mean * mean, 0.0) / (n - 1))
        t = float(stats.t.ppf((1 + level) / 2, n - 1))
        # just below the bracket: only then is its first amount known to be the limit
        under = np.array([part.below / part.years for part in self.parts])
        first_is_limit = math.isinf(self.low) or under.mean() + t * under.std(ddof=1) / n ** 0.5 < q
        possible = np.flatnonzero(mean + t * error >= q)    # F may have reached q here
        missing = np.flatnonzero(mean - t * error < q)      # F may not have reached q here
        low = high = None
        if len(possible) and (possible[0] > 0 or first_is_limit):
            low = float(amounts[possible[0]])
        after = int(missing[-1]) + 1 if len(missing) else 0
        if after < len(amounts):
            high = float(amounts[after])
        elif math.isinf(self.high):  # the largest loss of all: F is 1 there
            high = float(amounts[-1])
        return low, high


def tail_mean(value: float, over: int, total: float, percent: int, years: int) -> float:
    """
    TVaR: the mean of the worst (100 - percent)% of the years, given their percentile and the
    number and sum of the years above it. The rest of the tail is at the percentile itself, so
    with an atom only the part of it that belongs to the tail is counted.
    """
    tail = (100 - percent) / 100 * years
    return (total + value * (tail - over)) / tail


def _wider(a: Optional[float], b: Optional[float], choose: Callable[[float, float], float]) -> Optional[float]:
    return None if a is None or b is None else choose(a, b)


class Pool:
    """
    All simulated years of one sum of risks. Add blocks of the same size; `stages` as in closing.py.
    `dependent`: the years of a block are not independent, because risks in the sum are correlated.
    """

    def __init__(self, percentiles: Sequence[int], stages: Sequence[int], dependent: bool = False):
        self.stages = tuple(stages)
        self.level = 1 - (1 - LEVEL) / len(self.stages)  # of the interval at each look
        self.dependent = dependent
        self.brackets = {p: _Bracket(p, dependent) for p in percentiles}
        self.blocks = 0
        self.years = 0

    def add(self, ordered: np.ndarray) -> None:
        """One block of years, sorted."""
        values, counts = _compressed(ordered, np.ones(len(ordered), dtype=np.int32))
        self.blocks += 1
        self.years += len(ordered)
        narrow = self.blocks <= 3 or self.blocks % 5 == 0 or self.blocks in self.stages
        for bracket in self.brackets.values():
            bracket.add(values, counts, len(ordered))
            if narrow:
                bracket.narrow(self._width())

    def _width(self) -> float:
        """In standard errors with the present number of years (see the top of the module)."""
        z = float(stats.norm.ppf((1 + self.level) / 2))
        if self.dependent:  # the limits come from a t-distribution
            z = max(z, float(stats.t.ppf((1 + self.level) / 2, max(min(self.stages) - 1, 4))))
        left = [self.blocks / stage for stage in self.stages if stage >= self.blocks] or [1.0]
        width = max(K * math.sqrt(1 - share) + z * math.sqrt(share) for share in left)
        return width * (DEPENDENT if self.dependent else 1.0)

    def percentile(self, percent: int) -> float:
        return self.brackets[percent].value(rank_of(percent, self.years))

    def interval(self, percent: int) -> Tuple[Optional[float], Optional[float]]:
        """The limits; None if one is unknown (e.g. because there are too few years)."""
        r, s = interval_ranks(percent, self.years, self.level)
        bracket = self.brackets[percent]
        together = bracket.together()
        low = bracket.value(r, together) if r >= 1 else None
        high = bracket.value(s, together) if s <= self.years else None
        if self.dependent:
            low2, high2 = bracket.by_blocks(self.level)
            low, high = _wider(low, low2, min), _wider(high, high2, max)
        return low, high

    def tvar(self, percent: int) -> float:
        value = self.percentile(percent)
        return tail_mean(value, *self.brackets[percent].over(value), percent, self.years)

    @property
    def kept(self) -> int:
        """How many values are kept (for tests)."""
        return sum(len(part.values) for b in self.brackets.values() for part in b.parts)


def block_tvar(ordered: np.ndarray, percent: int) -> float:
    """TVaR of one block of sorted years, with the same definition."""
    years = len(ordered)
    rank = rank_of(percent, years)
    value = float(ordered[rank - 1])
    return tail_mean(value, years - rank, float(ordered[rank:].sum()), percent, years)


def exact(ordered: np.ndarray, percentiles: Sequence[int]) -> Dict[int, float]:
    """The same percentiles of sorted years that are all at hand."""
    return {p: float(ordered[rank_of(p, len(ordered)) - 1]) for p in percentiles}


def t_limits(middle: float, per_block: List[float], level: float) -> Tuple[Optional[float], Optional[float]]:
    """
    An approximate interval for an average-like figure (TVaR) from its spread between the blocks.
    Unlike the others it assumes that the blocks are about normally distributed.
    """
    n = len(per_block)
    if n < 2:
        return None, None
    half = float(stats.t.ppf((1 + level) / 2, n - 1)) * float(np.std(per_block, ddof=1)) / n ** 0.5
    return middle - half, middle + half
