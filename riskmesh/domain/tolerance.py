"""
Impact tolerance: how long a service may be down, and how likely an outage is to last longer.

A service can state its tolerance in hours (DORA and the operational resilience rules speak of an impact
tolerance: the maximum tolerable disruption). The risks that take it down each have a frequency and an
outage duration D per event. An event breaches the tolerance T when D > T, so the breaching events of a risk
are its events thinned with q = P(D > T):

* Poisson rate lambda: the breaches are Poisson with rate lambda q, none in a year with exp(-lambda q),
* negative binomial (rate m, shape k): none with (1 + m q / k) ** -k (the thinned gamma mixture),
* Bernoulli p: none with 1 - p q.

Risks are independent, so the chance of no breach in a year is the product over the risks, and the
expected number of breaches the sum. The expected hours beyond the tolerance per event are E[(D - T)+].
A service that fails over to a backup is down min(D, failover hours).
"""
import math
from typing import Any, Dict, Optional

from scipy import integrate

from .risk_model import build_impact_distribution


def _dist(spec: Dict[str, Any]):
    dist = build_impact_distribution(spec)
    return dist, (float(spec["value"]) if dist is None else None)


def exceed(spec: Dict[str, Any], hours: float, cap: Optional[float] = None) -> float:
    """P(D > hours) for the duration spec, with D at most `cap` (a failover) when given."""
    if cap is not None and hours >= cap:
        return 0.0
    dist, fixed = _dist(spec)
    if fixed is not None:
        return 1.0 if fixed > hours else 0.0
    return float(min(max(1.0 - float(dist.cdf(hours)), 0.0), 1.0))


def excess_hours(spec: Dict[str, Any], hours: float, cap: Optional[float] = None) -> float:
    """E[(D - hours)+] per event, with D at most `cap` when given."""
    dist, fixed = _dist(spec)
    if fixed is not None:
        d = min(fixed, cap) if cap is not None else fixed
        return max(d - hours, 0.0)
    # the integral of P(D > x) from the tolerance up (to the cap): the share beyond it times the mean excess
    top = cap if cap is not None else float(dist.ppf(1 - 1e-12))
    if not top > hours:
        return 0.0
    value, _ = integrate.quad(lambda x: 1.0 - float(dist.cdf(x)), hours, top, limit=200)
    return float(max(value, 0.0))


def events_a_year(freq: Dict[str, Any]) -> float:
    return float(freq["p"]) if freq["type"] == "bernoulli" else float(freq["rate"])


def no_breach(freq: Dict[str, Any], q: float) -> float:
    """The chance of no event with probability q of a breach in a year."""
    if freq["type"] == "bernoulli":
        return 1.0 - float(freq["p"]) * q
    m = float(freq["rate"]) * q
    if freq["type"] == "negbin":
        k = float(freq["shape"])
        return (1.0 + m / k) ** -k
    return math.exp(-m)
