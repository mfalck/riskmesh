"""
Risk transfer: insurance policies, and what they leave the organisation to bear.

A policy covers one or more risks with these terms (amounts in the reporting currency):

- `deductible` d and `limit` L per event: of an event that costs X the insurer pays
  R(X) = min(max(X - d, 0), L), the organisation keeps X - R(X). No limit: L is infinite.
- `aggregate_deductible` D and `aggregate_limit` A per year, on the sum Y of what the per-event
  terms would recover from all the events of the covered risks in a year: the insurer pays
  min(max(Y - D, 0), A). Without per-event terms Y is the covered risks' gross annual loss
  (a stop-loss cover).
- `premium` P: what the policy costs a year, certain.

Gross is the loss before insurance, net the loss after it (gross minus what the insurer pays),
and net plus premium is the cost of the risk with the policy. A risk is covered by at most one
policy in force; policies that are only proposed are alternatives (services/decisions.py).

Engines:

- Analytic: the per-event terms are a transformation of the loss of one event, applied to its
  points (compound.py) before the annual loss is put together, so the net and the recovered
  annual losses are as exact as the gross. Aggregate terms on a policy without per-event terms
  are a transformation of the covered risks' annual loss (the sum of independent risks), exact
  in the same way. A policy with both needs the joint distribution of what is kept and what is
  recovered in a year (see `joint_net`): given how many events reach the layer and how many go
  through it, the two are independent, so the net is a mixture over those counts of exact sums.
  Only where there are too many such events a year to count is it `NeedsSimulation`.
- Monte Carlo: each simulated event's recovery under the per-event terms is summed per year
  (risk_model.RECOVERED, reordered together with the losses when risks are correlated), and the
  aggregate terms act on that sum. Everything is exact up to the sampling error.

Both are compared in tests/test_insurance.py and tests/test_known_answers.py.
"""

import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from .compound import LossDistribution, Part, _log_pgf, _merge, add_up, compound, fixed_part, nothing, one_event
from .consequences import Severity
from .errors import ValidationError
from .models import POLICY_STATUSES  # noqa: F401  (re-exported)
from .risk_model import DEFAULT_PERCENTILES, loss_exceedance_curve, loss_statistics, sampling_errors

VERSION = "insurance-2"   # part of a run's inputs: bump when the figures change

Terms = Dict[str, Any]


class NeedsSimulation(ValueError):
    """The analytic engine cannot apply these terms exactly; Monte Carlo can."""


# =========================================================================
# The terms
# =========================================================================

def _amount(value: Any, name: str, positive: bool = False) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValidationError(f"{name} must be a number.")
    if value < 0 or (positive and value == 0):
        raise ValidationError(f"{name} must be {'above' if positive else 'at least'} 0.")
    return float(value)


def check_terms(deductible: Any = 0.0, limit: Any = None, aggregate_deductible: Any = 0.0,
                aggregate_limit: Any = None, premium: Any = 0.0) -> Terms:
    """The terms of a policy, checked (ValidationError with a plain message)."""
    return {"deductible": _amount(deductible, "The deductible per event") or 0.0,
            "limit": _amount(limit, "The limit per event", positive=True),
            "aggregate_deductible": _amount(aggregate_deductible, "The annual aggregate deductible") or 0.0,
            "aggregate_limit": _amount(aggregate_limit, "The annual aggregate limit", positive=True),
            "premium": _amount(premium, "The premium") or 0.0}


def per_event(terms: Terms) -> bool:
    """Whether the per-event terms keep part of an event's loss with the organisation."""
    return bool(terms.get("deductible")) or terms.get("limit") is not None


def aggregate(terms: Terms) -> bool:
    return bool(terms.get("aggregate_deductible")) or terms.get("aggregate_limit") is not None


def _top(value: Optional[float]) -> float:
    return math.inf if value is None else float(value)


def recovered_per_event(x: Any, terms: Terms) -> np.ndarray:
    """What the insurer pays of events that cost x under the per-event terms: min(max(x - d, 0), L)."""
    return np.clip(np.asarray(x, dtype=float) - float(terms.get("deductible") or 0.0), 0.0, _top(terms.get("limit")))


