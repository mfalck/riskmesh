"""
The multi-year projection (docs/HORIZON.md, step 2): the loss of each year of a horizon and of the
horizon as a whole, for risks whose frequency follows a path, whose events start when a threat
arrives, or whose exposure builds up until a control stops it and is lost when the threat arrives.

Exact (analytic): given the year a threat arrives, the years are independent, so each year and the
horizon's total are mixtures over the arrival years (at most `MAX_HORIZON` + 1 parts per threat).
Risks that follow different threats, or none, are added up as independent. `simulate` draws the
same model by Monte Carlo (the arrival once per trial and threat) to check it.

Inputs are the engine risk dicts of today (their figures after controls), the arrival of each
threat, which threat each risk follows, and the controls with their effect and the year they work
from. Nothing here changes the one-year figures.

The model, step by step for a risk in calendar year y (k = y - first, 0 for the first year):
- Controls: an implemented control without a year works throughout (it is in today's figures); with
  a year it is taken out before that year. A planned control works from its year, not at all without
  one. Retired controls are not given.
- Arrival: with `starts_at_arrival` the risk has no events before the arrival year; from it on the
  risk has its frequency (or `frequency_after_arrival`, a frequency with today's controls, when given).
- Path: the frequency is multiplied by the risk's factor for year k.
- Exposure: each year t from the first year collects value_per_year x share_taken, until the first
  year a control that stops exposure works. When the threat arrives in year T, what was collected in
  the years t < T with T - t below the confidentiality life is lost in year T. The life is the
  risk's, or the shortest of a control that shortens it and works in year T (retention applies to
  what is kept, not only to what is new). An arrival before the first year counts in the first year,
  with nothing collected yet.
- Money is in today's prices; the present value discounts year k by (1 + rate) ** -k: the coming year
  counts in full, as the first year of the horizon.
- Correlations and drivers between risks are left out: within a year the risks are independent once
  the arrival is given.
"""

import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from . import analytic
from .compound import LossDistribution, _merge, add_up, nothing
from .decisions import apply_effect, scale_frequency
from .horizon import MAX_HORIZON, arrival_years, frequency_factor

METHOD = "horizon-1"  # bump when results change
PERCENTILES = (0.9, 0.99)
DEFAULT_YEARS = 10


# -- small pieces of distribution arithmetic -----------------------------------------------------------

def _shift(dist: LossDistribution, amount: float) -> LossDistribution:
    """The loss plus a fixed amount."""
    if not amount:
        return dist
    return LossDistribution(dist.x + amount, dist.pmf, dist.mean + amount, dist.var,
                            0.0 if amount > 0 else dist.prob_no_event, dist.tail_mean)


def _scaled(dist: LossDistribution, k: float) -> LossDistribution:
    """Every loss k times larger (discounting)."""
    if k == 1.0:
        return dist
    return LossDistribution(dist.x * k, dist.pmf, dist.mean * k, dist.var * k * k, dist.prob_no_event,
                            dist.tail_mean * k)


def mix(parts: Iterable[Tuple[float, LossDistribution]]) -> LossDistribution:
    """A mixture: with probability w the loss is that distribution. The weights add up to 1."""
    parts = [(w, d) for w, d in parts if w > 0]
    if not parts:
        return nothing()
    if len(parts) == 1:
        return parts[0][1]
    total = sum(w for w, _ in parts)
    parts = [(w / total, d) for w, d in parts]
    x = np.concatenate([d.x for _, d in parts])
    p = np.concatenate([w * d.pmf for w, d in parts])
    order = np.argsort(x, kind="stable")
    x, p = _merge(x[order], p[order])
    mean = sum(w * d.mean for w, d in parts)
    second = sum(w * (d.var + d.mean ** 2) for w, d in parts)
    return LossDistribution(x, p, mean, second - mean ** 2, sum(w * d.prob_no_event for w, d in parts),
                            sum(w * d.tail_mean for w, d in parts))


