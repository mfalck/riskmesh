"""
What a report's tail figures can bear: whether enough years were simulated, what each risk's tail rests on, and
assumptions that do not fit together. Nothing here changes a figure; each warning says what to do about it.

The tail of a risk is the loss per event beyond what the estimate states. It is

* `fitted`: a generalised Pareto tail fitted to observed losses (calibration.fit_tail) and still as it was applied;
* `entered`: the same form, with figures someone has entered or changed since;
* `assumed`: that of the distribution chosen, e.g. a lognormal through two points. Data can stand behind the points,
  not behind what is above them;
* `bounded`: none, since the loss has a highest value (PERT, uniform, fixed).

Also a fitted tail is an extrapolation above the largest loss it was fitted to.
"""

import json
import math
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .risk_model import BATCHES, build_impact_distribution

FITTED, ENTERED, ASSUMED, BOUNDED = "fitted", "entered", "assumed", "bounded"
ORDER = (ASSUMED, ENTERED, FITTED, BOUNDED)      # a risk with several losses counts as the first of these it has
Z90 = 1.645
WIDE = 0.10            # a 90% interval wider than this share of the figure, to each side, is said
MAX_YEARS = 1_000_000
TAIL_FIGURES = (("p99", "P99"), ("tvar99", "TVaR 99"))
# the fewest years whose batches each have 5 years in the worst 1% (risk_model.sampling_errors)
FEWEST_YEARS = int(BATCHES * 5 / 0.01)


def _warning(kind: str, text: str, risks: Sequence[str] = ()) -> Dict[str, Any]:
    return {"kind": kind, "text": text, "risks": list(risks)}


def names(items: Iterable[str], most: int = 5) -> str:
    """The first of the names, and how many more there are, as (+2)."""
    all_ = list(items)
    return ", ".join(all_[:most]) + (f" (+{len(all_) - most})" if len(all_) > most else "")


# -- the simulation -------------------------------------------------------------------------------------------------

