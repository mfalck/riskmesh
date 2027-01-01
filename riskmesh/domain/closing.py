"""
How the figures of a reporting period are calculated when it is closed (`closing-4`).

P50-P99 and TVaR come from Monte Carlo, with the correlations between risks and the drivers'
year-to-year variation, which the analytic engine cannot apply. The method is fixed: nobody
chooses the number of years or the seeds when a period is closed.

Figures. The years are simulated in independent blocks, each with its own correlation step, and
all figures are those of all the years together:
* Percentiles: the smallest simulated loss x with F(x) >= q. It is always a loss that was
  simulated, also at a jump, and the analytic engine uses the same definition (see pooled.py).
  (closing-1 averaged the percentiles of the blocks. At a jump or where the curve is flat, that
  could be an amount that cannot occur, and it was not marked as uncertain.)
* TVaR99: the mean of exactly the worst 1% of the years. With many years at P99 itself, only the
  part of them that belongs to the worst 1% is counted.
* Mean, standard deviation, maximum and the chance of any loss: of all the years. The exceedance
  curve: the share of all the years above each amount. The amounts are chosen from the first block.

Uncertainty. Every percentile has a 99.9% interval from the ranks of the years. It also holds at
jumps and flat parts, for sums of correlated risks, and although a closing looks at the figures
after each stage and stops when they are certain enough (see pooled.py). TVaR has an approximate
99.9% interval from the spread between the blocks. A figure is `uncertain` if
* a limit of its interval is unknown, or further from the figure than 3.6% of it (this is a
  standard error of 1%, where the curve is smooth), or 10% for TVaR. A figure of 0 is only certain
  when its interval is 0 to 0;
* for TVaR, the largest year alone is more than 5% of the sum of the worst 1%. Then the tail is so
  heavy that the interval itself cannot be trusted.
Each figure has its own interval, so among thousands of figures some intervals will miss.

Insurance. The figures after controls are also given net of the policies in force (closing-4; the
gross figures are those of closing-3, from the same random numbers). In every simulated year each
event is taken through its risk's policy, and the year's sum through the policy's annual terms, so
the correlations and drivers are in the net figures too. What a policy pays in a year is shared
among the units in proportion to what their risks had recovered under it before its annual terms,
so the units still add up to the total. The premium is not part of a loss; it is given beside them.
Uncertain net figures are marked, but do not have to be accepted.

Accepting. Some uncertain figures stop the closing until they are accepted (MUST_ACCEPT): P99 of
the total and of every unit, before and after controls, and P50 and P90 of the total after
controls. There are 10 blocks, then 20 and at most 50, until none of these is uncertain. Close to a
jump more years may not help. All other uncertain figures are marked, but do not stop anything: an
ordinary risk with a chance of exactly 10% always has an uncertain P90.

Seeds. Block number i always has the seed i, in every period. Each risk has its own random
numbers (see simulate_each), so a risk that has not changed has the same events.

Size. Risks are simulated one at a time and not kept, and busy risks some years at a time. Only
correlated risks of a block are kept until they have been reordered. MAX_BLOCK_EVENTS limits the
time, and MAX_RISKS the memory for the percentiles.

Control. Without correlations and the drivers' variation the two engines must agree. A separate
simulation (10 blocks, other seeds) is compared with the analytic engine: P50, P90 and P99 of the
total and of every unit, before and after controls. For each, the number of simulated years at or
above the analytic figure is compared with what it should be (an exact binomial test, so nothing
is assumed about the losses), allowing for the accuracy the analytic engine promises: 0.5% of the
amount and 1% of the probability. The level is divided by the number of tests. While the engine
keeps its promise, at most 1 closing in 10,000 is stopped by chance. If they disagree,
ControlError is raised, and nobody can accept that. The control cannot see errors that are in both
engines, in the correlations or in the drivers' variation, in TVaR, or small errors. How small depends
on the losses: usually below 3-5% for P99, and more where the curve is flat.
"""