def _figures(dist: LossDistribution) -> Dict[str, float]:
    return {"mean": dist.mean, **{f"p{round(q * 100)}": dist.quantile(q) for q in PERCENTILES}}


# -- one risk in one year ---------------------------------------------------------------------------------

def _active(control: Dict[str, Any], year: int) -> bool:
    if control.get("from_year") is None:
        return bool(control.get("implemented"))
    return control["from_year"] <= year


class _Risk:
    """A risk's loss in each year, given whether its threat has arrived."""

    def __init__(self, risk: Dict[str, Any], controls: Sequence[Dict[str, Any]], first: int):
        self.risk = risk
        self.horizon = risk.get("horizon") or {}
        self.controls = [c for c in controls if risk["id"] in c.get("risk_ids", ())]
        self.first = first
        self._cache: Dict[Tuple[int, bool, bool], LossDistribution] = {}

    def _state(self, year: int, arrived: bool) -> Optional[Dict[str, Any]]:
        """The engine risk in this year with today's controls changed to those that work then."""
        h = self.horizon
        if h.get("starts_at_arrival") and not arrived:
            return None
        r = self.risk
        if arrived and h.get("frequency_after_arrival"):
            r = {**r, "residual_frequency": h["frequency_after_arrival"]}
        for c in self.controls:
            fr, ir = c.get("effect") or (0.0, 0.0)
            if not (fr or ir):
                continue
            works = _active(c, year)
            if c.get("implemented") and not works:
                r = apply_effect(r, fr, ir, remove=True, event_ids=c.get("event_ids") or None, control=c.get("id"))
            elif not c.get("implemented") and works:
                r = apply_effect(r, fr, ir, event_ids=c.get("event_ids") or None,
                                 failure=c.get("failure") or 0.0, control=c.get("id"))
        return r

    def _inherent_spec(self, arrived: bool) -> Optional[analytic.Spec]:
        h = self.horizon
        if h.get("starts_at_arrival") and not arrived:
            return None
        freq, sev = analytic._specs(self.risk, False)
        if arrived and h.get("frequency_after_arrival"):
            freq = h["frequency_after_arrival"]
        return freq, sev

    def annual(self, year: int, arrived: bool, controls: bool = True) -> LossDistribution:
        """The loss of the year's events (exposure apart)."""
        key = (year, arrived, controls)
        if key not in self._cache:
            factor = frequency_factor(self.horizon, year - self.first)
            if controls:
                state = self._state(year, arrived)
                spec = analytic._specs(state, True) if state is not None else None
            else:
                spec = self._inherent_spec(arrived)
            if spec is None:
                self._cache[key] = nothing()
            else:
                freq, sev = spec
                if factor != 1.0:
                    freq = scale_frequency(freq, factor)
                self._cache[key] = analytic.annual_loss((freq, sev))
        return self._cache[key]

    def exposure_lost(self, arrival: int, controls: bool = True) -> float:
        """What is lost in the arrival year from the exposure collected before it."""
        e = self.horizon.get("exposure")
        if not e:
            return 0.0
        life = e["confidentiality_years"]
        stop = math.inf
        if controls:
            for c in self.controls:
                if c.get("stops_exposure") and (c.get("from_year") is not None or c.get("implemented")):
                    stop = min(stop, c["from_year"] if c.get("from_year") is not None else self.first)
                if c.get("exposure_confidentiality_years") is not None and _active(c, arrival):
                    life = min(life, c["exposure_confidentiality_years"])
        per_year = e["value_per_year"] * e["share_taken"]
        years = sum(1 for t in range(self.first, arrival) if t < stop and arrival - t < life)
        return per_year * years


# -- the projection -----------------------------------------------------------------------------------------

def _groups(risks: Dict[str, Dict[str, Any]], follows: Dict[str, Optional[str]]) -> Dict[Optional[str], List[str]]:
    out: Dict[Optional[str], List[str]] = {}
    for rid in sorted(risks):
        out.setdefault(follows.get(rid), []).append(rid)
    return out


