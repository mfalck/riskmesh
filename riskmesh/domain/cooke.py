"""
Cooke's classical model for structured expert judgement (Cooke 1991; Cooke & Goossens 2008).

Each expert gives a 5%, 50% and 95% value for questions with a known answer, and for those that matter. An expert's
weight is the calibration (how likely the answers are to fall as they did among the values given, if the expert were
right about the uncertainty) times the information (how much narrower the ranges are than knowing nothing), and 0 below a
cut-off that is chosen so that the combined expert does best. Narrow ranges only help an expert whose ranges hold.
"""

from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
from scipy.stats import chi2

QUANTILES = (0.05, 0.5, 0.95)
SHARES = np.array([0.05, 0.45, 0.45, 0.05])     # what should fall below, between and above the three values
OVERSHOOT = 0.10     # the range that counts is this much wider than what the experts and the answers span
NEEDS = 10           # questions with a known answer (Cooke's own recommendation)
MAX_EXPERTS, MAX_QUESTIONS = 30, 60
Curve = Tuple[np.ndarray, np.ndarray]


def calibration(places: np.ndarray) -> float:
    """places: per question the interval (0 to 3) the answer fell in. The p-value of Cooke's test."""
    n = len(places)
    found = np.bincount(places, minlength=4) / n
    seen = found > 0
    return float(chi2.sf(2 * n * float((found[seen] * np.log(found[seen] / SHARES[seen])).sum()), 3))


def _places(values: np.ndarray, answers: np.ndarray) -> np.ndarray:
    """values: (questions, 3). An answer equal to a value counts as below it."""
    return np.asarray((answers[:, None] > values).sum(axis=1))


def _information(values: np.ndarray, low: np.ndarray, high: np.ndarray) -> np.ndarray:
    """Per question: the information of the three values against an even spread between low and high."""
    edges = np.column_stack([low, values, high])
    return np.asarray((SHARES * np.log(SHARES * (high - low)[:, None] / np.diff(edges, axis=1))).sum(axis=1))


def _curves(values: np.ndarray, low: np.ndarray, high: np.ndarray) -> List[Curve]:
    """Per question the points where a distribution bends, and each expert's share below each. values: (experts, q, 3)."""
    levels = [0.0, *QUANTILES, 1.0]
    out = []
    for q in range(values.shape[1]):
        points = np.unique(np.concatenate([[low[q], high[q]], values[:, q].ravel()]))
        out.append((points, np.stack([np.interp(points, [low[q], *e[q], high[q]], levels) for e in values])))
    return out


def _combine(curves: Sequence[Curve], weights: np.ndarray) -> np.ndarray:
    """The 5%, 50% and 95% values per question of the experts' distributions mixed by weight."""
    w = weights / weights.sum()
    return np.stack([np.interp(QUANTILES, w @ shares, points) for points, shares in curves])


def _ranges(values: np.ndarray, answers: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    low = np.fmin(values[:, :, 0].min(axis=0), answers)      # an unknown answer is NaN, and does not count
    high = np.fmax(values[:, :, 2].max(axis=0), answers)
    return low - OVERSHOOT * (high - low), high + OVERSHOOT * (high - low)


def _best(curves: Sequence[Curve], answers: np.ndarray, low: np.ndarray, high: np.ndarray, places: np.ndarray,
          info: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(weights, calibration, information) with the cut-off that gives the best combined expert on these questions."""
    c = np.array([calibration(p) for p in places])
    i = info.mean(axis=1)
    best = -1.0
    weights: np.ndarray = np.ones(len(c))
    for cut in sorted(set(c.tolist()), reverse=True):
        w = np.where(c >= cut, c * i, 0.0)
        if not w.sum() > 0:
            continue
        score = _score(_combine(curves, w), answers, low, high)
        if score["score"] > best * (1 + 1e-9):
            best, weights = score["score"], w
    return weights / weights.sum(), c, i


def _score(values: np.ndarray, answers: np.ndarray, low: np.ndarray, high: np.ndarray) -> Dict[str, float]:
    c = calibration(_places(values, answers))
    i = float(_information(values, low, high).mean())
    return {"calibration": c, "information": i, "score": c * i}


def analyse(experts: Sequence[str], values: np.ndarray, answers: np.ndarray, log: np.ndarray) -> Dict[str, Any]:
    """
    values: (experts, questions, 3) rising along the last axis; answers: NaN where not known; log: the questions judged
    on a logarithmic scale. `left_out`: each question with a known answer foretold with the weights found without it.
    """
    known = ~np.isnan(answers)
    if known.sum() < NEEDS or len(experts) < 2:
        raise ValueError(f"it takes at least 2 experts and {NEEDS} questions with a known answer")
    v = np.where(log[None, :, None], np.log(np.where(log[None, :, None], values, 1.0)), values)
    a = np.where(log, np.log(np.where(log, answers, 1.0)), answers)
    low, high = _ranges(v, a)
    s = np.flatnonzero(known)
    places = np.stack([_places(e[s], a[s]) for e in v])
    info = np.stack([_information(e[s], low[s], high[s]) for e in v])
    curves = _curves(v, low, high)
    asked = [curves[q] for q in s]
    weights, c, i = _best(asked, a[s], low[s], high[s], places, info)
    even = np.ones(len(experts)) / len(experts)

    def scores(x: np.ndarray) -> Dict[str, float]:
        return _score(x, a[s], low[s], high[s])
    without = np.empty((len(s), 3))
    for j in range(len(s)):
        rest = np.delete(np.arange(len(s)), j)
        w = _best([asked[r] for r in rest], a[s[rest]], low[s[rest]], high[s[rest]], places[:, rest], info[:, rest])[0]
        without[j] = _combine([asked[j]], w)[0]

    def back(x: np.ndarray) -> List[List[float]]:
        return [[float(np.exp(y)) if log[q] else float(y) for y in x[q]] for q in range(len(x))]
    rows = [{"name": name, "calibration": float(c[e]), "information": float(i[e]), "weight": float(weights[e]),
             "within": int(np.isin(places[e], (1, 2)).sum())} for e, name in enumerate(experts)]
    return {"known": len(s), "experts": rows, "combined": back(_combine(curves, weights)),
            "even": back(_combine(curves, even)), "score": scores(_combine(asked, weights)),
            "score_even": scores(_combine(asked, even)), "score_left_out": scores(without)}
