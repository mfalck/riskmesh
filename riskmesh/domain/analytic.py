"""
Analytic (numerical) engine: compound-loss distributions via FFT, without simulation.

For one risk the annual loss is S = X_1 + ... + X_N, with N the number of
events (Poisson, negative binomial or Bernoulli) and X the loss per event.
In Fourier space the compound distribution has a closed form, e.g.
exp(lambda * (phi_X - 1)) for a Poisson number of events, and independent
risks (a business unit, the total) are added by multiplying transforms.
How this is done on grids, and how its accuracy is checked, is described in
compound.py.

The stated accuracy: mean and standard deviation are exact, and every
percentile is within 0.5% of the exact amount - or, where the curve is so flat
that the amount is not well-defined, its exceedance probability is within 1%
of the right one. Each result is checked while it is calculated. If the
accuracy cannot be reached, AccuracyError (a ValidationError) is raised and says
for which risk or sum; Monte Carlo can be used instead. The same input always
gives exactly the same output.

Risks are independent of each other. Within one event, a risk's consequences
for several services and customers share one outage duration (common shock,
see consequences.py); that is part of the event's loss distribution, so the
method above still applies unchanged.
"""

import json
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .compound import POINTS, TOLERANCE, AccuracyError, LossDistribution, add_up, compound
from .consequences import Severity
from .risk_model import DEFAULT_PERCENTILES, consequence_report, term_index

__all__ = ["TOLERANCE", "AccuracyError", "LossDistribution", "aggregate", "analyse", "annual_loss"]

DEFAULT_POINTS = POINTS        # points on each grid (part of a run's settings)
ENGINE_VERSION = "analytic-3"  # bump when results change, so stored runs are not reused

Spec = Tuple[Dict[str, Any], Any]  # (frequency, impact spec or Severity)


def _specs(risk: Dict[str, Any], residual: bool) -> Spec:
    freq = (residual and risk.get("residual_frequency")) or risk["frequency"]
    sev = Severity.from_risk(risk, residual)
    return freq, (sev if sev.has_consequences else sev.impact)


@lru_cache(maxsize=256)
def _annual_loss(key: str) -> LossDistribution:
    freq, impact, duration, terms, share = json.loads(key)
    return compound(freq, Severity(impact, duration, terms, share).parts())


def annual_loss(spec: Spec) -> LossDistribution:
    """The annual loss of one risk. The latest ones are remembered: the same risk is in many sums."""
    freq, impact = spec
    parts = ([impact.impact, impact.duration, impact.terms, impact.share] if isinstance(impact, Severity)
             else [impact, None, [], 1.0])
    return _annual_loss(json.dumps([freq, *parts], sort_keys=True))


def _named(name: str, calculate: Callable[..., LossDistribution], *args: Any) -> LossDistribution:
    """Says what could not be calculated accurately, not only that something could not."""
    try:
        return calculate(*args)
    except AccuracyError as e:
        raise AccuracyError(f"The analytic engine cannot calculate {name}: {e}. Use Monte Carlo instead.") from e


def aggregate(specs: Sequence[Spec]) -> LossDistribution:
    """Distribution of the sum of independent risks given as (frequency, impact) pairs."""
    losses = [_named("the annual loss of a risk", annual_loss, spec) for spec in specs]
    return _named("the sum of the risks", add_up, losses)


@lru_cache(maxsize=2048)
def _capped_customer(key: str) -> Tuple[float, float]:
    """(what the annual cap takes off the expected penalties, the chance of a year above it) for one customer."""
    parts, cap = json.loads(key)
    dist = aggregate([(freq, Severity(None, duration, terms, share)) for freq, duration, terms, share in parts])
    leftover = max(1.0 - float(dist.pmf.sum()), 0.0)
    capped = float(np.dot(np.minimum(dist.x, cap), dist.pmf)) + leftover * cap
    return max(dist.mean - capped, 0.0), dist.prob_exceed(cap * (1 + 1e-6))


CAP_MATTERS = 0.001   # the chance in a year of penalties above an annual cap from which it is worth simulating


