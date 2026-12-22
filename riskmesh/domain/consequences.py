"""
Common shock: one event, losses in many places at once.

A risk can say how long an event takes something down (`outage_hours`, a
distribution in hours, same formats as an impact). The service layer links
the risk to the services it disrupts (directly, or because a supplier in
their chain fails) and to the customers of those services, and turns that
into consequence *terms*:

    our own cost        per_hour x hours                       (per service)
    customer penalty    min(cap, per_hour x max(0, hours - grace))  (per customer)

The loss of one event is then

    X + sum over terms of term(D)

with X the risk's ordinary impact and D ONE duration drawn for the event and
shared by every term. With an outage share s below 1 only that share of the
events takes anything down: D is 0 in the others. That shared D is the point: an outage of a supplier
behind three customers hits all three in the same event, so their penalties
add up in the tail instead of averaging out as independent risks would.
Different events (and different risks) are still independent.

A service that switches to a backup is down only for the failover, unless the
failover fails. Each event draws one number U in [0, 1), and a term can hold only
`when` U is in a range [from, to): with a chance q that the failover fails, the
full cost holds for U below q and the failover's cost from q up. U is shared by
the event's terms, so the failovers of one event fail together as far as their
chances allow: the marginal chance of each is exact, and the tail is not made
thinner by assuming that backups fail independently of each other.

Both engines use this class: Monte Carlo samples it, the analytic engine
asks for its distribution as points (see compound.py).
"""

import json
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np

from .compound import AccuracyError, Part, compound, discretise
from .risk_model import build_impact_distribution, sample_impact

ONE_EVENT = {"type": "bernoulli", "p": 1.0}


def term_value(term: Dict[str, Any], hours):
    """Loss of one consequence term for outage duration(s) `hours`."""
    hours = np.asarray(hours, dtype=float)
    value = float(term.get("per_hour") or 0.0) * np.maximum(0.0, hours - float(term.get("grace") or 0.0))
    cap = term.get("cap")
    return np.minimum(value, float(cap)) if cap is not None else value


def term_weight(term: Dict[str, Any]) -> float:
    """The share of the outages in which the term holds (1 without `when`)."""
    lo, hi = term.get("when") or (0.0, 1.0)
    return float(hi) - float(lo)


def losses_by_term(terms: Iterable[Dict[str, Any]], hours: np.ndarray,
                   u: Optional[np.ndarray] = None) -> Dict[str, np.ndarray]:
    """The loss of each term key for outages of these hours; `u` is needed when a term holds only sometimes."""
    out: Dict[str, np.ndarray] = {}
    for t in terms:
        value = term_value(t, hours)
        if t.get("when"):
            if u is None:
                raise ValueError("A term that holds only for some events needs the events' draws.")
            lo, hi = t["when"]
            value = np.where((u >= lo) & (u < hi), value, 0.0)
        out[t["key"]] = out[t["key"]] + value if t["key"] in out else value
    return out


