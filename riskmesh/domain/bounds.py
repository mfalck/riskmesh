"""
How much the total depends on the dependence between the risks, and how steady the simulation is.

Three totals at the same level (P99 and the TVaR beyond it):

- independent: the risks have their bad years independently of each other (the exact calculation);
- as modelled: with the correlations and the drivers' variation from year to year, exact where the
  analytic engine can integrate them out, otherwise from the simulation;
- full correlation: every risk has its bad year in the same year (comonotonic). Its P99 and TVaR are
  the sums of the risks' own, exactly.

The TVaR of full correlation is the highest TVaR any dependence can give (TVaR is subadditive), so the
modelled TVaR can only be above it by simulation noise. P99 has no such bound: with heavy tails a
total's P99 can be above the sum of the P99s, and negative correlations can bring a total below the
independent one. Both are said in a note when they happen.

The copula that joins the correlated risks (dependence.Copula) is named in the result: with the
t-copula or tail stress the modelled figures move towards full correlation, never beyond its TVaR.

The simulation is run with several seeds: the same seed always gives the same figures (that checks
the program), while different seeds show whether the number of years is enough for the figure (that
checks convergence). Where the exact figure exists, the simulation is compared with it too.
"""

from statistics import mean, median
from typing import Any, Dict, List, Optional, Sequence, Tuple

LEVEL = 99
HEAVY_TAIL_RATIO = 2.0    # TVaR more than twice the P99: the losses beyond the P99 are much worse
STEADY_SPREAD = 0.05      # the seeds' figures within 5% of each other: enough simulated years
AGREES_WITH_EXACT = 0.05  # the simulation within 5% of the exact figure


def _row(mean_: float, var: float, tvar: float) -> Dict[str, Any]:
    return {"mean": mean_, "var": var, "tvar": tvar, "tail_ratio": (tvar / var) if var > 0 else None}


def _spread(values: Sequence[float]) -> Optional[float]:
    centre = mean(values)
    return (max(values) - min(values)) / centre if centre > 0 else None


def summarise(independent: Dict[str, Any], risks: Sequence[Dict[str, Any]], exact: Optional[Dict[str, Any]],
              simulated: Sequence[Tuple[int, Dict[str, Any]]], n_trials: int, dependent: bool,
              negative: bool, copula: Any = None) -> Dict[str, Any]:
    """
    independent: the total's statistics without dependence; risks: each risk's own statistics;
    exact: the total's statistics with the dependence, exactly (None if it cannot be calculated or
    there is no dependence); simulated: (seed, the total's statistics) per seed. dependent: whether
    anything in the model makes the risks depend on each other; negative: whether a correlation is
    below zero. copula: the dependence.Copula of the correlations (None without correlations).
    """
    p, t = f"p{LEVEL}", f"tvar{LEVEL}"
    rows: Dict[str, Any] = {
        "independent": _row(independent["mean"], independent[p], independent[t]),
        "full_correlation": _row(sum(r["mean"] for r in risks), sum(r[p] for r in risks), sum(r[t] for r in risks)),
    }
    sim = [s for _, s in simulated]
    if not dependent:
        modelled, source = rows["independent"], "exact"
    elif exact is not None:
        modelled, source = _row(exact["mean"], exact[p], exact[t]), "exact"
    else:
        modelled = _row(mean(s["mean"] for s in sim), mean(s[p] for s in sim), mean(s[t] for s in sim))
        source = "simulation"
    rows["modelled"] = {**modelled, "source": source}

    seeds = [{"seed": seed, "var": s[p], "tvar": s[t], "mean": s["mean"]} for seed, s in simulated]
    stability: Dict[str, Any] = {"n_trials": n_trials, "seeds": seeds}
    if len(sim) > 1:
        stability["var_spread"] = _spread([s[p] for s in sim])
        stability["tvar_spread"] = _spread([s[t] for s in sim])
        spreads = [x for x in (stability["var_spread"], stability["tvar_spread"]) if x is not None]
        stability["steady"] = all(x <= STEADY_SPREAD for x in spreads)
    reference = exact if exact is not None else (independent if not dependent else None)
    if reference is not None and sim:
        def off(key: str) -> Optional[float]:
            return (median(s[key] for s in sim) - reference[key]) / reference[key] if reference[key] > 0 else None
        stability["against_exact"] = {"var": off(p), "tvar": off(t)}
        diffs = [abs(x) for x in stability["against_exact"].values() if x is not None]
        stability["agrees"] = all(x <= AGREES_WITH_EXACT for x in diffs)

    ind, full = rows["independent"], rows["full_correlation"]
    width = full["var"] - ind["var"]
    position = (modelled["var"] - ind["var"]) / width if width > 0 else None
    notes: List[str] = []
    if not dependent:
        notes.append("Nothing in the model makes the risks depend on each other (no correlations, and no "
                     "driver varies from year to year), so the modelled total is the independent one. The "
                     "band shows how much it would matter if they did.")
    elif position is not None:
        notes.append(f"The modelled P{LEVEL} is {position:.0%} of the way from independent risks to full "
                     "correlation.")
    if position is not None and position > 1:
        notes.append(f"The modelled P{LEVEL} is above the sum of the risks' own P{LEVEL}. That can happen with "
                     "heavy tails, where the P99 of a sum is not limited by the sum of the P99s; the TVaR is.")
    if position is not None and position < 0:
        notes.append(f"The modelled P{LEVEL} is below the independent one"
                     + (", which negative correlations can give." if negative else ", likely simulation noise."))
    if dependent and modelled["tvar"] > full["tvar"] * (1 + AGREES_WITH_EXACT):
        notes.append("The modelled TVaR is above full correlation's, which no dependence can give: "
                     "simulate more years.")
    if negative:
        notes.append("Some correlations are negative, so the independent total is not the lowest the "
                     "dependence could give.")
    ratio = modelled["tail_ratio"]
    if ratio is not None and ratio > HEAVY_TAIL_RATIO:
        notes.append(f"The TVaR is {ratio:.1f} times the P{LEVEL}: the bad years beyond the P{LEVEL} are much worse "
                     "than the P99 itself. Report both, and treat the tail with care.")
    if stability.get("steady") is False:
        notes.append(f"The seeds give figures more than {STEADY_SPREAD:.0%} apart: {n_trials:,} simulated years "
                     "are not enough for this tail.")
    if stability.get("agrees") is False:
        notes.append(f"The simulation is more than {AGREES_WITH_EXACT:.0%} from the exact figure: simulate more "
                     "years, or use the exact one.")
    out = {"level": LEVEL, "rows": rows, "stability": stability, "notes": notes,
           "position": position, "dependent": dependent}
    if copula is not None:
        out["copula"] = {**copula.as_dict(), "name": copula.name()}
        notes.append(f"The correlated risks are joined by a {copula.name()}."
                     + ("" if copula.is_default else " It puts more of their worst years together than the "
                        "Gaussian copula with the same correlations would."))
    return out