import platform
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import numpy as np
import scipy
from scipy import stats

from . import analytic, pooled, risk_model
from . import insurance as ins
from .compound import PROBABILITY_TOLERANCE, TOLERANCE
from .errors import ConflictError, ValidationError

METHOD = "closing-4"       # bump when the method or anything below changes
BLOCK_YEARS = 100_000
STAGES = (10, 20, 50)      # blocks; more are only simulated if a figure that must be accepted is uncertain
TARGET = 0.01              # largest standard error of a percentile, as a share of the amount
TVAR_TARGET = 0.10         # largest distance from TVaR to its limits, as a share of the amount
TVAR_LARGEST = 0.05        # largest share of the tail that one year may be

MAX_BLOCK_EVENTS = 2_000_000_000  # expected events of all risks in one block (20,000 a year)
MAX_RISKS = 1_000

CONTROL_BLOCKS = 10
CONTROL_SEED = 1_000_000   # added to the block number, so the control has other random numbers
CONTROL_LEVEL = 1e-4       # chance that a closing is stopped although the engines agree
CONTROL_FIGURES = ("p50", "p90", "p99")

PERCENTILES = (50, 80, 90, 95, 99)
CURVE_POINTS = 20

# (basis, level, figure) of the uncertain figures that must be accepted before a period is closed
MUST_ACCEPT = (("inherent", "total", "p99"), ("inherent", "unit", "p99"), ("residual", "total", "p99"),
               ("residual", "unit", "p99"), ("residual", "total", "p50"), ("residual", "total", "p90"))

Pair = Tuple[str, str, float]
# (blocks simulated since the last call, what is being done). It is called with 0 blocks many times
# during a block, as a sign of life, and can raise an exception to stop the calculation.
Progress = Callable[[int, str], None]
Interval = Tuple[Optional[float], Optional[float]]

SIMULATING = "simulating"
CONTROLLING = "checking against the analytic engine"


class ControlError(ConflictError):
    """The two engines disagree, so nothing can be closed (HTTP 409)."""

    def __init__(self, disagreements: List[Dict[str, Any]]):
        self.disagreements = disagreements
        shown = "; ".join(f"{d['figure'].upper()} of {d['name']} "
                          f"({'before' if d['basis'] == 'inherent' else 'after'} controls): analytic "
                          f"{d['analytic']:,.0f}, simulated {d['simulated']:,.0f}" for d in disagreements[:5])
        more = f" and {len(disagreements) - 5} more" if len(disagreements) > 5 else ""
        super().__init__(f"The analytic and the Monte Carlo engine do not agree, so the period cannot be closed: "
                         f"{shown}{more}. This is an error in the calculation; please report it.")


def versions() -> Dict[str, str]:
    """What the random numbers and the figures depend on, besides the method: part of a run's settings."""
    return {"python": platform.python_version(), "numpy": np.__version__, "scipy": scipy.__version__}


def check_size(risks: Dict[str, Dict[str, Any]]) -> None:
    """Refuses what would take too long or too much memory, and says what can be done about it."""
    if len(risks) > MAX_RISKS:
        raise ValidationError(
            f"A period can be closed with at most {MAX_RISKS:,} risks, and there are {len(risks):,}. Combine small "
            "risks of the same kind in the same unit into one (for example many similar systems).")
    for residual in (False, True):
        per_year = {}
        for rid, risk in risks.items():
            freq = (residual and risk.get("residual_frequency")) or risk["frequency"]
            risk_model.validate_frequency(freq)
            per_year[rid] = risk_model.expected_count(freq, 1)
        total = sum(per_year.values())
        if total * BLOCK_YEARS > MAX_BLOCK_EVENTS:
            busiest = sorted(per_year, key=lambda r: per_year[r], reverse=True)[:3]
            names = ", ".join(f"'{risks[r].get('name')}' ({per_year[r]:,.0f})" for r in busiest)
            raise ValidationError(
                f"The risks have {total:,.0f} expected events a year {'after' if residual else 'before'} controls. A "
                f"period can be closed with at most {MAX_BLOCK_EVENTS / BLOCK_YEARS:,.0f}. The busiest are {names}. "
                "Describe the busiest ones by their loss in a whole year: a frequency that is one event for certain "
                "(at most once a year, 100%), and an impact that is the total loss of a year.")


