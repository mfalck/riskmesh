"""
The year's losses over all risks, calculated by RiskMesh's own engine: frequency times severity by Monte Carlo, with
the correlations given, and the exact figures (FFT) beside them when the risks are independent. This module only says
what goes in and collects what comes out; it has no simulation of its own, so there are never two answers.

Nothing is cut off: the loss per event is a lognormal through the experts' middle and high values, and its tail goes
on above them. That tail is an assumption of the lognormal, not something an expert has said.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from coremesh.audit import sha256
from scipy import stats
from scipy.optimize import brentq

import riskmesh
from riskmesh.domain import analytic
from riskmesh.domain.compound import AccuracyError
from riskmesh.domain.dependence import Copula
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.risk_model import loss_statistics, run_simulation, sampling_errors

from .. import __version__
from ..contracts import Dataset, key

PERCENTILES = (5, 25, 50, 75, 90, 95, 99)
YEARS, LEAST_YEARS, MOST_YEARS = 100_000, 10_000, 1_000_000
STRESS = {"correlation": 0.25, "degrees_of_freedom": 4.0, "tail_stress": 0.5}
MOST_STRESSED = 60       # risks: above this the pairs are too many to be joined all with all

Risks = Dict[str, Dict[str, Any]]


def frequency(median: float, high: float) -> Dict[str, Any]:
    """
    Events a year, with the expert's uncertainty about the rate: a gamma for the rate through its median and P95, so
    the number of events is negative binomial (RiskMesh's `negbin`).
    """
    ratio = high / median

    def gap(log_shape: float) -> float:
        k = float(np.exp(log_shape))
        return float(stats.gamma.ppf(0.95, k) / stats.gamma.ppf(0.5, k)) - ratio
    low, top = np.log(0.05), np.log(1e5)
    if gap(low) < 0:
        raise ValidationError(f"the high value is {ratio:,.0f} times the middle one: more than can be modelled")
    shape = 1e5 if gap(top) > 0 else float(np.exp(brentq(gap, low, top)))
    return {"type": "negbin", "rate": median * shape / float(stats.gamma.ppf(0.5, shape)), "shape": shape}


def severity(median: float, high: float) -> Dict[str, Any]:
    return {"dist": "lognorm_percentiles", "min": 0.0, "p_low": 50, "low": median, "p_high": 95, "high": high}


def _inputs(consensus: Dict[str, Any], pick: str = "combined") -> Tuple[Risks, List[Dict[str, str]]]:
    """The engine's risks from the combined estimates, or from the expert with the lowest/highest product of the two."""
    risks: Risks = {}
    left_out = []
    for r in consensus["risks"]:
        m = r["measures"]
        missing = [x for x in ("frequency", "loss") if x not in m]
        if missing:
            left_out.append({"risk": r["risk"], "why": "no estimate of its " + " or its ".join(missing)})
            continue
        chosen = []
        for name in ("frequency", "loss"):
            if pick == "combined":
                chosen.append(m[name]["combined"])
            else:
                ends = sorted(m[name]["experts"], key=lambda e: (e["likely"], e["high"]))
                chosen.append(ends[0] if pick == "lowest" else ends[-1])
        try:
            risks[r["risk"]] = {"name": r["name"] or r["risk"], "business_unit_id": r["unit"],
                                "frequency": frequency(chosen[0]["likely"], chosen[0]["high"]),
                                "impact": severity(chosen[1]["likely"], chosen[1]["high"])}
        except ValidationError as e:
            left_out.append({"risk": r["risk"], "why": str(e)})
    return risks, left_out


def _figures(total: np.ndarray, stratified: bool = True) -> Dict[str, Any]:
    out: Dict[str, Any] = loss_statistics(total, PERCENTILES)
    out["cvar99"] = out.pop("tvar99")
    out["cvar95"] = loss_statistics(total, (), 95)["tvar95"]
    out["min"], out["iqr"] = float(total.min()), out["p75"] - out["p25"]
    errors = sampling_errors(total, (50, 90, 95, 99), stratified_draws=stratified)
    errors["cvar99"] = errors.pop("tvar99")
    out["std_errors"] = errors
    return out


def _exact(risks: Risks) -> Dict[str, Any]:
    """The same year without simulation, for independent risks: says whether the simulation is right."""
    try:
        t = analytic.analyse(risks, {}, percentiles=PERCENTILES)["total"]
    except AccuracyError as e:
        return {"figures": None, "why": str(e)}
    return {"figures": {**{k: t[k] for k in ("mean", "p50", "p90", "p95", "p99")}, "cvar99": t["tvar99"]}, "why": None}


def simulate(data: Dataset, consensus: Dict[str, Any], flags: Sequence[Dict[str, Any]], snapshot_hash: str,
             years: int = YEARS, seed: int = 42, copula: Optional[Copula] = None) -> Dict[str, Any]:
    """The run and everything needed to do it again. `provisional` while a flag on a risk in it is unanswered."""
    if not LEAST_YEARS <= years <= MOST_YEARS:
        raise ValidationError(f"The years must be from {LEAST_YEARS:,} to {MOST_YEARS:,}.")
    if not 0 <= seed < 2 ** 32:
        raise ValidationError("The seed must be from 0 to 4294967295.")
    copula = copula or Copula()
    risks, left_out = _inputs(consensus)
    if not risks:
        raise ValidationError("No risk has both a frequency and a loss, so there is nothing to simulate. "
                              + "; ".join(f"{x['risk']}: {x['why']}" for x in left_out[:5]))
    names = {key(r): r for r in risks}
    pairs, unused = [], []
    for c in data.records["correlations"]:
        a, b = names.get(key(c.risk_a)), names.get(key(c.risk_b))
        if a and b:
            pairs.append((a, b, c.coefficient))
        else:
            unused.append(f"{c.risk_a} and {c.risk_b}")
    result = run_simulation(risks, {}, years, seed, correlations=pairs, copula=copula)
    base = _figures(result.total_losses())
    settings = {"years": years, "seed": seed, "percentiles": list(PERCENTILES), "copula": copula.as_dict(),
                "method": consensus["method"], "stress": STRESS}
    out: Dict[str, Any] = {
        "model_version": f"mesh_erm_eval {__version__}, RiskMesh {riskmesh.__version__}",
        "input_snapshot_hash": snapshot_hash, "seed": seed, "settings": settings,
        "currency": data.currency, "total": base, "copula": copula.name(),
        "risks": sorted(({"risk": rid, "name": risks[rid]["name"], "unit": risks[rid]["business_unit_id"],
                          "frequency": risks[rid]["frequency"], "impact": risks[rid]["impact"], **_figures(x)}
                         for rid, x in result.risk_losses.items()), key=lambda r: -r["mean"]),
        "correlations": {"used": len(pairs), "without_both_risks": unused, "done": result.correlation},
        "exact": None if pairs else _exact(risks), "left_out": left_out,
        "sensitivity": {**_experts(consensus, years, seed, pairs, copula), "stress": _stress(risks, years, seed, pairs)},
    }
    waiting = [f for f in flags if f["needs_review"] and (f["subject"] in risks or f["rule"] == "NOT_RATED")]
    out["provisional"] = bool(waiting or left_out)
    out["waiting"] = len(waiting)
    out["run_hash"] = sha256({"input": snapshot_hash, "model": out["model_version"], "settings": settings})
    return out


def _experts(consensus: Dict[str, Any], years: int, seed: int, pairs: List[Tuple[str, str, float]],
             copula: Copula) -> Dict[str, Any]:
    """The year if the lowest, or the highest, of the experts is right about every risk at once."""
    out: Dict[str, Any] = {}
    for pick in ("lowest", "highest"):
        risks, left_out = _inputs(consensus, pick)
        some = [p for p in pairs if p[0] in risks and p[1] in risks]
        t = _figures(run_simulation(risks, {}, years, seed, correlations=some, copula=copula).total_losses()) if risks else None
        out[pick] = {"figures": t and {k: t[k] for k in ("mean", "p50", "p90", "p99", "cvar99")},
                     "left_out": left_out}
    return out


def _stress(risks: Risks, years: int, seed: int, pairs: List[Tuple[str, str, float]]) -> Dict[str, Any]:
    """The year if the risks go wrong together more than stated: a t-copula, and at least some correlation everywhere."""
    if len(risks) < 2 or len(risks) > MOST_STRESSED:
        return {"figures": None, "why": "it takes 2 risks" if len(risks) < 2 else f"more than {MOST_STRESSED} risks"}
    given = {frozenset((a, b)): r for a, b, r in pairs}
    ids = list(risks)
    every = [(a, b, max(given.get(frozenset((a, b)), 0.0), STRESS["correlation"])) for i, a in enumerate(ids) for b in ids[i + 1:]]
    copula = Copula.make("t", STRESS["degrees_of_freedom"], STRESS["tail_stress"])
    t = _figures(run_simulation(risks, {}, years, seed, correlations=every, copula=copula).total_losses())
    return {"figures": {k: t[k] for k in ("mean", "p50", "p90", "p99", "cvar99")}, "why": None,
            "assumes": f"{copula.name()}; every two risks correlated at least {STRESS['correlation']:g}"}