class Severity:
    """The loss of one event: an ordinary impact plus consequences of a shared outage duration."""

    def __init__(self, impact: Optional[Dict[str, Any]], duration: Optional[Dict[str, Any]] = None,
                 terms: Iterable[Dict[str, Any]] = (), share: float = 1.0):
        self.impact = impact                      # None = no ordinary loss (only consequences)
        self.terms = list(terms) if duration else []
        self.duration = duration if self.terms else None
        self.share = float(share) if share is not None else 1.0   # of the events, those with an outage
        self._points: Optional[Tuple[np.ndarray, np.ndarray]] = None

    @classmethod
    def from_risk(cls, risk: Dict[str, Any], residual: bool) -> "Severity":
        impact = (residual and risk.get("residual_impact")) or risk["impact"]
        duration = (residual and risk.get("residual_outage_hours")) or risk.get("outage_hours")
        terms = (risk.get("consequences") or {}).get("terms", [])
        return cls(impact, duration, terms, risk.get("outage_share", 1.0))

    def only(self, keys: Iterable[str]) -> "Severity":
        """The consequences for some terms only (e.g. one customer), without the ordinary impact."""
        keys = set(keys)
        return Severity(None, self.duration, [t for t in self.terms if t["key"] in keys], self.share)

    @property
    def has_consequences(self) -> bool:
        return bool(self.terms)

    # -- the duration, discretised ----------------------------------------------------------

    def _duration_spec(self) -> Dict[str, Any]:
        """The outage duration; consequences (terms) are only stored together with one."""
        if self.duration is None:
            raise ValueError("Consequences per outage hour need an outage duration.")
        return self.duration

    def _duration_points(self) -> Tuple[np.ndarray, np.ndarray]:
        """(hours, probability) of closely spaced duration points (one point for a fixed duration)."""
        if self._points is None:
            parts = discretise(self._duration_spec())
            if len(parts) == 1:
                hours, prob = parts[0].x, parts[0].p
            else:
                both = compound(ONE_EVENT, parts)
                hours, prob = both.x, both.pmf
            hours = np.maximum(hours, 0.0)
            if self.share < 1:   # no outage in the other events: a duration of 0 costs nothing
                hours, prob = np.concatenate([[0.0], hours]), np.concatenate([[1.0 - self.share], self.share * prob])
            self._points = (hours, prob)
        return self._points

    def consequence_points(self, terms: Optional[List[Dict[str, Any]]] = None) -> Tuple[np.ndarray, np.ndarray]:
        hours, prob = self._duration_points()
        terms = self.terms if terms is None else terms
        cuts = sorted({0.0, 1.0} | {float(c) for t in terms for c in t.get("when") or ()})
        values, probs = [], []
        for lo, hi in zip(cuts, cuts[1:]):   # the same terms hold for every U within a segment
            parts = losses_by_term(terms, hours, np.full(len(hours), lo))
            values.append(sum(parts.values(), np.zeros(len(hours))))
            probs.append(prob * (hi - lo) if len(cuts) > 2 else prob)
        return np.concatenate(values), np.concatenate(probs)

    @property
    def varies(self) -> bool:
        """Whether some terms hold only for a share of the events (a failover that can fail)."""
        return any(t.get("when") for t in self.terms)

    def expected_at(self, hours: float, kind: Optional[str] = None) -> float:
        """The mean consequence of an outage of exactly `hours` (of one kind of term)."""
        return float(sum(term_weight(t) * float(term_value(t, hours)) for t in self.terms
                         if kind is None or t.get("kind") == kind))

    # -- summary numbers ----------------------------------------------------------------------

    def _impact_dist(self):
        return build_impact_distribution(self.impact) if self.impact else None

    def impact_mean(self) -> float:
        if not self.impact:
            return 0.0
        dist = self._impact_dist()
        return float(self.impact["value"]) if dist is None else float(dist.mean())

    def consequence_mean(self, terms: Optional[List[Dict[str, Any]]] = None) -> float:
        if not self.terms:
            return 0.0
        values, prob = self.consequence_points(terms)
        return float(np.dot(values, prob))

    def mean(self) -> float:
        return self.impact_mean() + self.consequence_mean()

    def median(self) -> float:
        """Median loss of one event."""
        if not self.terms:
            dist = self._impact_dist()
            return float((self.impact or {}).get("value", 0.0)) if dist is None else float(dist.median())
        return _median(json.dumps([self.impact, self.duration, self.terms, self.share], sort_keys=True))

    # -- as points (analytic engine) -------------------------------------------------------------

    def parts(self) -> Tuple[Part, ...]:
        """The loss of one event as independent amounts: the ordinary loss, and all consequences together."""
        out = discretise(self.impact) if self.impact else ()
        if not self.terms:
            return out
        values, prob = self.consequence_points()
        x, where = np.unique(values, return_inverse=True)
        p = np.bincount(where.ravel(), weights=prob)
        mean = float(np.dot(x, p))
        var = float(np.dot((x - mean) ** 2, p))
        if (any(t.get("cap") is None and float(t.get("per_hour") or 0.0) for t in self.terms)
                and not all(np.isfinite(part.var) for part in discretise(self._duration_spec()))):
            var = float("inf")
        return (*out, Part(x, p, mean, var))

    # -- sampling (Monte Carlo) --------------------------------------------------------------------

    def sample(self, n: int, rng: np.random.Generator) -> Tuple[np.ndarray, Dict[str, np.ndarray]]:
        """Losses of n events, and the part of them that falls on each term (by term key)."""
        x = sample_impact(self.impact, n, rng) if self.impact else np.zeros(n)
        if not self.terms or n == 0:
            return x, {}
        hours = np.maximum(sample_impact(self._duration_spec(), n, rng), 0.0)
        if self.share < 1:
            hours = np.where(rng.random(n) < self.share, hours, 0.0)
        parts = losses_by_term(self.terms, hours, rng.random(n) if self.varies else None)
        return x + sum(parts.values()), parts


@lru_cache(maxsize=4096)
def _median(key: str) -> float:
    """The median of one event with consequences (for the 1-5 scores, so needed in every list of risks)."""
    severity = Severity(*json.loads(key))
    try:
        return compound(ONE_EVENT, severity.parts()).quantile(0.5)
    except AccuracyError:  # enough for a score, which is a band; the engine itself refuses such a risk
        return float(np.median(severity.sample(400_000, np.random.default_rng(0))[0]))


def stress(terms: List[Dict[str, Any]], hours: float) -> List[Dict[str, Any]]:
    """What each term costs for an outage of exactly `hours` (a deterministic stress test)."""
    return [{**t, "loss": float(term_value(t, hours))} for t in terms]
