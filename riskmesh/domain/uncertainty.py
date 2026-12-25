"""
The uncertainty of the inputs, carried through to the figures.

An estimate is not known exactly. Each risk's frequency and loss per event get a factor of uncertainty
k: the true value is, with 90% probability, between the estimate divided by k and the estimate times k
(a lognormal factor with median 1). Where k comes from (the source of the estimate, an interval from
calibration, or a value of the risk's own) is decided by the caller; see `factors`.

The errors of the estimates are not independent. Estimates made by the same expert, in the same workshop or
from the same benchmark (the risk's `estimate_basis`) are wrong together when that basis is wrong, and all
estimates of one organisation share some of the same bias. So a risk's error is drawn as

    z = sqrt(common) * z_all + sqrt(shared) * z_basis + sqrt(1 - common - shared) * z_own

(a risk with no basis puts the `shared` part on its own error), by default common 0.25 and shared 0.5: two
risks of one basis have errors correlated 0.75, two of different bases 0.25. Treating the errors as
independent would make them cancel out in the total and its range far too narrow. Frequency and loss are
drawn apart in the same way.

The figures are worked out for many draws of these factors, each exactly with the analytic engine (the
risks added up as independent), and reported as ranges: the 5%, 50% and 95% of what the draws give,
beside today's figure. There is no simulation in a draw, so the whole range is from the inputs. The
draws are Latin hypercube samples with a seed, so the same data and seed give the same ranges.

To be quick a frequency factor is taken from 20 levels (the middles of 20 equally likely slices), so
each risk's annual loss is calculated at most 20 times; a loss factor stretches that distribution
exactly (k times the loss per event is k times the annual loss) and costs nothing.
"""

import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats as sps

from . import analytic
from .compound import LossDistribution, add_up
from .decisions import apply_effect

SOURCES = ("data", "elicitation", "judgement")
DEFAULT_FACTORS = {"data": 1.5, "elicitation": 2.0, "judgement": 3.0}  # the 90% interval: estimate ÷k to ×k
Z90 = 1.6448536269514722
LEVELS = 20
DRAWS = 100
COMMON = 0.25   # the share of an estimate's error that all estimates share
SHARED = 0.5    # the share that estimates of the same basis (expert, workshop, benchmark) share
FIGURES = ("mean", "p50", "p80", "p90", "p99", "tvar99")


def factors(risk: Dict[str, Any], calibrated: Optional[Tuple[float, float]] = None) -> Dict[str, Any]:
    """
    The two factors of one risk and where each comes from: the risk's own value (`estimate_uncertainty`),
    else for the frequency an interval from calibration with incidents (low, high), else the source of
    the estimate (`estimate_source`; none counts as judgement).
    """
    own = risk.get("estimate_uncertainty") or {}
    source = risk.get("estimate_source")
    default = DEFAULT_FACTORS.get(source or "judgement", DEFAULT_FACTORS["judgement"])
    by = f"source: {source}" if source else "no source given (counted as judgement)"
    out: Dict[str, Any] = {}
    for what in ("frequency", "loss"):
        if own.get(what):
            out[what], out[f"{what}_from"] = float(own[what]), "the risk's own value"
        elif what == "frequency" and calibrated and 0 < calibrated[0] < calibrated[1] \
                and math.sqrt(calibrated[1] / calibrated[0]) < default:
            # the incidents narrow it: the calibrated 90% interval. Where they do not (few or no incidents),
            # the source of the estimate decides
            out[what] = max(math.sqrt(calibrated[1] / calibrated[0]), 1.05)
            out[f"{what}_from"] = "calibration with incidents"
        else:
            out[what], out[f"{what}_from"] = default, by
    return out


def _stretched(dist: LossDistribution, k: float) -> LossDistribution:
    """The annual loss with every loss k times larger: the same probabilities at k times the amounts."""
    return LossDistribution(dist.x * k, dist.pmf, dist.mean * k, dist.var * k * k, dist.prob_no_event,
                            dist.tail_mean * k)


def _figures(dist: LossDistribution) -> Dict[str, float]:
    return {"mean": dist.mean, "p50": dist.quantile(0.5), "p80": dist.quantile(0.8), "p90": dist.quantile(0.9),
            "p99": dist.quantile(0.99), "tvar99": dist.tvar(0.99)}