# =========================================================================
# Figures
# =========================================================================

def _is_uncertain(value: float, interval: Interval, share: float) -> bool:
    low, high = interval
    return low is None or high is None or not max(value - low, high - value) <= share * abs(value)


class _Scope:
    """The figures of one sum of risks (or one risk), from one block after another."""

    def __init__(self, dependent: bool) -> None:
        self.pool = pooled.Pool(PERCENTILES, STAGES, dependent)
        self.means: List[float] = []
        self.variances: List[float] = []
        self.any_loss: List[float] = []
        self.tvars: List[float] = []
        self.max = -np.inf

    def add(self, losses: np.ndarray) -> None:
        ordered = np.sort(losses)
        self.pool.add(ordered)
        self.means.append(float(losses.mean()))
        self.variances.append(float(losses.var()))
        self.any_loss.append(float((losses > 0).mean()))
        self.tvars.append(pooled.block_tvar(ordered, 99))
        self.max = max(self.max, float(ordered[-1]))

    def interval(self, figure: str) -> Interval:
        if figure != "tvar99":
            return self.pool.interval(int(figure[1:]))
        low, high = pooled.t_limits(self.pool.tvar(99), self.tvars, self.pool.level)
        least = self.pool.interval(99)[0]
        # the worst 1% of the years are never better than P99
        return (max(low, least) if low is not None and least is not None else low), high

    def value(self, figure: str) -> float:
        return self.pool.tvar(99) if figure == "tvar99" else self.pool.percentile(int(figure[1:]))

    def uncertain(self, figure: str, value: float, interval: Interval) -> bool:
        if figure != "tvar99":
            return _is_uncertain(value, interval, TARGET * float(stats.norm.ppf((1 + self.pool.level) / 2)))
        tail = abs(value) * self.pool.years / 100
        return _is_uncertain(value, interval, TVAR_TARGET) or (self.max > 0 and self.max > TVAR_LARGEST * tail)

    def figures(self) -> Dict[str, Any]:
        n = len(self.means)
        out: Dict[str, Any] = {
            "mean": float(np.mean(self.means)),
            # of all the years: the variance within the blocks and between their means
            "std": float(np.sqrt(np.mean(self.variances) + np.var(self.means))),
            "max": self.max,
            "prob_any_loss": float(np.mean(self.any_loss)),
        }
        intervals, uncertain = {}, []
        for figure in (*(f"p{p}" for p in PERCENTILES), "tvar99"):
            out[figure] = self.value(figure)
            interval = self.interval(figure)
            intervals[figure] = list(interval)
            if self.uncertain(figure, out[figure], interval):
                uncertain.append(figure)
        out["standard_error"] = {f: float(np.std(v, ddof=1)) / n ** 0.5 if n > 1 else None
                                 for f, v in (("mean", self.means), ("prob_any_loss", self.any_loss))}
        out["interval"] = intervals
        out["uncertain"] = uncertain
        return out


def _below(units: Dict[str, Dict[str, Any]]) -> Dict[str, Set[str]]:
    """Each unit with the units below it and itself."""
    return {uid: set(analytic._descendants(units, uid)) for uid in units}