def paid_per_year(y: Any, terms: Terms) -> np.ndarray:
    """What the insurer pays of a year whose per-event recoveries add up to y: min(max(y - D, 0), A)."""
    return np.clip(np.asarray(y, dtype=float) - float(terms.get("aggregate_deductible") or 0.0), 0.0,
                   _top(terms.get("aggregate_limit")))


def describe(terms: Terms, money: Callable[[float], str] = lambda v: f"{v:,.0f}") -> str:
    """The terms in one line, e.g. "deductible 100,000 per event, limit 5,000,000 per event and a year"."""
    out = []
    if terms.get("deductible"):
        out.append(f"deductible {money(terms['deductible'])} per event")
    if terms.get("limit") is not None:
        out.append(f"limit {money(terms['limit'])} per event")
    if terms.get("aggregate_deductible"):
        out.append(f"annual aggregate deductible {money(terms['aggregate_deductible'])}")
    if terms.get("aggregate_limit") is not None:
        out.append(f"annual aggregate limit {money(terms['aggregate_limit'])}")
    return ", ".join(out) or "everything covered"


def check_programme(policies: Sequence[Dict[str, Any]]) -> None:
    """A risk can be covered by one policy in force at most (layers of one cover are one policy)."""
    seen: Dict[str, str] = {}
    for p in policies:
        for rid in p["risk_ids"]:
            if rid in seen and seen[rid] != p["id"]:
                raise ValidationError(f"A risk is covered by two policies in force ('{p['name']}' and another). "
                                      "Combine them into one policy, or mark one as proposed.")
            seen[rid] = p["id"]


# =========================================================================
# Analytic engine
# =========================================================================

def _event_part(impact: Any) -> Part:
    """The loss of one event as one set of points (the independent amounts of an event added up)."""
    severity = impact if isinstance(impact, Severity) else Severity(impact)
    parts = severity.parts()
    if not parts:
        return fixed_part(0.0)
    if len(parts) == 1:
        return parts[0]
    loss = one_event(parts)
    return Part(loss.x, loss.pmf, loss.mean, loss.var)


def _transformed(x: np.ndarray, p: np.ndarray, value: np.ndarray) -> Part:
    """The points mapped by a non-decreasing function (so they stay in order); equal ones become one."""
    v, where = np.unique(value, return_inverse=True)
    q = np.bincount(where.ravel(), weights=p, minlength=len(v))
    keep = q > 0
    v, q = v[keep], q[keep]
    mean = float(np.dot(v, q))
    return Part(v, q, mean, max(float(np.dot((v - mean) ** 2, q)), 0.0))


def event_split(impact: Any, terms: Terms) -> Tuple[Part, Part]:
    """The loss of one event split into what is kept and what is recovered under the per-event terms."""
    part = _event_part(impact)
    recovered = recovered_per_event(part.x, terms)
    return _transformed(part.x, part.p, part.x - recovered), _transformed(part.x, part.p, recovered)


def _prob_zero(freq: Dict[str, Any], zero: float) -> float:
    """P(an annual sum is 0) when each event is 0 with probability `zero`."""
    if freq["type"] == "bernoulli":
        return 1.0 - float(freq["p"]) * (1.0 - zero)
    return float(np.exp(_log_pgf(freq, 1.0 - zero)))


def annual_split(spec: Tuple[Dict[str, Any], Any], terms: Terms) -> Tuple[LossDistribution, LossDistribution]:
    """The annual loss of one risk after the per-event terms (kept) and what they recover."""
    freq, impact = spec
    kept, recovered = event_split(impact, terms)
    net, paid = compound(freq, [kept]), compound(freq, [recovered])
    net.prob_no_event = _prob_zero(freq, float(kept.p[kept.x == 0].sum()))
    paid.prob_no_event = _prob_zero(freq, float(recovered.p[recovered.x == 0].sum()))
    return net, paid


def _mapped(dist: LossDistribution, f: Callable[[np.ndarray], np.ndarray], tail: float) -> LossDistribution:
    """
    An annual loss mapped by a non-decreasing function f. `tail` is what the losses beyond the
    points (dist.tail_mean, with the probability the points leave out) become under f.
    """
    part = _transformed(dist.x, dist.pmf, f(dist.x))
    mean = part.mean + tail
    var = float(np.dot((part.x - mean) ** 2, part.p))
    return LossDistribution(part.x, part.p, mean, var, float(part.p[part.x == 0].sum()), tail)


