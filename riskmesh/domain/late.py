"""
Which vulnerabilities will probably not be fixed in time: a logistic regression (with a ridge penalty) on what was known
the day each was first seen.

It is used only when it has done better on this organisation's own history than a simple guess, the share late at each
severity: the history is cut into blocks of time, each block is predicted from what was known before it began, and the
squared errors (Brier) are compared. Days, not vulnerabilities, are the units of that comparison, because those found the
same day tend to be fixed together.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

FEATURES = ("severity", "open_on_host", "host_late", "same_late", "found_that_day")
NEEDS = 100          # with a known outcome
NEEDS_EACH = 20      # of them late, and in time
NEEDS_DAYS = 10      # separate days they were found on
BLOCKS = 5
RIDGE = 1.0
BETTER = 1.645       # the improvement must be this many standard errors: 5% by chance


class Logistic:
    """Logistic regression, fitted by Newton's method on standardised columns. The constant is not penalised."""

    def __init__(self, x: np.ndarray, y: np.ndarray, ridge: float = RIDGE):
        x = np.asarray(x, float)
        self.mean, spread = x.mean(axis=0), x.std(axis=0)
        self.spread = np.where(spread > 1e-12, spread, 1.0)
        z = self._columns(x)
        penalty = np.diag([0.0] + [ridge] * x.shape[1])
        b = np.zeros(z.shape[1])

        def loss(b: np.ndarray) -> float:
            t = z @ b
            return float(np.logaddexp(0, t).sum() - y @ t + b @ penalty @ b / 2)
        now = loss(b)
        for _ in range(100):
            p = self._share(z @ b)
            step = np.linalg.solve((z * (p * (1 - p))[:, None]).T @ z + penalty + 1e-9 * np.eye(len(b)),
                                   z.T @ (y - p) - penalty @ b)
            size = 1.0
            while (new := loss(b + size * step)) > now + 1e-12 and size > 1e-6:
                size /= 2
            b, now = b + size * step, new
            if np.abs(size * step).max() < 1e-9:
                break
        self.coefficients = b

    def _columns(self, x: np.ndarray) -> np.ndarray:
        return np.column_stack([np.ones(len(x)), (x - self.mean) / self.spread])

    @staticmethod
    def _share(t: np.ndarray) -> np.ndarray:
        return np.asarray(1 / (1 + np.exp(-np.clip(t, -35, 35))))

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self._share(self._columns(np.asarray(x, float)) @ self.coefficients)


def features(rows: Sequence[Dict[str, Any]], days: float) -> np.ndarray:
    """
    Per row what was known the day it was first seen. A row: severity (0 INFO to 4 CRITICAL), host, same (what makes it
    the same weakness elsewhere), seen and end (day numbers), fixed. Sorted by `seen`.
    """
    known = [_late(r, days) for r in rows]
    settled = [(r["seen"] + days, i) for i, r in enumerate(rows) if known[i] is not None]     # sorted, as rows are
    on_day: Dict[int, int] = {}
    hosts: Dict[str, List[int]] = {}
    for i, r in enumerate(rows):
        on_day[r["seen"]] = on_day.get(r["seen"], 0) + 1
        hosts.setdefault(r["host"], []).append(i)
    still = np.zeros(len(rows))
    for own in hosts.values():       # the others on the host that day, seen and not fixed yet
        came = np.array([rows[i]["seen"] for i in own])
        gone = np.sort([rows[i]["end"] if rows[i]["fixed"] else np.inf for i in own])
        still[own] = np.maximum(np.searchsorted(came, came, "right") - np.searchsorted(gone, came, "right") - 1, 0)
    tally: Dict[Tuple[str, str], List[float]] = {}
    total = [0.0, 0.0]
    out = np.zeros((len(rows), len(FEATURES)))
    at = 0
    for i, r in enumerate(rows):
        while at < len(settled) and settled[at][0] < r["seen"]:      # its outcome was known the day before
            j = settled[at][1]
            late = float(bool(known[j]))
            for t in (total, tally.setdefault(("host", rows[j]["host"]), [0.0, 0.0]),
                      tally.setdefault(("same", rows[j]["same"]), [0.0, 0.0])):
                t[0] += late
                t[1] += 1
            at += 1
        usual = (total[0] + 1) / (total[1] + 2)

        def share(kind: str, name: str, usual: float = usual) -> float:
            late, n = tally.get((kind, name), (0.0, 0.0))
            return (late + 3 * usual) / (n + 3) - usual      # few of its own: close to the usual
        out[i] = (r["severity"], np.log1p(still[i]), share("host", r["host"]), share("same", r["same"]),
                  np.log1p(on_day[r["seen"]]))
    return out


