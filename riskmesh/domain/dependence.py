"""
Correlation between risks: bad years that tend to come together.

Meaning. A correlation between two risks is dependence on top of what their drivers already give.
It can never remove the dependence that a shared driver gives, and risks without a correlation
keep exactly what they had. With a coefficient of 0, the risks are as with their drivers alone.

Method. Each risk is first simulated on its own, with its drivers' yearly shocks, exactly as
without correlation. A correlated risk's annual losses are then reordered across the years, but
only among years in which its drivers are (almost) the same: the years are sorted by the risk's
own driver multiplier and cut into strata of at most STRATUM_YEARS years, in which the
multiplier differs by at most STRATUM_WIDTH (in its logarithm). Within each stratum the losses
are given to the years in the order of normal scores that have the target correlations (Iman &
Conover, 1982). So
* each risk keeps exactly its own annual losses, and so its expected loss and percentiles;
* each loss stays in a year with (almost) the same driver shock as the year it was simulated in,
  so the dependence that drivers give is kept, as are the risk's frequency and loss multipliers,
  which moved together in that year;
* within those years, the losses of correlated risks follow a Gaussian copula with the given
  correlations. This is the correlation of the risks' "own" bad luck, given their drivers.
A risk without a varying driver has a single stratum of all the years, which is the reordering
used before drivers came in: its result is unchanged.

How close. Within a stratum the multiplier differs by at most 2%, so the drivers' dependence is
kept almost exactly: with a coefficient of 0, the total of driven risks agrees with simulating the
drivers alone within the simulation's own uncertainty (see the tests). The price is that a
correlation can only act among the years of a stratum, and its copula is only as fine as the
number of years in it. With 100,000 years, as in a block of a closing, the strata of a driver
that varies by a factor 2.5 hold about 1,000 years, and P50-P99 of a correlated pair were within
0.2% of the exact figures. With 10,000 years they hold about 100, and the error was about 1%;
with 1,000 years several percent. A driver's extreme years are far apart, so there the strata
hold few years, sometimes one: in its most extreme years (about the worst 0.1-1%, depending on
how much it varies), a correlation adds less than its coefficient says. A risk with several drivers whose
effects on frequency and on loss differ is sorted by the multiplier of its expected loss. Its
expected loss then stays with the drivers, and so does its correlation with their other risks,
but the split between frequency and loss per event within a stratum can differ widely (with
frequency on one driver and loss on another, the frequency multiplier can differ by a factor of
10 or more). Then the shape of its loss given each driver alone is not kept, for example how
often a Bernoulli risk is capped at one event. A driver that moves frequency and loss per event
in opposite directions, so that the expected loss does not change, is sorted by its frequency.

Before closing-3 (and Monte Carlo before monte_carlo-3) all the years were reordered together.
That destroyed the dependence that a shared driver gives, even with a correlation of 0.01: the
percentiles of sums of such risks came out too low.

A coefficient is the correlation of what drives the two risks' own bad luck. The correlation of
the losses themselves (`achieved`, which also contains the drivers) differs: lower when a risk has
many loss-free years (all those zeros tie), higher when they share a driver.

Tail dependence (the copula, see Copula). The Gaussian copula above has no tail dependence: the
further out in the tail, the more two correlated risks' worst years come apart. Two options, both
on top of the same correlations, and neither changes a risk's own annual loss:
* the t-copula with `degrees_of_freedom` (nu): in each year the normal scores of a group of
  correlated risks (risks linked by correlations, directly or through others) are divided by one
  common sqrt(W / nu), W chi-squared with nu degrees of freedom. A year with a small W is bad for
  all of them together. The fewer the degrees of freedom, the stronger; as nu grows it becomes the
  Gaussian copula. Risks in different groups stay independent, as do risks without correlations.
* tail stress (0-1): in a share STRESSED_YEARS of the years (drawn for each group of correlated
  risks), the group's correlation matrix is moved that part of the way towards all ones:
  rho + s (1 - rho) for every two risks of the group, also those without a correlation of their
  own (0 within the group). That is a valid correlation matrix whatever s is. Both sets of years
  keep each risk's own losses (a mixture of copulas), so only how the bad years coincide changes;
  the worst years of the total come mostly from the stressed years. The average correlation over
  all years rises by STRESSED_YEARS * s * (1 - rho).
The Gaussian copula without stress is the default, and draws exactly as before.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from .errors import ValidationError

Pair = Tuple[str, str, float]

COPULAS = ("gaussian", "t")
DEFAULT_DEGREES_OF_FREEDOM = 4.0
LEAST_DEGREES_OF_FREEDOM = 2.0     # below 2 the t distribution has no variance
MOST_DEGREES_OF_FREEDOM = 100.0    # beyond this it is the Gaussian copula for every purpose here
STRESSED_YEARS = 0.10              # the share of years in which tail stress moves the correlations


@dataclass(frozen=True)
class Copula:
    """
    How correlated risks' bad years are joined (see the module): "gaussian" or "t" (with
    degrees_of_freedom), and tail_stress (0: none; 1: every correlation is 1 in the stressed years).
    """
    kind: str = "gaussian"
    degrees_of_freedom: Optional[float] = None
    tail_stress: float = 0.0

    @classmethod
    def make(cls, kind: Optional[str] = None, degrees_of_freedom: Optional[float] = None,
             tail_stress: Optional[float] = None) -> "Copula":
        """A checked copula (ValidationError if a value is outside what is allowed)."""
        kind = (kind or "gaussian").strip().lower()
        if kind in ("normal", "gauss"):
            kind = "gaussian"
        if kind in ("student-t", "student_t"):
            kind = "t"
        if kind not in COPULAS:
            raise ValidationError("copula must be 'gaussian' or 't'.")
        nu: Optional[float] = None
        if kind == "t":
            nu = float(degrees_of_freedom if degrees_of_freedom is not None else DEFAULT_DEGREES_OF_FREEDOM)
            if not LEAST_DEGREES_OF_FREEDOM <= nu <= MOST_DEGREES_OF_FREEDOM:
                raise ValidationError(f"degrees_of_freedom must be between {LEAST_DEGREES_OF_FREEDOM:g} and "
                                      f"{MOST_DEGREES_OF_FREEDOM:g}.")
        stress = float(tail_stress or 0.0)
        if not 0.0 <= stress <= 1.0:
            raise ValidationError("tail_stress must be between 0 and 1.")
        return cls(kind, nu, stress)

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "Copula":
        d = d or {}
        return cls.make(d.get("copula") or d.get("kind"), d.get("degrees_of_freedom"), d.get("tail_stress"))

    @property
    def is_default(self) -> bool:
        """The Gaussian copula without stress: the figures as before tail dependence came in."""
        return self.kind == "gaussian" and self.tail_stress == 0

    @property
    def t(self) -> bool:
        return self.kind == "t"

    @property
    def nu(self) -> Optional[float]:
        """The t-copula's degrees of freedom (None for the Gaussian copula)."""
        return float(self.degrees_of_freedom or DEFAULT_DEGREES_OF_FREEDOM) if self.t else None

    def as_dict(self) -> Dict[str, Any]:
        """For settings, fingerprints and reports."""
        return {"copula": self.kind, "degrees_of_freedom": self.degrees_of_freedom, "tail_stress": self.tail_stress,
                "stressed_years": STRESSED_YEARS if self.tail_stress else None}

    def name(self) -> str:
        """In words, for notes and the model card."""
        base = (f"t-copula with {self.degrees_of_freedom:g} degrees of freedom" if self.t else "Gaussian copula")
        if self.tail_stress:
            base += (f", correlations stressed {self.tail_stress:.0%} of the way towards 1 in "
                     f"{STRESSED_YEARS:.0%} of the years")
        return base

    def stressed(self, pairs: Sequence[Pair]) -> List[Pair]:
        """
        Every two risks of a group of correlated risks with their correlation in a stressed year
        (from the valid matrix of the given pairs, as the ordinary years use).
        """
        ids = sorted({rid for a, b, _ in pairs for rid in (a, b)})
        target, _ = correlation_matrix(ids, pairs)
        s = self.tail_stress
        out = []
        for g in groups_of(ids, pairs):
            for x, i in enumerate(g):
                for j in g[x + 1:]:
                    out.append((ids[i], ids[j], float(target[i, j]) + s * (1.0 - float(target[i, j]))))
        return out