def stop_loss(gross: LossDistribution, terms: Terms) -> Tuple[LossDistribution, LossDistribution]:
    """(net, paid) of an annual loss under the aggregate terms alone (no per-event terms)."""
    d, a = float(terms.get("aggregate_deductible") or 0.0), terms.get("aggregate_limit")
    leftover = max(1.0 - float(gross.pmf.sum()), 0.0)
    # the losses beyond the points are far above D + A (about once in 10^9 years)
    paid_tail = leftover * float(a) if a is not None else gross.tail_mean - leftover * d
    paid = _mapped(gross, lambda x: paid_per_year(x, terms), paid_tail)
    net = _mapped(gross, lambda x: x - paid_per_year(x, terms), gross.tail_mean - paid_tail)
    return net, paid


# -- Terms per event and per year together -------------------------------------------------------------
#
# With a deductible d and limit L per event, an event that costs x is in one of three regimes:
#
#   below    x <= d          kept x            recovered 0
#   layer    d < x < d + L   kept d            recovered x - d
#   through  x >= d + L      kept d + e        recovered L         (e = x - d - L)
#
# A year's net is K + g(Y): K what is kept of its events, Y what the per-event terms recover, and
# g(y) = y - min(max(y - D, 0), A) what the organisation bears of Y under the annual terms. K and Y
# are dependent (the same events), but given how many events of each risk are in the layer (n1)
# and go through it (n2), they are not: Y is L n2 plus n1 independent layer amounts, and K is
# d (n1 + n2) plus n2 independent excesses e plus the events below. So the net is a mixture,
# over those counts, of sums of independent amounts, each calculated like any other annual loss
# (compound.py) and mapped by g exactly on its points. For a Poisson number of events the three
# regimes are independent Poisson streams (thinning), so the risks' events below d are one sum
# for all counts. A negative binomial is a Poisson with a gamma rate: given n1 and n2, the rate is
# gamma again and the events below are negative binomial. At most one event (Bernoulli) has four
# states: none or below, layer, through.

COUNT_EPS = 1e-11     # counts this unlikely together are left out (per risk)
PAIR_EPS = 1e-10      # and so are combinations of counts this unlikely together
MAX_LAYERS = 200      # distinct sums of layer amounts that are calculated at most (about 10 ms each)
MAX_KEPT = 60         # and distinct states of what is kept, each a sum of two annual losses (about 50 ms)
MAX_PAIRS = 40_000    # combinations of the two
TOO_MANY = "there are too many events above the deductible a year to count them exactly"


def _conditional(values: np.ndarray, p: np.ndarray) -> Tuple[float, Optional[Part]]:
    """(probability, the points given that they occur) of some of an event's points."""
    q = float(p.sum())
    if q <= 0:
        return 0.0, None
    w = p / q
    mean = float(np.dot(values, w))
    return q, Part(values, w, mean, max(float(np.dot((values - mean) ** 2, w)), 0.0))


def _regimes(impact: Any, terms: Terms):
    """The probability and the conditional points of each regime: (below x, layer x - d, through e)."""
    part = _event_part(impact)
    d, top = float(terms.get("deductible") or 0.0), _top(terms.get("limit"))
    x, p = part.x, part.p
    below, through = x <= d, x >= d + top
    layer = ~below & ~through
    return (_conditional(x[below], p[below]), _conditional(x[layer] - d, p[layer]),
            _conditional(x[through] - d - top, p[through]))


def _counts(dist) -> np.ndarray:
    """The counts worth counting of a number of events."""
    if not float(dist.mean()) > 0:
        return np.zeros(1, dtype=int)
    top = float(dist.isf(COUNT_EPS))
    if not np.isfinite(top):
        raise NeedsSimulation(TOO_MANY)
    return np.arange(0, int(top) + 1)


def _likely(items: List[Any], eps: float) -> List[Any]:
    """The items (probability first) without the least likely ones, which have eps together at most."""
    items = sorted(items, key=lambda item: item[0], reverse=True)
    left = np.cumsum([item[0] for item in items][::-1])[::-1]   # probability of this item and all after it
    keep = int(np.searchsorted(-left, -eps, side="left"))       # the first that can go with all after it
    return items[:max(keep, 1)]


