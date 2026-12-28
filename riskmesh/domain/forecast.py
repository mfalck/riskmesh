"""
What the history of a key risk indicator (KRI) says: its trend, where it may be in some months, whether events
follow it, and which months were unusual. Signals to look into: no figure of the risk model depends on them.

The trend is an ordinary linear regression on time. Months resemble the ones before them, which makes a trend look
surer than it is, so its interval is widened by how much what is left after the line goes together from one month to
the next (the first autocorrelation: n months count as n (1 - r) / (1 + r)). What is left may also look like a walk,
where every month starts from the last one; then the line's error is that of a walk, which is larger still.

A forecast is only shown by a method that has earned it on this KRI. Every method that has enough months is tried as
it would have been used: at each earlier month it sees only what was known then, and says what comes. The simple
guess is that the KRI stays where it is. Another method is chosen when it was closer than that by more than chance
(the average gain is above its standard error) and by at least 5%; otherwise the simple guess is the forecast.

    simple      it stays where it is
    drift       it keeps moving as it has on average
    smoothing   the average of the past, the latest months counting most
    linear      the line through the past, continued from where the KRI is
    forest      a random forest on the last changes (domain/trees.py)
    boosting    gradient boosting on the same

The trees need more months than the others, and are not tried before they have them. The interval is what the method's
own errors were at that distance, not what the method claims.

Whether events follow a KRI is a Poisson regression of the events in a month on the KRI the month before, with the
uncertainty widened when the counts vary more than Poisson. It is said to follow when the 95% interval leaves out
"no relation", also when the passing of time is in the model, and when the relation has predicted later months better
than the average did. A relation is not a cause.

Unusual months are found with an isolation forest over all the KRIs at once. A month is named only when it is set
apart more easily than any month is when each KRI's months are shuffled on their own: then it is the combination that
is unusual. One value out of line is found by itself, by how far it is from the KRI's middle.
"""

import math
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats as sps

from .trees import Boosting, Forest, isolation_scores

VERSION = "forecast-3"         # 3: months filled in are no measurements
LEAST = 12                      # measurements before anything is said of what comes
NEEDS = {"simple": LEAST, "drift": LEAST, "smoothing": LEAST, "linear": LEAST, "forest": 36, "boosting": 48}
NAMES = tuple(NEEDS)
AHEAD = {1: 6, 3: 4, 6: 2, 12: 1}     # how many steps ahead, by the months between two measurements
FIRST = 8                       # what the first trial forecast has seen
GAIN = 0.05                     # how much closer than the simple guess a method has to be
LEVEL = 0.8                     # of the forecast's interval
LAGS = 3
GAP = 3                         # measurements missing in a row: with more, only what comes after them is used
WALKS = 1.3                     # below this (von Neumann's ratio) what is left after the line may be a walk
EVENTS_LEAST, MONTHS_LEAST = 10, 24
UNUSUAL_MONTHS = 24
SHUFFLES = 19                   # the highest of them is passed by chance once in 20


def month_number(day: str) -> int:
    return int(day[:4]) * 12 + int(day[5:7]) - 1


def month_name(number: int) -> str:
    return f"{number // 12:04d}-{number % 12 + 1:02d}"


