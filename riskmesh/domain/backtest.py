"""
Backtesting: did the forecast of a closed period match what happened in the year after it?

A closed period keeps the analysis run its figures came from. For every risk the run has, after
controls, the probability of at least one loss event in a year (`prob_any_loss`) and percentiles
of the annual loss (P90, P99). The year after the period's end is the test year, so the forecast
was made before any of the events it is tested against (out of sample).

Three tests, each counting risks and comparing the count with what the forecast expects:

* frequency: risks with at least one incident. Risk i has one with probability p_i, so the count
  follows a Poisson-binomial distribution (the sum of independent Bernoulli(p_i)).
* P90 and P99 exceedances, as in a backtest of value at risk: risks whose actual loss in the test
  year was above their own P90 (P99). The probability of that is 1 - q, or prob_any_loss when
  the percentile is 0 (then any loss is above it, and losses are rarer than 1 - q).

The p-value is two-sided: twice the smaller tail, at most 1. The tests assume the risks are
independent; correlated risks make clusters of events more likely than the test allows, so a low
p-value with correlated risks is weaker evidence. With few risks or rare events the tests can
only find large errors: `power_note` says so.
"""

from typing import Any, Dict, Iterable, List, Optional, Sequence

SIGNIFICANCE = 0.05
LEVELS = (("p90", 0.90), ("p99", 0.99))
# forecast probability bins for the calibration table: [low, high)
BINS = ((0.0, 0.1), (0.1, 0.3), (0.3, 0.6), (0.6, 1.000001))
FEW_EXPECTED = 5.0  # below this many expected hits a test can only find large errors


def poisson_binomial(probs: Sequence[float]) -> List[float]:
    """P(K = k) for k = 0..n, K the number of successes of independent Bernoulli(p_i)."""
    pmf = [1.0]
    for p in probs:
        p = min(max(float(p), 0.0), 1.0)
        nxt = [0.0] * (len(pmf) + 1)
        for k, mass in enumerate(pmf):
            nxt[k] += mass * (1.0 - p)
            nxt[k + 1] += mass * p
        pmf = nxt
    return pmf


def interval(pmf: Sequence[float], coverage: float) -> List[int]:
    """[low, high]: the counts between the (1 - coverage)/2 and (1 + coverage)/2 quantiles."""
    tail = (1.0 - coverage) / 2.0
    low = high = None
    cumulative = 0.0
    for k, mass in enumerate(pmf):
        cumulative += mass
        if low is None and cumulative >= tail - 1e-12:
            low = k
        if cumulative >= 1.0 - tail - 1e-12:
            high = k
            break
    last = len(pmf) - 1
    return [last if low is None else low, last if high is None else high]


def count_test(probs: Sequence[float], observed: int) -> Dict[str, Any]:
    """Compares an observed count with the Poisson-binomial distribution of the forecast."""
    pmf = poisson_binomial(probs)
    expected = float(sum(min(max(float(p), 0.0), 1.0) for p in probs))
    at_most = sum(pmf[: observed + 1])
    at_least = sum(pmf[observed:])
    p_value = min(1.0, 2.0 * min(at_most, at_least))
    if p_value >= SIGNIFICANCE:
        verdict = "as_expected"
    else:
        verdict = "more_than_expected" if observed > expected else "fewer_than_expected"
    return {"risks": len(probs), "observed": observed, "expected": expected, "interval_90": interval(pmf, 0.90),
            "p_value": p_value, "verdict": verdict,
            "power_note": expected < FEW_EXPECTED or len(probs) - expected < FEW_EXPECTED}


def exceedance_probability(forecast: Dict[str, Any], level: str, q: float) -> float:
    """P(annual loss > the forecast's percentile `level`)."""
    if float(forecast.get(level) or 0.0) <= 0.0:
        return float(forecast.get("prob_any_loss") or 0.0)
    return 1.0 - q


def brier(pairs: Iterable[tuple]) -> Optional[float]:
    """Mean squared difference between forecast probability and outcome (0 or 1); lower is better."""
    values = [(float(p) - float(hit)) ** 2 for p, hit in pairs]
    return sum(values) / len(values) if values else None