def _mixed(parts: List[Tuple[float, Optional[Part]]]) -> Optional[Part]:
    """One kind of amount or another, in proportion to the weights."""
    some = [(w, p) for w, p in parts if w > 0 and p is not None]
    total = sum(w for w, _ in some)
    if not some:
        return None
    x = np.concatenate([p.x for _, p in some])
    q = np.concatenate([w / total * p.p for w, p in some])
    order = np.argsort(x, kind="stable")
    return _conditional(x[order], q[order])[1]


class _Source:
    """
    The events of one risk (or of all the Poisson risks together): its states, each a probability,
    n1 and n2 and a key for what is kept of its events below d in that state.
    """

    def __init__(self) -> None:
        self.states: List[Tuple[float, int, int, Any]] = []
        self.layer: Optional[Part] = None
        self.through: Optional[Part] = None
        self.below: Dict[Any, LossDistribution] = {}


def _poisson_source(specs: List[Tuple[Dict[str, Any], Any]], terms: Terms) -> Tuple[_Source, LossDistribution]:
    """The Poisson risks as one source (their events above d, merged), and the sum of their events below d."""
    source, below, layers, throughs = _Source(), [], [], []
    rate1 = rate2 = 0.0
    for freq, impact in specs:
        rate = float(freq["rate"])
        (q0, b), (q1, layer), (q2, through) = _regimes(impact, terms)
        if b is not None:
            below.append(compound({"type": "poisson", "rate": rate * q0}, [b]))
        layers.append((rate * q1, layer))
        throughs.append((rate * q2, through))
        rate1, rate2 = rate1 + rate * q1, rate2 + rate * q2
    source.layer, source.through = _mixed(layers), _mixed(throughs)
    first, second = stats.poisson(rate1), stats.poisson(rate2)
    for n1 in _counts(first):
        for n2 in _counts(second):
            source.states.append((float(first.pmf(n1) * second.pmf(n2)), int(n1), int(n2), None))
    total = add_up(below) if below else nothing()
    total.prob_no_event = float(np.prod([d.prob_no_event for d in below])) if below else 1.0
    return source, total


def _bernoulli_source(freq: Dict[str, Any], impact: Any, terms: Terms) -> _Source:
    p = float(freq["p"])
    source = _Source()
    (q0, b), (q1, source.layer), (q2, source.through) = _regimes(impact, terms)
    quiet = 1.0 - p + p * q0   # no event, or one below d
    if b is not None and quiet > 0:
        source.below["b"] = compound({"type": "bernoulli", "p": p * q0 / quiet}, [b])
    source.states = [(quiet, 0, 0, "b" if "b" in source.below else None), (p * q1, 1, 0, None), (p * q2, 0, 1, None)]
    return source


def _negbin_source(freq: Dict[str, Any], impact: Any, terms: Terms) -> _Source:
    """A Poisson number of events with a gamma rate (shape k, mean m): see above."""
    k, m = float(freq["shape"]), float(freq["rate"])
    source = _Source()
    (q0, b), (q1, source.layer), (q2, source.through) = _regimes(impact, terms)
    theta = m / k
    after = theta / (1.0 + theta * (q1 + q2))   # the gamma's scale given the events above d
    for n1 in _counts(stats.nbinom(k, 1.0 / (1.0 + theta * q1))):
        for n2 in _counts(stats.nbinom(k, 1.0 / (1.0 + theta * q2))):
            n = int(n1 + n2)
            log = (math.lgamma(k + n) - math.lgamma(k) - math.lgamma(n1 + 1) - math.lgamma(n2 + 1)
                   - (k + n) * math.log1p(theta * (q1 + q2)))
            log += (n1 * math.log(theta * q1) if n1 else 0.0) + (n2 * math.log(theta * q2) if n2 else 0.0)
            if b is not None and n not in source.below:
                source.below[n] = compound({"type": "negbin", "shape": k + n, "rate": (k + n) * after * q0}, [b])
            source.states.append((math.exp(log), int(n1), int(n2), n if b is not None else None))
    return source