GAUSSIAN = Copula()


def groups_of(ids: Sequence[str], pairs: Sequence[Pair]) -> List[List[int]]:
    """The positions in `ids` of each group of risks linked by the pairs (directly or through others)."""
    parent = list(range(len(ids)))
    pos = {rid: i for i, rid in enumerate(ids)}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b, _ in pairs:
        parent[find(pos[b])] = find(pos[a])
    out: Dict[int, List[int]] = {}
    for i in range(len(ids)):
        out.setdefault(find(i), []).append(i)
    return list(out.values())

STRATUM_YEARS = 1_000  # at most this many years in a stratum of (almost) the same driver multiplier
STRATUM_WIDTH = 0.02  # and at most this difference in the logarithm of the multiplier (2%)
FLAT = 1e-9           # a key that varies less than this is rounding noise: no varying driver


def correlation_matrix(ids: Sequence[str], pairs: Sequence[Pair]) -> Tuple[np.ndarray, bool]:
    """
    The target matrix for `ids` (identity where nothing is given). Pairwise
    estimates do not always fit together (A~B and B~C strongly, A~C strongly
    negative); then the nearest valid matrix is used and `adjusted` is True.
    """
    pos = {rid: i for i, rid in enumerate(ids)}
    c = np.eye(len(ids))
    for a, b, rho in pairs:
        c[pos[a], pos[b]] = c[pos[b], pos[a]] = rho
    values, vectors = np.linalg.eigh(c)
    if values.min() >= 1e-8:
        return c, False
    fixed = vectors @ np.diag(np.clip(values, 1e-6, None)) @ vectors.T
    d = np.sqrt(np.diag(fixed))
    fixed = fixed / np.outer(d, d)
    np.fill_diagonal(fixed, 1.0)
    return fixed, True