class _Sums:
    """The annual losses of the units and the total in one block, one risk after another."""

    def __init__(self, risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]]):
        self.risks = risks
        self.total = np.zeros(BLOCK_YEARS)
        self.own = {uid: np.zeros(BLOCK_YEARS) for uid in units}

    def add(self, risk_id: str, losses: np.ndarray) -> None:
        self.total += losses
        unit = self.risks[risk_id].get("business_unit_id")
        if unit in self.own:
            self.own[unit] += losses

    def rolled_up(self, below: Dict[str, Set[str]]) -> Iterator[Tuple[str, np.ndarray]]:
        """One unit at a time, so they need not all be in memory."""
        for uid, members in below.items():
            losses = self.own[uid]
            others = [m for m in self.own if m in members and m != uid]
            yield uid, (sum((self.own[m] for m in others), losses) if others else losses)


class Simulation:
    """One basis (before or after controls) of the closing figures, extended block by block."""

    def __init__(self, risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]], residual: bool,
                 correlations: Sequence[Pair], policies: Sequence[Dict[str, Any]] = (),
                 copula: Any = None):
        self.risks, self.units, self.residual, self.copula = risks, units, residual, copula
        # the insurance in force on these risks; the net figures are only of the losses after controls
        self.policies = [p for p in policies if any(rid in risks for rid in p["risk_ids"])] if residual else []
        self.policy_of = {rid: i for i, p in enumerate(self.policies) for rid in p["risk_ids"] if rid in risks}
        self.covers = {rid: self.policies[i] for rid, i in self.policy_of.items() if ins.per_event(self.policies[i])}
        self.paid: List[List[float]] = [[] for _ in self.policies]  # each policy's mean recovery in every block
        self.correlations = [p for p in correlations if p[0] in risks and p[1] in risks and p[0] != p[1]]
        self.below = _below(units)
        _, self.term_info = risk_model.term_index(risks, residual)
        correlated = {rid for a, b, _ in self.correlations for rid in (a, b)}
        home = {rid: risks[rid].get("business_unit_id") for rid in correlated}
        has_term = {rid: {t["key"] for t in (risks[rid].get("consequences") or {}).get("terms", [])}
                    for rid in correlated}

        def scope(members: Callable[[str], bool]) -> _Scope:
            # the years of a single risk are independent of each other, also if it is reordered
            return _Scope(dependent=sum(1 for rid in correlated if members(rid)) > 1)

        self.total = scope(lambda rid: True)
        self.by_risk = {rid: _Scope(dependent=False) for rid in risks}
        self.own = {uid: scope(lambda rid, uid=uid: home[rid] == uid) for uid in units}  # type: ignore[misc]
        self.rolled_up = {uid: scope(lambda rid, uid=uid: home[rid] in self.below[uid])  # type: ignore[misc]
                          for uid in units}
        insured = {risks[rid].get("business_unit_id") for rid in self.policy_of}
        self.net_total = scope(lambda rid: True) if self.policies else None
        self.net_units = {uid: scope(lambda rid, uid=uid: home[rid] in self.below[uid])  # type: ignore[misc]
                          for uid in units if insured & self.below[uid]}
        self.net_paid: Dict[str, List[float]] = {uid: [] for uid in self.net_units}
        self.terms = {key: scope(lambda rid, key=key: key in has_term[rid]) for key in self.term_info}  # type: ignore[misc]
        self.thresholds: Optional[np.ndarray] = None  # of the exceedance curve, from the first block
        self.exceeded: List[np.ndarray] = []
        self.correlation: Optional[Dict[str, Any]] = None
        self.achieved: List[List[float]] = []

    @property
    def basis(self) -> str:
        return "residual" if self.residual else "inherent"

    @property
    def blocks(self) -> int:
        return self.total.pool.blocks

    def add_block(self, tick: Callable[[], None]) -> None:
        sums = _Sums(self.risks, self.units)
        terms = {key: np.zeros(BLOCK_YEARS) for key in self.term_info}
        capped = {key for key, i in self.term_info.items() if i.get("annual_cap") is not None}
        by_unit: Dict[str, Dict[Any, np.ndarray]] = {key: {} for key in capped}  # penalties per capped customer
        # what each policy covers in each unit: the recoveries under its per-event terms, else the losses
        claims: List[Dict[Any, np.ndarray]] = [{} for _ in self.policies]
        in_claims: Dict[str, Dict[Any, np.ndarray]] = {key: {} for key in capped}  # penalties that are part of them

        def use(risk_id: str, losses: np.ndarray, parts: Dict[str, np.ndarray]) -> None:
            sums.add(risk_id, losses)
            unit = self.risks[risk_id].get("business_unit_id")
            recovered = parts.pop(risk_model.RECOVERED, None)
            policy = self.policy_of.get(risk_id)
            if policy is not None:
                claims[policy][unit] = claims[policy].get(unit, 0) + (recovered if recovered is not None else losses)
            for key, values in parts.items():
                terms[key] += values
                if key in capped:
                    by_unit[key][unit] = by_unit[key].get(unit, 0) + values
                    if policy is not None:
                        in_claims[key][policy, unit] = in_claims[key].get((policy, unit), 0) + values
            self.by_risk[risk_id].add(losses)  # a risk's own figures are before the customers' annual caps

        correlation = risk_model.simulate_each(self.risks, BLOCK_YEARS, self.blocks + 1, self.residual,
                                               self.correlations, use, split=True, tick=tick, covers=self.covers,
                                               copula=self.copula)
        # the customers' annual penalty caps come off the units and the total, as in run_simulation
        for key, excess in risk_model.cap_excess(terms, self.term_info).items():
            safe = np.where(terms[key] > 0, terms[key], 1.0)
            for unit, values in by_unit[key].items():
                if unit in sums.own:
                    sums.own[unit] -= excess * values / safe
            sums.total -= excess
            for (policy, unit), values in in_claims[key].items():
                # (at most all of it: what the per-event terms recover can be less than the excess)
                claims[policy][unit] = np.maximum(claims[policy][unit] - excess * values / safe, 0.0)
        ceded = self._ceded(claims)
        for uid, losses in sums.rolled_up(self.below):
            self.rolled_up[uid].add(losses)
            if uid in self.net_units:
                paid = np.sum([v for unit, v in ceded.items() if unit in self.below[uid]], axis=0)
                self.net_units[uid].add(losses - paid)
                self.net_paid[uid].append(float(paid.mean()))
            self.own[uid].add(sums.own[uid])
            tick()
        for key, losses in terms.items():
            self.terms[key].add(losses)
            tick()
        total = sums.total
        if self.thresholds is None:
            positive = total[total > 0]
            self.thresholds = (np.unique(np.quantile(positive, np.linspace(0, 0.999, CURVE_POINTS)))
                               if positive.size else np.zeros(0))
        self.exceeded.append(np.array([np.mean(total > t) for t in self.thresholds]))
        if correlation:
            self.correlation = correlation
            self.achieved.append([p["achieved"] for p in correlation["pairs"]])
        if self.net_total is not None:
            self.net_total.add(total - np.sum(list(ceded.values()), axis=0))
        self.total.add(total)  # last: it counts the blocks

    def _ceded(self, claims: List[Dict[Any, np.ndarray]]) -> Dict[Any, np.ndarray]:
        """What the insurers pay of each unit's losses, year by year (the unit None: of risks without one)."""
        out: Dict[Any, np.ndarray] = {}
        for i, (policy, units) in enumerate(zip(self.policies, claims)):
            year = np.sum(list(units.values()), axis=0)
            paid = ins.paid_per_year(year, policy)
            self.paid[i].append(float(paid.mean()))
            safe = np.where(year > 0, year, 1.0)
            for unit, values in units.items():
                out[unit] = out.get(unit, 0) + paid * values / safe
        return out

    def report(self) -> Dict[str, Any]:
        """
        The same structure as other reports. Each set of figures also has the `interval` of every
        percentile and TVaR, and the names of those that are `uncertain`.
        """
        rows = [{"id": rid, "name": r["name"], "business_unit_id": r.get("business_unit_id"),
                 **self.by_risk[rid].figures()} for rid, r in self.risks.items()]
        rows.sort(key=lambda r: r["mean"], reverse=True)
        total = self.total.figures()
        thresholds = self.thresholds if self.thresholds is not None else np.zeros(0)
        out: Dict[str, Any] = {
            "engine": "closing",
            "n_trials": self.blocks * BLOCK_YEARS,
            "seed": None,
            "blocks": self.blocks,
            "residual": self.residual,
            "total": total,
            "diversification_benefit_p99": sum(r["p99"] for r in rows) - total["p99"],
            "loss_exceedance_curve": [{"loss": float(x), "prob_exceed": float(p)} for x, p
                                      in zip(thresholds, np.mean(self.exceeded, axis=0))],
            "risks": rows,
            "business_units": [{"id": uid, "name": u["name"], "parent_id": u.get("parent_id"),
                                "own": self.own[uid].figures(), "rolled_up": self.rolled_up[uid].figures()}
                               for uid, u in self.units.items()],
        }
        if self.terms:
            out["consequences"] = risk_model.consequence_report(
                {key: scope.figures() for key, scope in self.terms.items()}, self.term_info)
        if self.net_total is not None:
            recovered = [float(np.mean(p)) for p in self.paid]
            out["net_of_insurance"] = {
                "version": ins.VERSION,
                "policies": [{**p, "terms": ins.describe(p), "recovered_mean": r}
                             for p, r in zip(self.policies, recovered)],
                "premium": sum(float(p.get("premium") or 0.0) for p in self.policies),
                "recovered_mean": sum(recovered),
                "total": self.net_total.figures(),
                "business_units": [{"id": uid, "name": self.units[uid]["name"], "figures": scope.figures(),
                                    "recovered_mean": float(np.mean(self.net_paid[uid]))}
                                   for uid, scope in self.net_units.items()]}
        if self.correlation:  # the average of what each block achieved
            pairs = [{**p, "achieved": float(a)} for p, a
                     in zip(self.correlation["pairs"], np.mean(self.achieved, axis=0))]
            out["correlation"] = {**self.correlation, "pairs": pairs}
        return out

    def to_accept(self) -> List[Dict[str, Any]]:
        """The uncertain figures that must be accepted."""
        out = []
        for level, entity_id, name, scope in [("total", None, "Total", self.total)] + [
                ("unit", uid, u["name"], self.rolled_up[uid]) for uid, u in self.units.items()]:
            for figure in (f for b, lv, f in MUST_ACCEPT if (b, lv) == (self.basis, level)):
                value, interval = scope.value(figure), scope.interval(figure)
                if scope.uncertain(figure, value, interval):
                    out.append(describe(self.basis, level, entity_id, name, figure, value, interval))
        return out