def _mixture(components: List[Tuple[float, LossDistribution]]) -> LossDistribution:
    """Annual losses, one or another in proportion to the weights."""
    total = sum(w for w, _ in components)
    x = np.concatenate([c.x for _, c in components])
    p = np.concatenate([w / total * c.pmf for w, c in components])
    order = np.argsort(x, kind="stable")
    x, p = x[order], p[order]
    zero = float(p[x == 0].sum())
    mean = sum(w * c.mean for w, c in components) / total
    square = sum(w * (c.var + c.mean ** 2) for w, c in components) / total
    tail = sum(w * c.tail_mean for w, c in components) / total
    x, p = _merge(x, p)
    return LossDistribution(x, p, mean, square - mean ** 2, zero, tail)


def _moved(dist: LossDistribution, v: float) -> LossDistribution:
    """An annual loss plus a certain amount."""
    zero = float(dist.pmf[dist.x + v == 0].sum())
    return LossDistribution(dist.x + v, dist.pmf, dist.mean + v, dist.var, zero,
                            dist.tail_mean + v * max(1.0 - float(dist.pmf.sum()), 0.0))


def _plus(a: LossDistribution, b: LossDistribution) -> LossDistribution:
    """
    The sum of two independent annual losses. A certain amount just moves the other, and both start
    at 0 when they are added, because their least amounts can be likely (an amount kept per event).
    """
    for fixed, other in ((a, b), (b, a)):
        if len(fixed.x) == 1 and fixed.tail_mean == 0 and fixed.var == 0:
            return _moved(other, float(fixed.x[0]))
    first, second = float(a.x[0]), float(b.x[0])
    return _moved(add_up([_moved(a, -first), _moved(b, -second)]), first + second)


def _bears(shift: float, extra: float, terms: Terms) -> Callable[[np.ndarray], np.ndarray]:
    """y -> shift + g(y + extra): what the organisation bears of a year whose layer amounts add up to y."""
    def f(y: np.ndarray) -> np.ndarray:
        total = y + extra
        return shift + total - paid_per_year(total, terms)
    return f


def joint_net(specs: List[Tuple[Dict[str, Any], Any]], terms: Terms, paid_mean: float, gross_mean: float
              ) -> LossDistribution:
    """
    The net annual loss of risks covered by terms per event and per year together (see above).
    `paid_mean` and `gross_mean` are what the insurer pays and the gross on average, exactly, so
    that the mean is exact; NeedsSimulation if there are too many events above d to count.
    """
    d, top = float(terms.get("deductible") or 0.0), _top(terms.get("limit"))
    sources, quiet = [], nothing()
    poisson = [s for s in specs if s[0]["type"] == "poisson"]
    if poisson:
        source, quiet = _poisson_source(poisson, terms)
        sources.append(source)
    for freq, impact in specs:
        if freq["type"] == "bernoulli":
            sources.append(_bernoulli_source(freq, impact, terms))
        elif freq["type"] == "negbin":
            sources.append(_negbin_source(freq, impact, terms))

    # every combination of the sources' states, by (layer counts) and by (through counts, events below)
    pairs: Dict[Tuple, Dict[Tuple, float]] = {}
    combos: List[Tuple[float, Tuple, Tuple]] = [(1.0, (), ())]
    for source in sources:
        combos = _likely([(w * q, ys + (n1,), ks + ((n2, key),))
                          for w, ys, ks in combos for q, n1, n2, key in _likely(source.states, COUNT_EPS)],
                         PAIR_EPS / len(sources))
        if len(combos) > MAX_PAIRS:
            raise NeedsSimulation(TOO_MANY)
    for w, ys, ks in combos:
        pairs.setdefault(ks, {}).setdefault(ys, 0.0)
        pairs[ks][ys] += w
    layer_keys = {ys for inner in pairs.values() for ys in inner}
    if len(layer_keys) > MAX_LAYERS or len(pairs) > MAX_KEPT:
        raise NeedsSimulation(TOO_MANY)

    def summed(parts: List[Part]) -> LossDistribution:
        if not parts:
            return nothing()
        return one_event(parts)

    layers = {ys: summed([s.layer for s, n in zip(sources, ys) for _ in range(n) if s.layer is not None])
              for ys in layer_keys}
    a, limit = float(terms.get("aggregate_deductible") or 0.0), terms.get("aggregate_limit")
    components = []
    for ks, inner in pairs.items():
        n2 = sum(n for n, _ in ks)
        kept = summed([s.through for s, (n, _) in zip(sources, ks) for _ in range(n) if s.through is not None])
        for s, (_, key) in zip(sources, ks):
            if key is not None:
                kept = _plus(kept, s.below[key])
        weight = sum(inner.values())
        mapped = []
        for ys, w in inner.items():
            y = layers[ys]
            shift, extra = d * (sum(ys) + n2), (top * n2 if n2 else 0.0)
            leftover = max(1.0 - float(y.pmf.sum()), 0.0)
            # what is beyond the points is far above D + A (about once in 10^9 years), like stop_loss
            tail = leftover * shift + (y.tail_mean + leftover * (extra - float(limit)) if limit is not None
                                       else leftover * a)
            mapped.append((w, _mapped(y, _bears(shift, extra, terms), tail)))
        components.append((weight, _plus(kept, _mixture(mapped))))
    net = _plus(quiet, _mixture(components))
    zero = float(net.pmf[net.x == 0].sum())
    return LossDistribution(net.x, net.pmf, gross_mean - paid_mean, net.var, zero, net.tail_mean)