def even_series(points: Dict[int, float]) -> Tuple[List[int], List[float], int, int]:
    """
    The measurements (by month number) at even steps: (months, values, step in months, how many were filled in).
    The step is the usual distance between two measurements: 1, 3, 6 or 12 months. A gap is filled on the line
    between its neighbours.
    """
    if not points:
        return [], [], 1, 0
    at = sorted(points)
    gap = float(np.median(np.diff(at))) if len(at) > 1 else 1.0
    step = min(AHEAD, key=lambda s: abs(s - gap))
    months = list(range(at[-1], at[0] - 1, -step))[::-1]
    values = np.interp(months, at, [points[m] for m in at])
    filled = sum(1 for m in months if not any(abs(m - a) <= step // 2 for a in at))
    return months, [float(v) for v in values], step, filled


def measured(points: Dict[int, float], months: Sequence[int], step: int) -> List[bool]:
    """Which of the even steps have a measurement of their own; the others were filled in."""
    return [any(abs(m - a) <= step // 2 for a in points) for m in months]


def since_gap(points: Dict[int, float]) -> Tuple[Dict[int, float], int]:
    """The measurements after the last long gap (more than GAP missing in a row), and how many are before it."""
    at = sorted(points)
    if len(at) < 2:
        return dict(points), 0
    gap = float(np.median(np.diff(at)))
    step = min(AHEAD, key=lambda s: abs(s - gap))
    start = next((i for i in range(len(at) - 1, 0, -1) if at[i] - at[i - 1] > (GAP + 1) * step), 0)
    return {m: points[m] for m in at[start:]}, start


# -- the trend -------------------------------------------------------------------------------------

def trend(values: Sequence[float], step: int = 1, real: Optional[Sequence[bool]] = None) -> Optional[Dict[str, Any]]:
    """
    The line through the measurements: the change a month with its 90% interval, and whether it is clear. `real`: which
    of the values were measured; those filled in between them do not count.
    """
    y = np.asarray(values, dtype=float)
    t = np.arange(len(y)) * float(step)
    if real is not None:
        y, t = y[np.asarray(real, dtype=bool)], t[np.asarray(real, dtype=bool)]
    n = len(y)
    if n < LEAST:
        return None
    apart = float(t[-1] - t[0]) / (n - 1)
    tc = t - t.mean()
    slope = float(tc @ y / (tc @ tc))
    rest = y - y.mean() - slope * tc
    square = float(rest @ rest)
    if square <= 1e-18 * max(float(y @ y), 1.0):
        return {"a_month": slope, "low": slope, "high": slope, "clear": abs(slope) > 0, "explains": 1.0 if slope else 0.0}
    r = float(rest[1:] @ rest[:-1]) / square
    r = min(max(r + (1 + 4 * r) / n, 0.0), 0.95)     # the ordinary estimate is too low in a short series
    count = max(n * (1 - r) / (1 + r), 4.0)
    error = math.sqrt(square / (n - 2) / float(tc @ tc) * n / count)
    walk = 0.0
    if float((np.diff(rest) ** 2).sum()) < WALKS * square:    # 2 for months of their own, near 0 for a walk
        d = np.diff(y) - np.diff(y).mean()
        # how far the walk itself goes: noise in a measurement is taken back in the next one, and does not count
        pace = float(d @ d) + 2 * sum((1 - lag / 4) * float(d[lag:] @ d[:-lag]) for lag in (1, 2, 3))
        walk = math.sqrt(1.2 / n * max(pace, 0.0) / (n - 2)) / apart
    wide = max(float(sps.t.ppf(0.95, count - 2)) * error, float(sps.t.ppf(0.95, n - 2)) * walk)
    whole = float(((y - y.mean()) ** 2).sum())
    return {"a_month": slope, "low": slope - wide, "high": slope + wide, "clear": abs(slope) > wide,
            "explains": 1.0 - square / whole}


# -- the methods: what each says of the next steps, from the past alone ----------------------------

def _simple(y: np.ndarray, ahead: int) -> np.ndarray:
    return np.full(ahead, y[-1])


def _drift(y: np.ndarray, ahead: int) -> np.ndarray:
    return y[-1] + (y[-1] - y[0]) / (len(y) - 1) * np.arange(1, ahead + 1)


def _smoothing(y: np.ndarray, ahead: int) -> np.ndarray:
    best, level_then = math.inf, y[-1]
    for a in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        level, missed = float(y[:3].mean()), 0.0
        for v in y:
            missed += (v - level) ** 2
            level += a * (v - level)
        if missed < best:
            best, level_then = missed, level
    return np.full(ahead, level_then)


def _linear(y: np.ndarray, ahead: int) -> np.ndarray:
    t = np.arange(len(y), dtype=float)
    slope, start = np.polyfit(t, y, 1)
    return np.asarray(start + slope * (len(y) - 1 + np.arange(1, ahead + 1)))


def _with_trees(make: Callable[[np.ndarray, np.ndarray], Any]) -> Callable[[np.ndarray, int], np.ndarray]:
    """The next change from the last ones and from how far the KRI is from its recent average, step by step."""
    def row(y: np.ndarray, i: int) -> List[float]:
        d = np.diff(y[i - LAGS - 1:i])
        return [*d, y[i - 1] - float(y[max(0, i - 12):i].mean())]

    def say(y: np.ndarray, ahead: int) -> np.ndarray:
        at = range(LAGS + 1, len(y))
        model = make(np.array([row(y, i) for i in at]), np.array([y[i] - y[i - 1] for i in at]))
        out = y
        for _ in range(ahead):
            out = np.append(out, out[-1] + model.predict(np.array(row(out, len(out)))))
        return np.asarray(out[len(y):])
    return say


METHODS: Dict[str, Callable[[np.ndarray, int], np.ndarray]] = {
    "simple": _simple, "drift": _drift, "smoothing": _smoothing, "linear": _linear,
    "forest": _with_trees(Forest), "boosting": _with_trees(Boosting)}


def _within(v: np.ndarray, low: Optional[float], high: Optional[float]) -> np.ndarray:
    return np.clip(v, -math.inf if low is None else low, math.inf if high is None else high)


def _tried(name: str, y: np.ndarray, ahead: int, low: Optional[float], high: Optional[float]) -> np.ndarray:
    """The method's errors: a row per earlier month it forecast from, a column per step ahead (nan: not known yet)."""
    n = len(y)
    first = FIRST if NEEDS[name] <= LEAST else 24    # the trees learn nothing from eight months
    starts = range(first, n)
    out = np.full((n - FIRST, ahead), np.nan)
    for i in starts:
        k = min(ahead, n - i)
        out[i - FIRST, :k] = _within(METHODS[name](y[:i], ahead), low, high)[:k] - y[i:i + k]
    return out


def _judged(errors: np.ndarray, own: np.ndarray) -> np.ndarray:
    """Only the forecasts made from a measurement, against a measurement: what was filled in has seen what came after."""
    if own.all():
        return errors
    out = errors.copy()
    for i in range(FIRST, len(own)):
        for h in range(out.shape[1]):
            if not own[i - 1] or i + h >= len(own) or not own[i + h]:
                out[i - FIRST, h] = np.nan
    return out


def _spread(errors: np.ndarray, ahead: int) -> np.ndarray:
    """The usual size of the error at each step ahead: never smaller further away."""
    one = math.sqrt(float(np.nanmean(errors[:, 0] ** 2)))
    out: List[float] = []
    for h in range(ahead):
        known = errors[:, h][~np.isnan(errors[:, h])]
        size = math.sqrt(float((known ** 2).mean())) if len(known) >= 5 else one * math.sqrt(h + 1)
        out.append(max([size, *out[-1:]]))
    return np.array(out)


def forecast(values: Sequence[float], step: int = 1, green: Optional[float] = None, red: Optional[float] = None,
             higher_is_better: bool = False, least: Optional[float] = None, most: Optional[float] = None,
             real: Optional[Sequence[bool]] = None) -> Dict[str, Any]:
    """
    The forecast by the method that has been closest on these measurements, and how each method did. `least` and
    `most`: what the KRI cannot pass, e.g. 0 and 100 for a share. `real`: which values were measured; those filled in
    between them do not count, and no method is judged on them. One that has never varied gets no forecast: how much it
    can move is not known.
    """
    y = np.asarray(values, dtype=float)
    own = np.ones(len(y), dtype=bool) if real is None else np.asarray(real, dtype=bool)
    n, ahead = int(own.sum()), AHEAD[step]
    if n < LEAST or np.ptp(y[own]) == 0:
        return {"enough": False, "needs": LEAST, "has": n, "methods": [], "points": [], "varies": n < LEAST}
    look = min(ahead, 3)     # judged on the nearest steps: further ahead there are few trials
    usable = [m for m in NAMES if n >= NEEDS[m]]
    errors = {m: _judged(_tried(m, y, ahead, least, most), own) for m in usable}
    if int((~np.isnan(errors["simple"][:, 0])).sum()) < 3:     # too few that follow each other to judge a method on
        return {"enough": False, "needs": LEAST, "has": n, "methods": [], "points": [], "varies": True, "apart": True}
    missed = {m: np.array([np.nan if np.isnan(r).all() else float(np.nanmean(np.abs(r))) for r in e[:, :look]])
              for m, e in errors.items()}
    rows, chosen, best = [], "simple", math.inf
    for m in NAMES:
        if m not in usable:
            rows.append({"method": m, "tried": False, "needs": NEEDS[m], "gain": None, "beats": False})
            continue
        both = ~np.isnan(missed[m])
        if not both.any():
            rows.append({"method": m, "tried": False, "needs": NEEDS[m], "gain": None, "beats": False})
            continue
        base, off = missed["simple"][both], missed[m][both]
        better = base - off
        gain = float(better.mean() / base.mean()) if base.mean() > 0 else 0.0
        # trials from neighbouring months overlap, so they count as fewer
        chance = float(better.std(ddof=1)) / math.sqrt(max(len(better) / look, 2.0)) if len(better) > 2 else math.inf
        beats = m != "simple" and gain >= GAIN and float(better.mean()) > chance
        rows.append({"method": m, "tried": True, "needs": NEEDS[m], "trials": int(both.sum()),
                     "missed_by": float(off.mean()), "gain": gain, "beats": beats})
        if beats and 1.0 - gain < best:
            best, chosen = 1.0 - gain, m
    said = _within(METHODS[chosen](y, ahead), least, most)
    spread = _spread(errors[chosen][~np.isnan(errors[chosen][:, 0])], ahead)
    trials = int((~np.isnan(errors[chosen][:, 0])).sum())
    t = sps.t(max(trials - 1, 3))
    wide = float(t.ppf(0.5 + LEVEL / 2))
    points = []
    for h in range(ahead):
        value, s = float(said[h]), float(spread[h])
        beyond = None
        if red is not None:
            over = value - red if not higher_is_better else red - value
            beyond = float(t.cdf(over / s)) if s > 0 else float(over >= 0)
        low, high = (float(v) for v in _within(np.array([value - wide * s, value + wide * s]), least, most))
        points.append({"months_ahead": (h + 1) * step, "value": value, "low": low, "high": high, "chance_red": beyond})
    crosses = None
    if red is not None:
        sign = -1.0 if higher_is_better else 1.0
        if sign * y[-1] < sign * red:
            crosses = next(((h + 1) * step for h in range(ahead) if sign * float(said[h]) >= sign * red), None)
    return {"enough": True, "needs": LEAST, "has": n, "varies": True, "chosen": chosen, "level": LEVEL, "methods": rows,
            "points": points, "red_in_months": crosses}


# -- events that follow a KRI ----------------------------------------------------------------------

def _poisson(x: np.ndarray, y: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float]:
    """A Poisson regression by iteration: the coefficients, their covariance and how much more than Poisson it varies."""
    beta = np.zeros(x.shape[1])
    beta[0] = math.log(max(float(y.mean()), 1e-9))
    for _ in range(100):
        mean = np.exp(np.clip(x @ beta, -30, 30))
        inner = x.T @ (x * mean[:, None])
        move = np.linalg.solve(inner + 1e-10 * np.eye(len(beta)), x.T @ (y - mean))
        beta = beta + np.clip(move, -2, 2)
        if np.abs(move).max() < 1e-10:
            break
    mean = np.exp(np.clip(x @ beta, -30, 30))
    extra = max(float(((y - mean) ** 2 / mean).sum()) / max(len(y) - len(beta), 1), 1.0)
    return beta, np.linalg.inv(x.T @ (x * mean[:, None]) + 1e-10 * np.eye(len(beta))) * extra, extra


def follows(kri: Dict[int, float], events: Dict[int, int], first_month: int, last_month: int) -> Dict[str, Any]:
    """
    Whether the events of a month follow the KRI the month before. events: the count by month number; a month in
    between without one had none. The ratio is for a rise of one usual step (a standard deviation) of the KRI. Two
    things that both follow the year look related, so the relation must also be there with the time of year counted.
    """
    months = [m for m in range(first_month, last_month + 1) if m - 1 in kri]
    x = np.array([kri[m - 1] for m in months], dtype=float)
    y = np.array([events.get(m, 0) for m in months], dtype=float)
    out: Dict[str, Any] = {"months": len(months), "events": int(y.sum()), "needs_months": MONTHS_LEAST,
                           "needs_events": EVENTS_LEAST, "enough": False, "varies": bool(len(x) and np.ptp(x) > 0)}
    if len(months) < MONTHS_LEAST or y.sum() < EVENTS_LEAST or not out["varies"]:
        return out
    one = float(x.std(ddof=1))
    z = (x - x.mean()) / one
    clock = np.linspace(-1.0, 1.0, len(z))
    level = np.ones(len(z))
    wide = float(sps.norm.ppf(0.975))

    def fit(columns: List[np.ndarray]) -> Dict[str, Any]:
        beta, cov, extra = _poisson(np.column_stack(columns), y)
        error = math.sqrt(float(cov[1, 1]))
        lo, mid, hi = (math.exp(min(max(float(beta[1]) + k * error, -30.0), 30.0)) for k in (-wide, 0.0, wide))
        return {"ratio": mid, "low": lo, "high": hi, "clear": lo > 1 or hi < 1, "extra": extra}
    alone, with_time = fit([level, z]), fit([level, z, clock])
    turn = 2 * math.pi * np.array([m % 12 for m in months]) / 12
    with_season = fit([level, z, clock, np.sin(turn), np.cos(turn)])
    # what would have been said month by month, against the average until then
    score = []
    for i in range(max(12, len(z) // 2), len(z)):
        if y[:i].sum() < 3 or np.ptp(z[:i]) == 0:
            continue
        beta, _, _ = _poisson(np.column_stack([level[:i], z[:i]]), y[:i])
        said = math.exp(min(max(float(beta[0] + beta[1] * z[i]), -10.0), 10.0))
        usual = float(y[:i].mean())
        score.append((y[i] * math.log(said) - said) - (y[i] * math.log(usual) - usual))
    predicts = bool(score) and float(np.mean(score)) > 0
    same_way = (alone["ratio"] > 1) == (with_time["ratio"] > 1)
    in_season = with_season["clear"] and (alone["ratio"] > 1) == (with_season["ratio"] > 1)
    related = alone["clear"] and with_time["clear"] and same_way and predicts
    return {**out, "enough": True, "a_step": one, "ratio": alone["ratio"], "low": alone["low"], "high": alone["high"],
            "clear": alone["clear"], "clear_with_time": with_time["clear"] and same_way, "with_time": with_time,
            "predicts": predicts, "varies_more": alone["extra"],
            "season": related and not in_season, "follows": related and in_season}


# -- unusual months ---------------------------------------------------------------------------------

def _robust(v: np.ndarray) -> np.ndarray:
    """How far each value is from the middle, in usual distances (the median ones, so that one outlier counts little)."""
    middle = np.median(v)
    size = 1.4826 * float(np.median(np.abs(v - middle)))
    if size <= 0:
        size = float(v.std()) or 1.0
    return np.asarray((v - middle) / size)


def _evened(y: np.ndarray) -> np.ndarray:
    """
    The values on a scale where counts and amounts lie evenly about their middle: the square root for whole numbers,
    the logarithm for other values above 0. As they are when some are negative.
    """
    if y.min() < 0:
        return y
    if np.all(y == np.round(y)):
        return np.asarray(2 * np.sqrt(y + 0.375))
    return np.asarray(np.log(y)) if y.min() > 0 else np.asarray(np.sqrt(y))


def unusual_values(values: Sequence[float], limit: float = 4.0) -> List[int]:
    """
    The places of the values that are far from the rest, after the trend is taken out: both as they are and evened out
    (_evened), as a count of rare events or an amount often has a few that are much larger than the rest.
    """
    y = np.asarray(values, dtype=float)
    if len(y) < LEAST or np.ptp(y) == 0:
        return []
    t = np.arange(len(y), dtype=float)
    slope = float(sps.theilslopes(y, t)[0])    # a line that one outlier does not tilt
    far = np.abs(_robust(y - slope * t)) > limit
    if far.any():
        z = _evened(y)
        far &= np.abs(_robust(z - float(sps.theilslopes(z, t)[0]) * t)) > limit
        if y.min() >= 0 and np.all(y == np.round(y)) and np.median(y) == 0:   # rare events: two in a month can be chance
            far &= sps.poisson.sf(y - 1, y.mean()) * len(y) < 0.05
    return [int(i) for i in np.nonzero(far)[0]]


def unusual_months(series: Dict[str, Dict[int, float]], seed: int = 42) -> Dict[str, Any]:
    """The months where the KRIs together are unlike the other months, from the months that all of them have."""
    moving = {k: v for k, v in series.items() if len(set(v.values())) > 2}
    common = sorted(set.intersection(*(set(v) for v in moving.values()))) if moving else []
    out: Dict[str, Any] = {"kris": sorted(moving), "months": len(common), "needs_months": UNUSUAL_MONTHS,
                           "needs_kris": 2, "enough": False, "found": []}
    if len(moving) < 2 or len(common) < UNUSUAL_MONTHS:
        return out
    x = np.column_stack([_robust(np.array([moving[k][m] for m in common])) for k in sorted(moving)])
    scores = isolation_scores(x, seed=seed)
    rng = np.random.default_rng(seed)
    highest = [float(isolation_scores(np.column_stack([rng.permutation(c) for c in x.T]), trees=100, seed=s).max())
               for s in range(SHUFFLES)]
    limit = max(highest)
    out.update(enough=True, limit=limit, found=[
        {"month": month_name(m), "score": float(s),
         "kris": [k for k, z in sorted(zip(sorted(moving), row, strict=True), key=lambda p: -abs(p[1])) if abs(z) > 1][:3]}
        for m, s, row in zip(common, scores, x, strict=True) if s > limit])
    return out


def last_full_month(day: str) -> int:
    """The latest month that is over on `day` (its last day counts)."""
    d = date.fromisoformat(day)
    over = date.fromordinal(d.toordinal() + 1).day == 1
    return month_number(day) - (0 if over else 1)