def figure_id(basis: str, level: str, entity_id: Optional[str], figure: str) -> str:
    return ":".join([basis, level, *([entity_id] if entity_id else []), figure])


def describe(basis: str, level: str, entity_id: Optional[str], name: str, figure: str, value: float,
             interval: Sequence[Optional[float]]) -> Dict[str, Any]:
    return {"id": figure_id(basis, level, entity_id, figure), "basis": basis, "level": level, "entity_id": entity_id,
            "name": name, "figure": figure, "value": value, "low": interval[0], "high": interval[1]}


def all_uncertain(report: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """Every uncertain figure of the total, units and risks in a stored report of closing-2 or later."""
    for basis in ("residual", "inherent"):
        r = report[basis]
        for level, entity_id, name, figures in [
                ("total", None, "Total", r["total"]),
                *(("unit", u["id"], u["name"], u["rolled_up"]) for u in r["business_units"]),
                *(("risk", x["id"], x["name"], x) for x in r["risks"])]:
            for f in figures["uncertain"]:
                yield describe(basis, level, entity_id, name, f, figures[f], figures["interval"][f])
    net = report["residual"].get("net_of_insurance")
    for level, entity_id, name, figures in ([("total", None, "Total", net["total"])] + [
            ("unit", u["id"], u["name"], u["figures"]) for u in net["business_units"]]) if net else ():
        for f in figures["uncertain"]:
            yield describe("net", level, entity_id, name, f, figures[f], figures["interval"][f])


# =========================================================================
# The control
# =========================================================================

def _disagreement(above: int, over: int, years: int, percentile: float) -> float:
    """
    The p-value of an analytic percentile. `above` years were at least the amount minus its
    tolerance, `over` years more than the amount plus its tolerance. If the engine is as accurate
    as it promises, the first has at least the probability (1 - q)(1 - tolerance) and the second
    at most (1 - q)(1 + tolerance).
    """
    tail = 1 - percentile / 100
    too_few = float(stats.binom.cdf(above, years, tail * (1 - PROBABILITY_TOLERANCE)))
    too_many = float(stats.binom.sf(over - 1, years, tail * (1 + PROBABILITY_TOLERANCE)))
    return min(1.0, 2 * min(too_few, too_many))


def control(risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]],
            progress: Optional[Progress] = None) -> Dict[str, Any]:
    """
    Compares the engines (see above). Raises ControlError if they disagree, and AccuracyError if
    the analytic engine cannot calculate something. The result also has the analytic figures:
    they are what a period was closed with before closing-1.
    """
    def tick() -> None:
        if progress:
            progress(0, CONTROLLING)

    plain: Dict[str, Dict[str, Any]] = {rid: {**r, "drivers": [], "failures": None} for rid, r in risks.items()}
    expected = {basis: analytic.analyse(plain, units, residual=residual, tick=tick)
                for basis, residual in (("inherent", False), ("residual", True))}
    checks: List[Dict[str, Any]] = []
    for basis, report in expected.items():
        for level, entity_id, name, figures in [("total", None, "Total", report["total"])] + [
                ("unit", u["id"], u["name"], u["rolled_up"]) for u in report["business_units"]]:
            checks += [{"basis": basis, "level": level, "entity_id": entity_id, "name": name, "figure": f,
                        "analytic": figures[f], "std": figures["std"] or 0.0, "above": 0, "over": 0}
                       for f in CONTROL_FIGURES]
    wanted = tuple(int(f[1:]) for f in CONTROL_FIGURES)
    pools = {(c["basis"], c["entity_id"]): pooled.Pool(wanted, (CONTROL_BLOCKS,)) for c in checks}
    below = _below(units)
    for block in range(1, CONTROL_BLOCKS + 1):
        for basis in expected:
            sums, least = _Sums(plain, units), [0.0]

            def use(risk_id: str, losses: np.ndarray, _parts: Dict[str, np.ndarray], sums: _Sums = sums,
                    least: List[float] = least) -> None:
                sums.add(risk_id, losses)
                least[0] = min(least[0], float(losses.min()))

            risk_model.simulate_each(plain, BLOCK_YEARS, CONTROL_SEED + block, basis == "residual", None, use,
                                     split=True, tick=tick)
            scopes: List[Tuple[Optional[str], np.ndarray]] = [(None, sums.total)]
            scopes += list(sums.rolled_up(below))
            for entity_id, losses in scopes:
                ordered = np.sort(losses)
                pools[basis, entity_id].add(ordered)
                for c in (c for c in checks if c["basis"] == basis and c["entity_id"] == entity_id):
                    value = c["analytic"]
                    # with gains as well as losses, the promise is a share of the amount and the standard deviation
                    slack = TOLERANCE * (abs(value) + (c["std"] if least[0] < 0 else 0.0)) + 1e-9 * max(abs(value), 1e-9)
                    c["above"] += len(ordered) - int(np.searchsorted(ordered, value - slack, side="left"))
                    c["over"] += len(ordered) - int(np.searchsorted(ordered, value + slack, side="right"))
                tick()
            if progress:
                progress(1, CONTROLLING)
    years = CONTROL_BLOCKS * BLOCK_YEARS
    level = CONTROL_LEVEL / len(checks)
    for c in checks:
        c["p_value"] = _disagreement(c.pop("above"), c.pop("over"), years, float(c["figure"][1:]))
        c["simulated"] = pools[c["basis"], c["entity_id"]].percentile(int(c["figure"][1:]))
        del c["std"]
    disagreements = [c for c in checks if c["p_value"] < level]
    if disagreements:
        raise ControlError(disagreements)
    return {"years": years, "level": level, "checks": checks, "analytic": {
        basis: {"total": _kept(report["total"]), "risks": {r["id"]: _kept(r) for r in report["risks"]},
                "units": {u["id"]: _kept(u["rolled_up"]) for u in report["business_units"]}}
        for basis, report in expected.items()}}