def _check(first: int, years: int, rate: float) -> None:
    if not 1 <= years <= MAX_HORIZON:
        raise ValueError(f"The horizon is from 1 to {MAX_HORIZON} years.")
    if not -0.05 < rate <= 0.5 or not math.isfinite(rate):
        raise ValueError("The discount rate is a real rate above -5% and at most 50% (e.g. 0.04).")


def project(risks: Dict[str, Dict[str, Any]], arrivals: Dict[str, Dict[str, Any]],
            follows: Dict[str, Optional[str]], controls: Sequence[Dict[str, Any]], first: int,
            years: int = DEFAULT_YEARS, rate: float = 0.0,
            tick: Optional[Callable[[int], None]] = None) -> Dict[str, Any]:
    """
    risks: engine risk dicts with an optional `horizon`. arrivals: per threat id, its arrival.
    follows: per risk id, the threat whose arrival it follows (None: it follows none).
    controls: {"id", "name", "risk_ids", "event_ids", "effect": (frequency, loss reduction),
    "implemented", "from_year", "stops_exposure", "exposure_confidentiality_years"}.
    Returns the figures per year and over the horizon, undiscounted and as present value.
    """
    _check(first, years, rate)
    span = range(first, first + years)
    discount = [(1.0 + rate) ** -k for k in range(years)]
    model = {rid: _Risk({**r, "id": rid}, controls, first) for rid, r in risks.items()}
    groups = _groups(risks, follows)
    year_dists: List[List[LossDistribution]] = [[] for _ in span]
    year_without: List[float] = [0.0] * years
    totals: List[LossDistribution] = []
    present: List[LossDistribution] = []
    total_without = present_without = 0.0
    done = 0
    for threat, ids in groups.items():
        p: Dict[Optional[int], float] = (arrival_years(arrivals[threat], first, years) if threat is not None
                                         else {None: 1.0})
        base = {(y, a): add_up([model[rid].annual(y, a) for rid in ids]) for y in span
                for a in ((False, True) if threat is not None else (False,))}
        lost = {y: sum(model[rid].exposure_lost(y) for rid in ids) for y in span}
        lost_without = {y: sum(model[rid].exposure_lost(y, controls=False) for rid in ids) for y in span}
        mean_without = {(y, a): sum(model[rid].annual(y, a, controls=False).mean for rid in ids)
                        for (y, a) in base}
        for k, y in enumerate(span):
            before = sum(w for a, w in p.items() if a is not None and a < y)
            now = p.get(y, 0.0)
            later = 1.0 - before - now
            if threat is None:
                year_dists[k].append(base[(y, False)])
                year_without[k] += mean_without[(y, False)]
            else:
                year_dists[k].append(mix([(before, base[(y, True)]), (now, _shift(base[(y, True)], lost[y])),
                                          (later, base[(y, False)])]))
                year_without[k] += ((before + now) * mean_without[(y, True)] + later * mean_without[(y, False)]
                                    + now * lost_without[y])
        # the horizon as a whole, for each arrival year: the years before it without the threat and those
        # from it on with it, added up once from either end (not again for each arrival year)
        sums: Dict[bool, Tuple[List[LossDistribution], List[LossDistribution]]] = {}
        for pv in (False, True):
            def year(k: int, arrived: bool, pv: bool = pv, base: Dict = base,
                     follows_one: bool = threat is not None) -> LossDistribution:
                d = base[(span[k], arrived and follows_one)]
                return _scaled(d, discount[k]) if pv else d
            before_ = [nothing()]
            for k in range(years):
                before_.append(add_up([before_[-1], year(k, False)]))
            after_ = [nothing()]
            for k in reversed(range(years)):
                after_.append(add_up([year(k, True), after_[-1]]))
            after_.reverse()  # after_[i]: the years from i on
            sums[pv] = before_, after_
        whole: List[Tuple[float, LossDistribution]] = []
        whole_pv: List[Tuple[float, LossDistribution]] = []
        for a, w in p.items():
            arrived = [threat is not None and a is not None and a <= y for y in span]
            at = span.index(a) if a is not None else None
            split = at if at is not None else years
            extra = lost[a] if a is not None else 0.0
            for pv, out in ((False, whole), (True, whole_pv)):
                before_, after_ = sums[pv]
                both = add_up([before_[split], after_[split]]) if threat is not None else before_[years]
                out.append((w, _shift(both, extra * (discount[at] if pv and at is not None else 1.0))))
            total_without += w * (sum(mean_without[(y, arrived[k])] for k, y in enumerate(span))
                                  + (lost_without[a] if a is not None else 0.0))
            present_without += w * (sum(mean_without[(y, arrived[k])] * discount[k] for k, y in enumerate(span))
                                    + (lost_without[a] * discount[at] if a is not None and at is not None else 0.0))
            done += 1
            if tick:
                tick(done)
        totals.append(mix(whole))
        present.append(mix(whole_pv))
    per_year = []
    for k, y in enumerate(span):
        dist = add_up(year_dists[k])
        per_year.append({"year": y, **_figures(dist), "mean_without_controls": year_without[k],
                         "arrived": {t: sum(w for a, w in arrival_years(arrivals[t], first, years).items()
                                            if a is not None and a <= y) for t in groups if t is not None}})
    return {"method": METHOD, "first_year": first, "years": years, "rate": rate, "per_year": per_year,
            "total": {**_figures(add_up(totals)), "mean_without_controls": total_without},
            "present_value": {**_figures(add_up(present)), "mean_without_controls": present_without}}