def _statistics(dist: LossDistribution, percentiles: Sequence[float]) -> Dict[str, Any]:
    out = dist.statistics(percentiles)
    out.pop("grid_step", None)
    return out


def analytic_policy(specs: Dict[str, Tuple[Dict[str, Any], Any]], policy: Dict[str, Any],
                    gross: Callable[[Tuple[Dict[str, Any], Any]], LossDistribution]
                    ) -> Tuple[LossDistribution, LossDistribution, LossDistribution]:
    """(gross, recovered, net) annual loss of a policy's covered risks, exactly. NeedsSimulation if it cannot."""
    ids = [rid for rid in policy["risk_ids"] if rid in specs]
    total = add_up([gross(specs[rid]) for rid in ids])
    if per_event(policy) and aggregate(policy):
        recovered = add_up([annual_split(specs[rid], policy)[1] for rid in ids])
        _, paid = stop_loss(recovered, policy)
        return total, paid, joint_net([specs[rid] for rid in ids], policy, paid.mean, total.mean)
    if per_event(policy):
        split = [annual_split(specs[rid], policy) for rid in ids]
        return total, add_up([p for _, p in split]), add_up([n for n, _ in split])
    if aggregate(policy):
        net, paid = stop_loss(total, policy)
        return total, paid, net
    # everything covered: nothing is kept
    paid = LossDistribution(total.x, total.pmf, total.mean, total.var, total.prob_no_event, total.tail_mean)
    return total, paid, LossDistribution(np.zeros(1), np.ones(1), 0.0, 0.0, 1.0)