def calibration(pairs: Sequence[tuple]) -> List[Dict[str, Any]]:
    """Per bin of forecast probability: how many risks, how many expected to have an incident, how many had."""
    rows = []
    for low, high in BINS:
        inside = [(p, hit) for p, hit in pairs if low <= p < high]
        rows.append({"from": low, "to": min(high, 1.0), "risks": len(inside),
                     "expected": sum(p for p, _ in inside), "observed": sum(1 for _, hit in inside if hit)})
    return rows


def evaluate(forecasts: Sequence[Dict[str, Any]], outcomes: Dict[str, Dict[str, Any]],
             losses_comparable: bool = True) -> Dict[str, Any]:
    """
    forecasts: the run's rows after controls ({"id", "name", "prob_any_loss", "mean", "p90", "p99"}).
    outcomes: risk id -> {"events": incidents in the test year, "loss": their total loss,
    "unknown_loss": incidents without an amount, and where they come from: "from_register",
    "from_risk_events"}. Risks without incidents may be left out.
    losses_comparable: False when the amounts are in another currency than the forecast.
    """
    rows = []
    for f in forecasts:
        o = outcomes.get(f["id"], {})
        events, loss = int(o.get("events", 0)), float(o.get("loss", 0.0))
        row = {"id": f["id"], "name": f.get("name"), "prob_any_loss": float(f.get("prob_any_loss") or 0.0),
               "mean": f.get("mean"), "p90": f.get("p90"), "p99": f.get("p99"), "events": events,
               "loss": loss if losses_comparable else None, "unknown_loss": int(o.get("unknown_loss", 0)),
               "from_register": int(o.get("from_register", 0)), "from_risk_events": int(o.get("from_risk_events", 0))}
        for level, _ in LEVELS:
            over = loss > float(f.get(level) or 0.0)
            # an incident without an amount: the loss is at least `loss`, so only "above" can be told
            row[f"over_{level}"] = None if not losses_comparable or (row["unknown_loss"] and not over) else over
        rows.append(row)

    pairs = [(r["prob_any_loss"], r["events"] > 0) for r in rows]
    out: Dict[str, Any] = {
        "risks": sorted(rows, key=lambda r: (-r["events"], -(r["prob_any_loss"]))),
        "frequency": count_test([p for p, _ in pairs], sum(1 for _, hit in pairs if hit)) if rows else None,
        "brier": brier(pairs),
        "calibration": calibration(pairs),
        "exceedance": {}, "exceedance_probs": {},
    }
    for level, q in LEVELS:
        if not losses_comparable or not forecasts:
            out["exceedance"][level] = None
            continue
        # a risk with an unknown amount is left out whichever way it points: keeping only those known to be above
        # would tilt the test the other way
        tested = [(f, r) for f, r in zip(forecasts, rows) if not r["unknown_loss"]]
        probs = [exceedance_probability(f, level, q) for f, _ in tested]
        out["exceedance"][level] = {**count_test(probs, sum(1 for _, r in tested if r[f"over_{level}"])),
                                    "left_out": len(rows) - len(tested)}
        out["exceedance_probs"][level] = probs
    return out


def pooled(results: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """
    The same tests over several test years together (each a result of `evaluate`), which find smaller errors than
    one year can. The years are taken as independent, also when the same risk is in several of them.
    """
    out: Dict[str, Any] = {"years": len(results), "frequency": None}
    risks = [r for x in results for r in x["risks"]]
    if risks:
        out["frequency"] = count_test([r["prob_any_loss"] for r in risks], sum(1 for r in risks if r["events"] > 0))
    for level, _ in LEVELS:
        known = [x for x in results if x["exceedance"].get(level)]
        probs = [p for x in known for p in x["exceedance_probs"][level]]
        out[level] = count_test(probs, sum(x["exceedance"][level]["observed"] for x in known)) if probs else None
    return out


def sources(row: Dict[str, Any]) -> str:
    """Where a risk's incidents come from, for a table: "register 2, risk events 1"."""
    parts = [f"{label} {row.get(k, 0)}" for k, label in (("from_register", "register"),
                                                          ("from_risk_events", "risk events")) if row.get(k)]
    return ", ".join(parts)


def position(actual: float, figures: Dict[str, Any]) -> str:
    """Where an actual annual loss lies in the forecast: below_p50, p50_p90, p90_p99 or above_p99."""
    for name, upper in (("below_p50", "p50"), ("p50_p90", "p90"), ("p90_p99", "p99")):
        if actual <= float(figures.get(upper) or 0.0):
            return name
    return "above_p99"