# -- Monte Carlo, to check the exact projection ---------------------------------------------------------

def _draw(dist: LossDistribution, u: np.ndarray) -> np.ndarray:
    k = np.minimum(np.searchsorted(dist.cdf, u, side="left"), len(dist.x) - 1)
    return dist.x[k]


def simulate(risks: Dict[str, Dict[str, Any]], arrivals: Dict[str, Dict[str, Any]],
             follows: Dict[str, Optional[str]], controls: Sequence[Dict[str, Any]], first: int,
             years: int = DEFAULT_YEARS, rate: float = 0.0, trials: int = 20_000,
             seed: int = 42) -> Dict[str, Any]:
    """The same projection by Monte Carlo: an arrival year per trial and threat, each risk drawn per year."""
    _check(first, years, rate)
    rng = np.random.default_rng(seed)
    span = list(range(first, first + years))
    discount = np.array([(1.0 + rate) ** -k for k in range(years)])
    model = {rid: _Risk({**r, "id": rid}, controls, first) for rid, r in risks.items()}
    when: Dict[str, np.ndarray] = {}
    for t in sorted({t for t in follows.values() if t is not None}):
        p = arrival_years(arrivals[t], first, years)
        keys = [a for a in p if a is not None]
        probs = np.array([p[a] for a in keys] + [p[None]])
        values = np.array(keys + [first + years], dtype=int)  # after the horizon: never within it
        when[t] = values[rng.choice(len(values), size=trials, p=probs / probs.sum())]
    loss = np.zeros((years, trials))
    for rid in sorted(risks):
        threat = follows.get(rid)
        arrival = when[threat] if threat is not None else np.full(trials, first + years)
        for k, y in enumerate(span):
            u = rng.random(trials)
            arrived = arrival <= y
            loss[k] += np.where(arrived, _draw(model[rid].annual(y, True), u) if threat is not None else 0.0,
                                _draw(model[rid].annual(y, False), u))
            lost = model[rid].exposure_lost(y)
            if lost:
                loss[k] += np.where(arrival == y, lost, 0.0)

    def figures(values: np.ndarray) -> Dict[str, float]:
        return {"mean": float(values.mean()),
                **{f"p{round(q * 100)}": float(np.quantile(values, q)) for q in PERCENTILES}}

    return {"method": METHOD, "trials": trials, "seed": seed,
            "per_year": [{"year": y, **figures(loss[k])} for k, y in enumerate(span)],
            "total": figures(loss.sum(axis=0)), "present_value": figures((loss * discount[:, None]).sum(axis=0))}