def analytic_block(specs: Dict[str, Tuple[Dict[str, Any], Any]], policies: Sequence[Dict[str, Any]],
                   gross: Callable[[Tuple[Dict[str, Any], Any]], LossDistribution],
                   percentiles: Iterable[float] = DEFAULT_PERCENTILES,
                   appetites: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The report's "insurance" block from the analytic engine (risks independent)."""
    percentiles = tuple(percentiles)
    rows, nets, covered = [], [], set()
    for policy in policies:
        g, paid, net = analytic_policy(specs, policy, gross)
        ids = [rid for rid in policy["risk_ids"] if rid in specs]
        covered.update(ids)
        nets.append(net)
        rows.append(_row(policy, ids, _statistics(g, percentiles), _statistics(paid, percentiles),
                         _statistics(net, percentiles)))
    total_gross = add_up([gross(s) for s in specs.values()])
    total_net = add_up([gross(s) for rid, s in specs.items() if rid not in covered] + nets)
    block = _block(rows, _statistics(total_gross, percentiles), _statistics(total_net, percentiles), "analytic")
    block["total"]["loss_exceedance_curve"] = total_net.exceedance_curve()
    if appetites:
        block["appetite"] = _appetites(appetites, total_net.prob_exceed, _statistics(total_net, percentiles),
                                       total_net.exceedance_curve(), block["total"]["premium"])
    return block


# =========================================================================
# Monte Carlo
# =========================================================================

def simulated_block(policies: Sequence[Dict[str, Any]], losses: Dict[str, np.ndarray],
                    recovered: Dict[str, np.ndarray], percentiles: Iterable[float] = DEFAULT_PERCENTILES,
                    appetites: Optional[List[Dict[str, Any]]] = None, stratified_draws: bool = False,
                    n_trials: Optional[int] = None, seed: Optional[int] = None) -> Dict[str, Any]:
    """
    The report's "insurance" block from simulated years: `losses` are the risks' gross annual
    losses and `recovered` what the per-event terms recover of them, year by year.
    """
    percentiles = tuple(percentiles)
    n = len(next(iter(losses.values())))
    total_gross = np.sum(list(losses.values()), axis=0) if losses else np.zeros(n)
    total_paid = np.zeros(n)
    rows = []
    for policy in policies:
        ids = [rid for rid in policy["risk_ids"] if rid in losses]
        g = np.sum([losses[rid] for rid in ids], axis=0) if ids else np.zeros(n)
        y = np.sum([recovered.get(rid, losses[rid]) for rid in ids], axis=0) if ids else np.zeros(n)
        paid = paid_per_year(y, policy)
        total_paid += paid
        rows.append(_row(policy, ids, loss_statistics(g, percentiles), loss_statistics(paid, percentiles),
                         loss_statistics(g - paid, percentiles)))
    net = total_gross - total_paid
    block = _block(rows, loss_statistics(total_gross, percentiles), loss_statistics(net, percentiles),
                   "monte_carlo")
    block["total"]["loss_exceedance_curve"] = loss_exceedance_curve(net)
    block.update(n_trials=n_trials, seed=seed,
                 net_std_errors=sampling_errors(net, percentiles, stratified_draws=stratified_draws))
    if appetites:
        block["appetite"] = _appetites(appetites, lambda x: float((net > x).mean()),
                                       loss_statistics(net, percentiles), loss_exceedance_curve(net),
                                       block["total"]["premium"])
    return block


# =========================================================================
# The block
# =========================================================================

TERM_FIELDS = ("deductible", "limit", "aggregate_deductible", "aggregate_limit", "premium")


def _row(policy: Dict[str, Any], ids: List[str], gross: Dict[str, Any], recovered: Dict[str, Any],
         net: Dict[str, Any]) -> Dict[str, Any]:
    premium = float(policy.get("premium") or 0.0)
    return {"id": policy["id"], "name": policy["name"], "risk_ids": ids,
            **{f: policy.get(f) for f in TERM_FIELDS}, "terms": describe(policy),
            "gross": gross, "recovered": recovered, "net": net, "net_with_premium": shifted(net, premium),
            # what the insurer is expected to pay per krone of premium; below 1 the cover costs more than it
            # pays on average, which is the price of the smaller tail
            "expected_loss_ratio": recovered["mean"] / premium if premium > 0 else None,
            "cost_of_transfer": premium - recovered["mean"]}


def shifted(stats: Dict[str, Any], amount: float) -> Dict[str, Any]:
    """Figures of an annual loss plus a certain amount (the premium)."""
    out = dict(stats)
    for key, value in stats.items():
        if value is not None and (key in ("mean", "max") or key.startswith(("p", "tvar"))) \
                and key != "prob_any_loss":
            out[key] = value + amount
    if amount > 0:
        out["prob_any_loss"] = 1.0
    return out


def _block(rows: List[Dict[str, Any]], gross: Dict[str, Any], net: Dict[str, Any], engine: str) -> Dict[str, Any]:
    premium = sum(float(r["premium"] or 0.0) for r in rows)
    return {"engine": engine, "version": VERSION, "policies": rows,
            "total": {"gross": gross, "net": net, "premium": premium, "net_with_premium": shifted(net, premium),
                      "recovered_mean": gross["mean"] - net["mean"]}}


def _appetites(appetites: List[Dict[str, Any]], prob_exceed: Callable[[float], float], stats: Dict[str, Any],
               curve: List[Dict[str, float]], premium: float) -> List[Dict[str, Any]]:
    """
    The organisation's appetites (not a unit's), checked against the net total. The premium is a certain cost
    and no loss, so it does not decide the verdict; `breached_with_premium` says what it would be if it did.
    """
    from .appetite import evaluate
    out = []
    for a in appetites:
        if not a.get("business_unit_id"):
            paid = evaluate(a, lambda x: prob_exceed(x - premium) if x > premium else 1.0, stats, [])
            out.append({**evaluate(a, prob_exceed, stats, curve), "breached_with_premium": paid["breached"]})
    return out