def basis_of(risk: Dict[str, Any]) -> Optional[str]:
    """The shared basis of a risk's estimates, compared without case or surrounding spaces."""
    b = str(risk.get("estimate_basis") or "").strip().casefold()
    return b or None


def propagate(risks: Dict[str, Dict[str, Any]], uncertainty: Dict[str, Dict[str, Any]],
              appetites: Sequence[Dict[str, Any]] = (), draws: int = DRAWS, seed: int = 42,
              tick: Optional[Callable[[int], None]] = None, common: float = COMMON,
              shared: float = SHARED, units: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """
    risks: engine risk dicts (their figures after controls are used). uncertainty: per risk id, the
    output of `factors`. appetites: those of all the risks, and those of a unit when the `units` (by id, with
    their parent_id) are given: a unit's is checked against the risks of it and the units below it. common, shared: the shares of an
    estimate's error that all estimates, and those of the same basis, have in common (0 and 0: independent).
    Returns today's figures, the ranges, and per appetite the share of the draws in which it is breached.
    `tick` is called with the number of draws done, and can raise an exception to stop.
    """
    from .appetite import evaluate
    if not 20 <= draws <= 5_000:
        raise ValueError("draws must be between 20 and 5,000.")
    if not (0 <= common <= 1 and 0 <= shared <= 1 and common + shared <= 1):
        raise ValueError("The common and shared parts of the errors must be from 0 to 1, and at most 1 together.")
    order = sorted(risks)
    scope_of: Dict[Optional[str], List[int]] = {None: list(range(len(order)))}   # by unit: where its risks are
    for uid in {str(a["business_unit_id"]) for a in appetites if a.get("business_unit_id")}:
        below = set(analytic._descendants(units, uid)) | {uid} if units else set()
        scope_of[uid] = [i for i, rid in enumerate(order) if risks[rid].get("business_unit_id") in below]
    checked = [a for a in appetites if scope_of[a.get("business_unit_id")]]
    rng = np.random.default_rng(seed)
    n = len(order)
    bases = sorted({b for rid in order if (b := basis_of(risks[rid])) is not None})
    group = np.array([bases.index(b) if (b := basis_of(risks[rid])) is not None else -1 for rid in order],
                     dtype=int)

    def lhs(rows: int) -> np.ndarray:  # one normal per draw, one in each of `draws` equal slices, shuffled
        if rows == 0:
            return np.zeros((0, draws))
        u = (rng.permuted(np.tile(np.arange(draws), (rows, 1)), axis=1) + rng.random((rows, draws))) / draws
        return sps.norm.ppf(u)

    def errors() -> np.ndarray:
        """Per risk and draw, the standard normal error of its estimate: common, shared and its own part."""
        z_all, z_basis, z_own = lhs(1)[0], lhs(len(bases)), lhs(n)
        own = np.where(group >= 0, 1.0 - common - shared, 1.0 - common)
        z = math.sqrt(common) * z_all[None, :] + np.sqrt(own)[:, None] * z_own
        if bases:
            z = z + np.where((group >= 0)[:, None], math.sqrt(shared) * z_basis[np.maximum(group, 0)], 0.0)
        return z

    u_freq = sps.norm.cdf(errors())
    loss_z = errors()
    level_of = np.minimum((u_freq * LEVELS).astype(int), LEVELS - 1)
    level_z = sps.norm.ppf((np.arange(LEVELS) + 0.5) / LEVELS)

    today = {rid: analytic.annual_loss(analytic._specs(risks[rid], True)) for rid in order}
    at_level: Dict[Tuple[str, int], LossDistribution] = {}

    def annual(i: int, rid: str, d: int) -> LossDistribution:
        level = int(level_of[i, d])
        key = (rid, level)
        if key not in at_level:
            sigma = math.log(uncertainty[rid]["frequency"]) / Z90
            k = math.exp(sigma * level_z[level])
            moved = apply_effect(risks[rid], 1.0 - k, 0.0)  # a reduction of 1 - k: the frequency times k
            at_level[key] = analytic.annual_loss(analytic._specs(moved, True))
        dist = at_level[key]
        sigma = math.log(uncertainty[rid]["loss"]) / Z90
        return _stretched(dist, math.exp(sigma * loss_z[i, d]))

    base_dist = add_up([today[rid] for rid in order])
    base = _figures(base_dist)
    results: Dict[str, List[float]] = {f: [] for f in FIGURES}
    breached = [0] * len(checked)
    chance = [[0.0] * len(a.get("points") or []) for a in checked]

    def verdicts(total: LossDistribution, parts: List[LossDistribution]) -> List[Dict[str, Any]]:
        """Each appetite held against these losses of the risks."""
        dists = {u: total if len(scope_of[u]) == len(order) else add_up([parts[i] for i in scope_of[u]])
                 for u in {a.get("business_unit_id") for a in checked}}
        stats = {u: dist.statistics() for u, dist in dists.items()}
        return [evaluate(a, dists[a.get("business_unit_id")].prob_exceed, stats[a.get("business_unit_id")], [])
                for a in checked]
    for d in range(draws):
        parts = [annual(i, rid, d) for i, rid in enumerate(order)]
        dist = add_up(parts)
        for f, v in _figures(dist).items():
            results[f].append(v)
        for j, hit in enumerate(verdicts(dist, parts)):
            breached[j] += hit["breached"]
            for i, p in enumerate(hit["points"]):
                chance[j][i] += p["actual"] / draws
        if tick:
            tick(d + 1)

    ranges = {f: {"today": base[f], "p5": float(np.percentile(v, 5)), "p50": float(np.percentile(v, 50)),
                  "p95": float(np.percentile(v, 95))} for f, v in results.items()}
    now = verdicts(base_dist, [today[rid] for rid in order])
    # `points`: the chance of a loss above each limit, over what the estimates allow (the draws' average)
    appetite = [{"id": a["id"], "name": a["name"], "breached_today": now[j]["breached"],
                 "share_breached": breached[j] / draws,
                 "points": [{"loss": p["loss"], "tolerance": p["tolerance"], "actual": p["actual"],
                             "with_uncertainty": chance[j][i]} for i, p in enumerate(now[j]["points"])]}
                for j, a in enumerate(checked)]
    notes = []
    if draws < 200:
        notes.append(f"With {draws} draws the 5% and 95% of each range are approximate (another seed moves them "
                     "by up to a fifth); use more draws for a figure to rely on.")
    width = ranges["p99"]["p95"] / ranges["p99"]["p5"] if ranges["p99"]["p5"] > 0 else None
    if width:
        notes.append(f"The P99 is between {width ** 0.5:.1f} times lower and higher than its middle with 90% "
                     "probability, from the uncertainty of the estimates alone.")
    for a in appetite:
        if 0.5 < a["share_breached"] <= 0.95:
            notes.append(f"'{a['name']}' is breached in {a['share_breached']:.0%} of the draws: a breach is more likely "
                         "than not.")
        elif 0.05 <= a["share_breached"] <= 0.5:
            notes.append(f"'{a['name']}' is breached in {a['share_breached']:.0%} of the draws: within what the "
                         "estimates allow, the figures cannot say whether it is kept. Narrow the estimates that "
                         "matter most (see the sensitivity of each input) before deciding on it.")
    unsourced = sorted(risks[rid]["name"] for rid in order
                       if any(str(uncertainty[rid][f"{w}_from"]).startswith("no source") for w in ("frequency", "loss")))
    if unsourced:
        notes.append(f"{len(unsourced)} of {n} risks have no source for their estimates and count as judgement "
                     f"(×{DEFAULT_FACTORS['judgement']:g}).")
    no_basis = int((group < 0).sum())
    if no_basis and shared:
        notes.append(f"{no_basis} of {n} risks have no basis for their estimates (the expert, workshop or "
                     "benchmark they come from), so only the part all estimates share ties them to the others. "
                     "Give the basis to widen the range where estimates are wrong together.")
    return {"draws": draws, "seed": seed, "figures": ranges, "appetite": appetite, "notes": notes,
            "errors": {"common": common, "shared": shared, "bases": len(bases), "without_basis": no_basis},
            "risks": [{"id": rid, "name": risks[rid]["name"], "basis": risks[rid].get("estimate_basis"),
                       **uncertainty[rid]} for rid in order],
            "note": f"Exact in each draw (analytic engine), the risks added up as independent. The errors of the "
                    f"estimates are not: {common:.0%} of each is shared by all estimates and {shared:.0%} by "
                    "those of the same basis. The whole range is from the inputs, none from simulation."}