def _kept(figures: Dict[str, Any]) -> Dict[str, float]:
    return {f: figures[f] for f in ("mean", "p50", "p90", "p99", "tvar99")}


# =========================================================================
# Everything
# =========================================================================

def simulate(risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]], correlations: Sequence[Pair],
             progress: Optional[Progress] = None, policies: Sequence[Dict[str, Any]] = (),
             copula: Any = None
             ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    The figures before and after controls, {"inherent": report, "residual": report}, and the
    uncertain ones that must be accepted. Both always have the same number of blocks. `policies`: the
    insurance in force; the residual report then has the figures `net_of_insurance`.
    """
    def tick() -> None:
        if progress:
            progress(0, SIMULATING)

    both = [Simulation(risks, units, residual, correlations, policies, copula) for residual in (False, True)]
    uncertain: List[Dict[str, Any]] = []
    for blocks in STAGES:
        while both[0].blocks < blocks:
            for s in both:
                s.add_block(tick)
                if progress:
                    progress(1, SIMULATING)
        uncertain = [u for s in both for u in s.to_accept()]
        if not uncertain:
            break
    return {"inherent": both[0].report(), "residual": both[1].report()}, uncertain


def calculate(risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]], correlations: Sequence[Pair],
              progress: Optional[Progress] = None, policies: Sequence[Dict[str, Any]] = (),
              copula: Any = None) -> Dict[str, Any]:
    """
    Everything a closing needs. The control comes first: it is the quickest to stop on. `copula`
    (dependence.Copula, default Gaussian) joins the correlated risks; a closing records it when it is
    not the default.
    """
    check_size(risks)  # before anything is simulated
    checked = control(risks, units, progress)
    reports, uncertain = simulate(risks, units, correlations, progress, policies, copula)
    inherent, residual = reports["inherent"]["total"], reports["residual"]["total"]
    out = {**reports,
            "reduction_in_expected_loss": inherent["mean"] - residual["mean"],
            "reduction_in_p99": inherent["p99"] - residual["p99"],
            "closing": {"method": METHOD, "blocks": reports["residual"]["blocks"], "block_years": BLOCK_YEARS,
                        "seeds": [1, reports["residual"]["blocks"]],
                        "control_seeds": [CONTROL_SEED + 1, CONTROL_SEED + CONTROL_BLOCKS],
                        "target": TARGET, "tvar_target": TVAR_TARGET, "interval_level": pooled.LEVEL,
                        "must_accept": [list(m) for m in MUST_ACCEPT],
                        "versions": versions(), "control": checked, "uncertain": uncertain}}
    if copula is not None and not copula.is_default:
        out["closing"]["copula"] = {**copula.as_dict(), "name": copula.name()}
    return out