def simulated_years(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Whether a Monte Carlo report has years enough for its P99 and TVaR 99. An exact one has nothing to say."""
    if "total_std_errors" not in report:
        return []
    years, total, errors = int(report["n_trials"]), report["total"], report["total_std_errors"]
    if years < FEWEST_YEARS:
        return [_warning("too_few_years", (
            f"P99 and TVaR 99 rest on about {max(round(years / 100), 1)} of {years:,} simulated years, too few to say how "
            f"exact they are. Simulate at least {FEWEST_YEARS:,} years, or use the analytic engine."))]
    out = []
    for key, label in TAIL_FIGURES:
        if not errors.get(key) or not total.get(key):
            continue
        width = Z90 * errors[key] / abs(total[key])
        if width > WIDE:
            how = (f"Four times as many years ({4 * years:,}) would halve that." if 4 * years <= MAX_YEARS
                   else "The analytic engine has no such error.")
            out.append(_warning("imprecise", f"{label} is only exact to within {width:.0%} (90% interval, from the "
                                             f"simulation alone). {how}"))
    return out


# -- the tail of the loss per event -----------------------------------------------------------------------------------

def _losses(spec: Any) -> List[Dict[str, Any]]:
    """The single distributions a loss is made of: its parts, or itself."""
    if not isinstance(spec, dict) or spec.get("dist") == "spliced":
        return [spec] if isinstance(spec, dict) else []
    parts = [spec.get("primary"), spec.get("secondary"), *(
        p.get("impact") for p in spec.get("parts") or [] if isinstance(p, dict))]
    inner = [x for p in parts if p for x in _losses(p)]
    return inner or [spec]


def _distribution(spec: Dict[str, Any]) -> Any:
    try:
        return build_impact_distribution(spec)
    except (ValueError, TypeError, KeyError):
        return None


@lru_cache(maxsize=10_000)
def _shape(spec: str) -> Tuple[bool, bool]:
    """Of one distribution (as JSON): whether it has a highest value, and whether its variance is infinite. Remembered,
    since a report's checks are made each time it is shown."""
    one = json.loads(spec)
    dist = _distribution(one)
    endless = dist is not None and hasattr(dist, "var") and not math.isfinite(float(dist.var()))
    return math.isfinite(_highest(one)), endless


def _highest(spec: Dict[str, Any]) -> float:
    if spec.get("dist") == "fixed":
        return float(spec.get("value") or 0.0)
    dist = _distribution(spec)
    return float(dist.support()[1]) if dist is not None and hasattr(dist, "support") else math.inf


def infinite_variance(spec: Dict[str, Any]) -> bool:
    """Whether a part of the loss has a tail so heavy that its variance is infinite."""
    return any(_shape(json.dumps(one, sort_keys=True))[1] for one in _losses(spec))


def tail_basis(spec: Dict[str, Any], fitted: bool = False) -> str:
    """What the tail of a loss rests on. fitted: the loss is as a calibration applied it."""
    found = set()
    for one in _losses(spec):
        if one.get("dist") == "spliced":
            found.add(FITTED if fitted else ENTERED)
        else:
            found.add(BOUNDED if _shape(json.dumps(one, sort_keys=True))[0] else ASSUMED)
    return next((b for b in ORDER if b in found), ASSUMED)


def tails(risks: Sequence[Dict[str, Any]], means: Dict[str, float]) -> Dict[str, Any]:
    """
    risks: {"id", "name", "impact", "fitted"}. means: each risk's expected loss a year in the report. Per risk what its
    tail rests on, and per basis how many risks and how much of the expected loss.
    """
    rows = [{"id": r["id"], "name": r["name"], "basis": tail_basis(r["impact"], r["fitted"]),
             "expected_loss": means[r["id"]]} for r in risks if r["id"] in means]
    whole = sum(abs(r["expected_loss"]) for r in rows)
    by = {b: {"risks": sum(r["basis"] == b for r in rows),
              "share_of_expected_loss": sum(abs(r["expected_loss"]) for r in rows if r["basis"] == b) / whole
              if whole else 0.0} for b in ORDER}
    rows.sort(key=lambda r: -r["expected_loss"])
    return {"risks": rows, "by_basis": by}


def thin_tails(risks: Sequence[Dict[str, Any]], enough: int) -> List[Dict[str, Any]]:
    """risks: {"name", "exceedances": losses above the threshold that a fitted tail in use rests on, or None}."""
    thin = [r for r in risks if r["exceedances"] is not None and r["exceedances"] < enough]
    if not thin:
        return []
    listed = [f"{r['name']} ({r['exceedances']})" for r in thin]
    return [_warning("thin_tail", (
        f"The tail of the loss is fitted to fewer than {enough} losses above its threshold, so P99 and TVaR 99 are more "
        f"uncertain than they look: {names(listed)}. Calibrate again when more "
        "losses are recorded."), [r["name"] for r in thin])]


# -- one loss counted more than once ----------------------------------------------------------------------------------

def double_counts(risks: Sequence[Dict[str, Any]], means: Dict[str, float],
                  same: Iterable[Iterable[str]]) -> List[Dict[str, Any]]:
    """
    risks: {"id", "name"}, those in the report. means: each risk's expected loss a year there. same: sets of risk ids
    that may describe one loss; sets with a risk in common are taken together. At least the largest risk of each is a
    loss of its own, so the others are the most that can be counted twice.
    """
    name = {r["id"]: r["name"] for r in risks}
    together: List[Set[str]] = []
    for ids in same:
        found = {i for i in ids if i in name}
        if len(found) < 2:
            continue
        found = found.union(*(t for t in together if t & found))
        together = [t for t in together if not t & found] + [found]
    if not together:
        return []
    losses = {i: max(means.get(i, 0.0), 0.0) for i in name}
    twice = {id(t): sum(losses[i] for i in t) - max(losses[i] for i in t) for t in together}
    together.sort(key=lambda t: (-twice[id(t)], min(name[i] for i in t)))
    listed = [" + ".join(sorted((name[i] for i in t), key=str.casefold)) for t in together]
    return [_warning("double_count", (
        f"May be the same loss, but all are counted: {names(listed)}. Up to {sum(twice.values()):,.0f} of the expected "
        f"loss of {sum(losses.values()):,.0f} a year is then counted twice, and P99 and TVaR 99 are too high. Merge "
        "them, or correct their scenarios if they are different losses."), listed)]


# -- assumptions that do not fit together -----------------------------------------------------------------------------

def contradictions(risks: Sequence[Dict[str, Any]], pairs: Sequence[Tuple[str, str, float]],
                   varying: Dict[str, Set[str]], copula: Dict[str, Any], dependence_included: Optional[bool] = None,
                   ) -> List[Dict[str, Any]]:
    """
    risks: {"id", "name", "impact", "frequency", "most_in_a_year": the most events recorded within a year}.
    pairs: the correlations. varying: per risk the drivers it follows that vary from year to year. copula: as
    Copula.as_dict(). dependence_included: whether the report's figures have the correlations.
    """
    out, name = [], {r["id"]: r["name"] for r in risks}
    heavy = [r["name"] for r in risks if infinite_variance(r["impact"])]
    if heavy:
        out.append(_warning("infinite_variance", (
            "The loss per event has a tail so heavy that its variance is infinite, so P99 and TVaR 99 hang on a few extreme "
            f"losses, and a simulation gives other figures with another seed: {names(heavy)}. Cap the loss at what "
            "can be lost."), heavy))
    twice = [r["name"] for r in risks if (r.get("frequency") or {}).get("type") == "bernoulli" and r["most_in_a_year"] > 1]
    if twice:
        out.append(_warning("at_most_once", (
            f"Estimated to happen at most once a year, but recorded more than once within a year: {names(twice)}. Give a "
            "rate instead of a probability."), twice))
    both = [f"{name[a]} / {name[b]}" for a, b, rho in pairs
            if rho > 0 and a in name and b in name and varying.get(a, set()) & varying.get(b, set())]
    if both:
        out.append(_warning("joined_twice", (
            f"Joined both by a correlation and by a driver they share: {names(both)}. The correlation must only be what the "
            "driver does not explain, or their common bad years count twice."), both))
    if not any(a in name and b in name for a, b, _ in pairs) and len(risks) > 1 and (
            copula.get("copula", "gaussian") != "gaussian" or copula.get("tail_stress")):
        out.append(_warning("copula_without_pairs", (
            "A tail dependence is chosen (the t-copula or tail stress), but no risks here are correlated: it has no effect "
            "on these figures.")))
    if dependence_included is False and any(a in name and b in name for a, b, _ in pairs):
        out.append(_warning("dependence_left_out", (
            "Some risks are correlated, but these figures add them up as independent, so P99 and TVaR 99 do not count that their "
            "bad years come together. Choose Monte Carlo to count it.")))
    return out