def strengthened(ids: Sequence[str], pairs: Sequence[Pair], share: float) -> List[Pair]:
    """
    Every pair of these risks moved `share` of the way from its correlation (0 when none is stated) to always having
    their bad years together. 0: as stated. The result fits together whenever the stated correlations do, because it
    is a weighted average of them and full correlation.
    """
    stated = {frozenset((a, b)): float(r) for a, b, r in pairs}
    ids = sorted(ids)
    if share <= 0:
        return list(pairs)
    out = []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            r = stated.get(frozenset((a, b)), 0.0)
            out.append((a, b, r + share * (1.0 - r)))
    return out


def strata(key: Optional[np.ndarray], n: int) -> Optional[np.ndarray]:
    """
    The stratum of each year: years with (almost) the same driver multiplier `key` are together.
    None: one stratum of all the years (no varying driver).
    """
    if key is None or not np.ptp(key) > FLAT:
        return None
    order = np.argsort(key, kind="stable")
    by_count = np.arange(n) // STRATUM_YEARS
    by_width = np.floor((key[order] - key[order[0]]) / STRATUM_WIDTH)
    start = np.concatenate([[False], (np.diff(by_count) != 0) | (np.diff(by_width) != 0)])
    out = np.empty(n, dtype=np.int64)
    out[order] = np.cumsum(start)
    return out


def _scores(target: np.ndarray, n: int, rng: np.random.Generator) -> np.ndarray:
    """n rows of normal scores whose correlation is exactly `target` (Iman & Conover)."""
    scores = stats.norm.ppf(np.arange(1, n + 1) / (n + 1))
    s = np.column_stack([rng.permutation(scores) for _ in range(len(target))])
    e = np.corrcoef(s, rowvar=False) if len(target) > 1 else np.eye(1)
    return s @ np.linalg.inv(np.linalg.cholesky(e)).T @ np.linalg.cholesky(target).T


def reorder(columns: Dict[str, np.ndarray], pairs: Sequence[Pair], rng: np.random.Generator,
            key_of: Optional[Callable[[str], Optional[np.ndarray]]] = None,
            copula: "Copula" = GAUSSIAN) -> Tuple[Dict[str, np.ndarray], bool]:
    """
    Permutations (one per correlated risk) that give the annual losses in `columns` the
    correlations of `pairs`, on top of their drivers, joined by `copula`. `key_of(risk id)` is the
    risk's yearly driver multiplier (None without a varying driver). Apply a risk's permutation to
    everything simulated for it (total and consequence parts alike).
    """
    ids = sorted({rid for a, b, _ in pairs for rid in (a, b)})
    if not ids:
        return {}, False
    target, adjusted = correlation_matrix(ids, pairs)
    n = len(columns[ids[0]])
    t = _scores(target, n, rng)
    if not copula.is_default:   # drawn after the Gaussian scores, so those are the same as without it
        groups = groups_of(ids, pairs)
        if copula.tail_stress:
            stressed, more = correlation_matrix(ids, copula.stressed(pairs))
            adjusted = adjusted or more
            ts = _scores(stressed, n, rng)
            for g in groups:
                years = np.flatnonzero(rng.random(n) < STRESSED_YEARS)
                for column in g:
                    t[years, column] = ts[years, column]
        if copula.t:
            nu = float(copula.nu or DEFAULT_DEGREES_OF_FREEDOM)
            for g in groups:
                t[:, g] /= np.sqrt(rng.chisquare(nu, n) / nu)[:, None]
    perms = {}
    for j, rid in enumerate(ids):
        group = strata(key_of(rid) if key_of else None, n)
        if group is None:  # as before drivers came in
            ranks = np.argsort(np.argsort(t[:, j], kind="stable"), kind="stable")
            perms[rid] = np.argsort(columns[rid], kind="stable")[ranks]
            continue
        # within each stratum, the k-th smallest loss goes to the year with the k-th smallest score
        perm = np.empty(n, dtype=np.int64)
        perm[np.lexsort((t[:, j], group))] = np.lexsort((columns[rid], group))
        perms[rid] = perm
    return perms, adjusted


def achieved(columns: Dict[str, np.ndarray], pairs: Sequence[Pair]) -> List[Dict[str, Any]]:
    """The correlation of the simulated annual losses for each pair (Pearson), drivers included."""
    out = []
    for a, b, rho in pairs:
        x, y = columns[a], columns[b]
        r = float(np.corrcoef(x, y)[0, 1]) if x.std() > 0 and y.std() > 0 else 0.0
        out.append({"risk_a_id": a, "risk_b_id": b, "coefficient": rho, "achieved": r})
    return out
