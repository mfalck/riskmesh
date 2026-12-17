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
  recovered per event, which the analytic engine does not have: `NeedsSimulation`.
- Monte Carlo: each simulated event's recovery under the per-event terms is summed per year
  (risk_model.RECOVERED, reordered together with the losses when risks are correlated), and the
  aggregate terms act on that sum. Everything is exact up to the sampling error.

Both are compared in tests/test_insurance.py and tests/test_known_answers.py.
"""

import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .compound import LossDistribution, Part, _log_pgf, add_up, compound, fixed_part, one_event
from .consequences import Severity
from .errors import ValidationError
from .models import POLICY_STATUSES  # noqa: F401  (re-exported)
from .risk_model import DEFAULT_PERCENTILES, loss_exceedance_curve, loss_statistics, sampling_errors

VERSION = "insurance-1"   # part of a run's inputs: bump when the figures change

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


def _statistics(dist: LossDistribution, percentiles: Sequence[float]) -> Dict[str, Any]:
    out = dist.statistics(percentiles)
    out.pop("grid_step", None)
    return out


def analytic_policy(specs: Dict[str, Tuple[Dict[str, Any], Any]], policy: Dict[str, Any],
                    gross: Callable[[Tuple[Dict[str, Any], Any]], LossDistribution]
                    ) -> Tuple[LossDistribution, LossDistribution, LossDistribution]:
    """(gross, recovered, net) annual loss of a policy's covered risks, exactly. NeedsSimulation if it cannot."""
    ids = [rid for rid in policy["risk_ids"] if rid in specs]
    if per_event(policy) and aggregate(policy):
        raise NeedsSimulation(f"the policy '{policy['name']}' has terms per event and per year")
    total = add_up([gross(specs[rid]) for rid in ids])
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
                                       total_net.exceedance_curve())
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
                                       loss_statistics(net, percentiles), loss_exceedance_curve(net))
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
               curve: List[Dict[str, float]]) -> List[Dict[str, Any]]:
    """The organisation's appetites (not a unit's), checked against the net total."""
    from .appetite import evaluate
    return [evaluate(a, prob_exceed, stats, curve) for a in appetites if not a.get("business_unit_id")]