def annual_caps(risks: Dict[str, Dict[str, Any]], residual: bool = True) -> List[Dict[str, Any]]:
    """
    Per customer with an annual penalty cap: what the cap takes off the expected loss and the chance that a
    year's penalties are above it, exact for independent risks. The cap joins the risks that cause penalties to
    the customer, so the distribution of the total takes a simulation (see binding_caps).
    """
    severities, info = term_index(risks, residual)
    out = []
    for key, i in info.items():
        if i.get("annual_cap") is None:
            continue
        parts = []
        for rid, sev in severities.items():
            own = sev.only([key])
            if own.terms:
                r = risks[rid]
                freq = (residual and r.get("residual_frequency")) or r["frequency"]
                parts.append([freq, own.duration, own.terms, own.share])
        parts.sort(key=lambda p: json.dumps(p, sort_keys=True))
        reduction, chance = _capped_customer(json.dumps([parts, float(i["annual_cap"])], sort_keys=True))
        out.append({"id": i["id"], "name": i["name"], "reduction": reduction, "chance": chance})
    return out


def binding_caps(risks: Dict[str, Dict[str, Any]], residual: bool = True) -> List[str]:
    """The customers whose annual penalty cap matters: the exact engine cannot take it off the totals."""
    return sorted(c["name"] for c in annual_caps(risks, residual) if c["chance"] > CAP_MATTERS)


def _descendants(units: Dict[str, Dict[str, Any]], unit_id: str) -> List[str]:
    children: Dict[Optional[str], List[str]] = {}
    for uid, u in units.items():
        children.setdefault(u.get("parent_id"), []).append(uid)
    out, stack = [], [unit_id]
    while stack:
        cur = stack.pop()
        if cur not in out:
            out.append(cur)
            stack.extend(children.get(cur, []))
    return out