def _late(r: Dict[str, Any], days: float) -> Optional[bool]:
    """
    Whether it was late; None when nobody knows. It counts as known from the day it would have been late, also when it
    was fixed long before: else the quick ones would be known first, and it would look better than it is.
    """
    if r["end"] - r["seen"] > days:
        return True
    return False if r["fixed"] else None


def _by_severity(severity: np.ndarray, late: np.ndarray, ask: np.ndarray) -> np.ndarray:
    """The simple guess: the share late at the same severity, drawn towards the share of all when there are few."""
    usual = (late.sum() + 1) / (len(late) + 2)
    share = {s: (late[severity == s].sum() + 5 * usual) / ((severity == s).sum() + 5) for s in set(ask.tolist())}
    return np.array([share[s] for s in ask.tolist()])


def analyse(rows: Sequence[Dict[str, Any]], days: float, now: int) -> Dict[str, Any]:
    """
    rows as in features(); now: the day number of the newest scan. Learns from those found so long ago that all of them
    could have been late (else only the quick ones would count), and predicts those that are open and not late yet.
    """
    rows = sorted(rows, key=lambda r: (r["seen"], r["host"], r["same"]))
    x = features(rows, days)
    known = [_late(r, days) if now - r["seen"] > days else None for r in rows]
    use = np.array([i for i, k in enumerate(known) if k is not None], dtype=int)
    late = np.array([float(bool(known[i])) for i in use])
    seen = np.array([rows[i]["seen"] for i in use], dtype=int)
    out: Dict[str, Any] = {"known": len(use), "late": int(late.sum()), "days_found": len(set(seen.tolist())),
                           "needs": NEEDS, "needs_each": NEEDS_EACH, "needs_days": NEEDS_DAYS,
                           "enough": False, "better": False, "tested": 0, "error": None, "error_simple": None,
                           "weights": [], "open": []}
    out["enough"] = (len(use) >= NEEDS and NEEDS_EACH <= late.sum() <= len(use) - NEEDS_EACH
                     and out["days_found"] >= NEEDS_DAYS)
    if not out["enough"]:
        return out
    level = x[use, 0]
    gain: Dict[int, List[float]] = {}
    ours, simple = [], []
    distinct = np.unique(seen)
    starts = [distinct[int(len(distinct) * (b + 1) / (BLOCKS + 1))] for b in range(BLOCKS)]
    for start, stop in zip(starts, [*starts[1:], np.inf]):
        train = seen + days < start
        test = (seen >= start) & (seen < stop)
        if not test.any() or train.sum() < NEEDS / 4 or not 5 <= late[train].sum() <= train.sum() - 5:
            continue
        p = Logistic(x[use][train], late[train]).predict(x[use][test])
        q = _by_severity(level[train], late[train], level[test])
        a, b = (p - late[test]) ** 2, (q - late[test]) ** 2
        ours += a.tolist()
        simple += b.tolist()
        for day, g in zip(seen[test], b - a):
            gain.setdefault(int(day), []).append(float(g))
    out["tested"] = len(ours)
    if len(ours) < NEEDS / 4 or len(gain) < 5:
        return out
    out["error"], out["error_simple"] = float(np.mean(ours)), float(np.mean(simple))
    sums, counts = np.array([sum(g) for g in gain.values()], float), np.array([len(g) for g in gain.values()])
    average = float(sums.sum()) / float(counts.sum())
    error = np.sqrt(((sums - average * counts) ** 2).sum() * len(sums) / (len(sums) - 1)) / counts.sum()
    out["better"] = bool(average > BETTER * error and average > 0)
    if not out["better"]:
        return out
    model = Logistic(x[use], late)
    out["weights"] = [{"what": name, "odds": float(np.exp(b))} for name, b in zip(FEATURES, model.coefficients[1:])]
    # one that has been open for a while is more likely to be late than when it was found: those fixed quickly are gone
    quick = np.sort([rows[i]["end"] - rows[i]["seen"] for i, bad in zip(use, late) if not bad])
    chances = model.predict(x)
    for i, r in enumerate(rows):
        age = now - r["seen"]
        if r["fixed"] or age > days or r["end"] < now:
            continue
        late_at_all = float(chances[i])
        left = float(((quick > age).sum() + 0.5) / (len(quick) + 1))      # never quite none: a rare one can still come
        out["open"].append({"key": r["key"], "chance": late_at_all / (late_at_all + (1 - late_at_all) * left),
                            "days_open": age, "days_left": days - age})
    out["open"].sort(key=lambda o: (-o["chance"], o["days_left"], o["key"]))
    return out