def analyse(risks: Dict[str, Dict[str, Any]], business_units: Dict[str, Dict[str, Any]],
            residual: bool = True,
            percentiles: Iterable[float] = DEFAULT_PERCENTILES,
            appetites: Optional[List[Dict[str, Any]]] = None,
            correlated: int = 0, objectives: Optional[List[Dict[str, Any]]] = None,
            tick: Optional[Callable[[], None]] = None, vary_drivers: bool = False,
            correlations: Optional[Sequence[Tuple[str, str, float]]] = None,
            copula: Any = None) -> Dict[str, Any]:
    """
    Same report structure as the Monte Carlo SimulationResult.report(),
    plus `engine` and grid information. The analytic engine adds up
    independent risks; `correlated` (the number of correlation pairs among
    these risks) is only reported, as a warning that Monte Carlo is needed. `tick`
    is called after each risk and each sum, and can raise an exception to stop.

    vary_drivers: the drivers' variation from year to year counts too, still without simulation
    (conditional.py): the risks of a driver have their bad years together. Otherwise only the
    drivers' levels count (as in a closing). With vary_drivers, `correlations` (risk a, risk b,
    coefficient) count as well, as in Monte Carlo (conditional.py); then `correlated` is not needed.
    `copula` (dependence.Copula, default Gaussian) joins the correlated risks' bad years (with vary_drivers).
    """
    from .conditional import Joint
    percentiles = tuple(percentiles)
    specs = {rid: _specs(r, residual) for rid, r in risks.items()}
    joint: Optional[Joint] = None
    if vary_drivers:
        try:
            joint = Joint(risks, residual, correlations or (), copula)
        except AccuracyError as e:
            what = "the drivers' variation and the correlations" if correlations else "the drivers' variation"
            raise AccuracyError(f"The analytic engine cannot include {what}: {e}. Use Monte Carlo instead.") from e
        if not joint.dependent:
            joint = None
    losses = {}
    for rid, r in risks.items():
        name = f"the annual loss of '{r['name']}'"
        losses[rid] = _named(name, joint.annual_loss, rid) if joint else _named(name, annual_loss, specs[rid])
        if tick:
            tick()

    per_risk = []
    standalone_p99 = 0.0
    for rid, r in risks.items():
        s = losses[rid].statistics(percentiles)
        standalone_p99 += s["p99"]
        per_risk.append({"id": rid, "name": r["name"], "business_unit_id": r.get("business_unit_id"), **s})
    per_risk.sort(key=lambda r: r["mean"], reverse=True)

    # The same set of risks often appears several times (a unit without children has
    # own == rolled-up; the top unit usually equals the total), so compute each set once.
    cache: Dict[frozenset, LossDistribution] = {}

    def dist_of(risk_ids: Iterable[str]) -> LossDistribution:
        key = frozenset(risk_ids)
        if key not in cache:
            cache[key] = (_named(f"the sum of {len(key)} risks", joint.total, key) if joint else
                          _named(f"the sum of {len(key)} risks", add_up, [losses[rid] for rid in sorted(key)]))
            if tick:
                tick()
        return cache[key]

    by_unit: Dict[Optional[str], List[str]] = {}
    for rid, r in risks.items():
        by_unit.setdefault(r.get("business_unit_id"), []).append(rid)
    per_unit = []
    for uid, u in business_units.items():
        own = by_unit.get(uid, [])
        rolled = [rid for sub in _descendants(business_units, uid) for rid in by_unit.get(sub, [])]
        per_unit.append({
            "id": uid, "name": u["name"], "parent_id": u.get("parent_id"),
            "own": dist_of(own).statistics(percentiles),
            "rolled_up": dist_of(rolled).statistics(percentiles),
        })

    total = dist_of(risks.keys())
    total_stats = total.statistics(percentiles)
    report: Dict[str, Any] = {
        "engine": "analytic",
        "n_trials": None,
        "seed": None,
        "grid_points": DEFAULT_POINTS,
        "total": total_stats,
        "diversification_benefit_p99": standalone_p99 - total_stats["p99"],
        "loss_exceedance_curve": total.exceedance_curve(),
        "risks": per_risk,
        "business_units": per_unit,
    }
    if joint and joint.describe_failures():
        report["failures"] = {"groups": joint.describe_failures(),
                              "note": "Controls that fail in the same year are included, without simulation: every "
                                      "combination of failures, by how likely it is."}
    if joint and joint.describe():
        report["drivers"] = {"varying": True, "groups": joint.describe(),
                             "note": "The drivers' variation from year to year is included, without simulation: "
                                     "each group of drivers is integrated over its shocks."}
    severities, info = term_index(risks, residual)
    if info:  # the consequences per customer / service, each summed over the risks that cause them
        stats_by_key = {}
        for key in info:
            parts = [(specs[rid][0], sev.only([key])) for rid, sev in severities.items()
                     if any(t["key"] == key for t in sev.terms)]
            dist = aggregate(parts)
            stats_by_key[key] = dist.statistics(percentiles)
            cap = info[key].get("annual_cap")
            if cap is not None:   # the customer's penalties in a year, at most the cap: exact on the points
                from .insurance import _mapped
                leftover = max(1.0 - float(dist.pmf.sum()), 0.0)
                def at_most(x: np.ndarray, c: float = float(cap)) -> np.ndarray:
                    return np.minimum(x, c)
                stats_by_key[key]["capped"] = _mapped(dist, at_most, leftover * cap).statistics(percentiles)
        report["consequences"] = consequence_report(stats_by_key, info)
    if joint and joint.components:
        report["correlation"] = {"applied": True, "pair_count": len(joint.pairs), "groups": joint.describe_correlations(),
                                 "adjusted": joint.adjusted,
                                 "pairs": [{"risk_a_id": a, "risk_b_id": b, "coefficient": rho,
                                            "achieved": joint.loss_correlation(a, b)} for a, b, rho in joint.pairs],
                                 "note": "The correlations are included, without simulation: the risks' bad luck is "
                                         "written as common factors, which are integrated over."}
        copula_note = joint.copula_note()
        if copula_note:   # only then, so reports of the Gaussian copula are as they were
            report["correlation"]["copula"] = {**joint.copula.as_dict(), "name": joint.copula.name()}
            report["correlation"]["note"] += " " + copula_note
    elif correlated:
        report["correlation"] = {"applied": False, "pair_count": correlated,
                                 "note": "The analytic engine treats risks as independent; "
                                         "use Monte Carlo to apply the correlations."}
    if appetites:
        from .appetite import evaluate
        report["appetite"] = []
        for a in appetites:
            unit = a.get("business_unit_id")
            dist = dist_of([rid for sub in _descendants(business_units, unit) for rid in by_unit.get(sub, [])]
                           if unit else risks.keys())
            report["appetite"].append(evaluate(a, dist.prob_exceed, dist.statistics(percentiles),
                                               dist.exceedance_curve()))
    if objectives:
        from .objectives import evaluate as evaluate_objective
        report["objectives"] = []
        for o in objectives:
            ids = [rid for rid in o["risk_ids"] if rid in risks]
            dist = dist_of(ids)
            report["objectives"].append(evaluate_objective(o, dist.statistics(percentiles), dist.prob_exceed,
                                                           dist.exceedance_curve(), len(ids)))
    return report
