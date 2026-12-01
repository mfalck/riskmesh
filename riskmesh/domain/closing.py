"""
How the figures of a reporting period are calculated when it is closed (`closing-1`).

P50-P99 and TVaR come from Monte Carlo, with the correlations between risks and the drivers'
year-to-year variation, which the analytic engine cannot apply. The method is fixed: nobody
chooses the number of years or the seeds when a period is closed.

Blocks. The years are simulated in independent blocks, each with its own correlation step. A
figure is the average of the blocks. Its standard error is the larger of two:
* the spread between the blocks, divided by the square root of their number;
* for a percentile, half the distance between the percentiles one standard error of the
  probability below and above it (Woodruff 1952). Near a jump (say a 1.03% chance of a large
  loss, at P99) all blocks can agree by chance, and the spread alone would say 0.
There are 10 blocks, then 20 and at most 50, until P99 of the total and of every unit, before
and after controls, has a standard error of at most 1% of the amount. What still has not is
reported as uncertain.

Seeds. Block number i always has the seed i, in every period. Each risk has its own random
numbers (see run_simulation), so a risk that has not changed has the same events.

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
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import scipy
from scipy import stats

from . import analytic, risk_model
from .compound import PROBABILITY_TOLERANCE, TOLERANCE
from .errors import ConflictError

METHOD = "closing-1"       # bump when the method or anything below changes
BLOCK_YEARS = 100_000
STAGES = (10, 20, 50)      # blocks; more are only simulated if a figure is not accurate enough
TARGET = 0.01              # largest standard error of a P99 that must be accurate, as a share of the amount

CONTROL_BLOCKS = 10
CONTROL_SEED = 1_000_000   # added to the block number, so the control has other random numbers
CONTROL_LEVEL = 1e-4       # chance that a closing is stopped although the engines agree
CONTROL_FIGURES = ("p50", "p90", "p99")

PERCENTILES = (50, 80, 90, 95, 99)
FIGURES = ("mean", "std", "max", "prob_any_loss", *(f"p{p}" for p in PERCENTILES), "tvar99")
CURVE_POINTS = 20

Pair = Tuple[str, str, float]
Progress = Callable[[int, str], None]  # (blocks simulated since the last call, what is being done)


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


class _Scope:
    """The figures of one sum of risks (or one risk), from one block after another."""

    def __init__(self) -> None:
        self.blocks: List[List[float]] = []
        self.around: List[List[Tuple[float, float]]] = []  # per block and stage: percentiles below and above P99

    def add(self, losses: np.ndarray) -> None:
        stats = risk_model.loss_statistics(losses, PERCENTILES)
        self.blocks.append([stats[f] for f in FIGURES])
        levels = []
        for blocks in STAGES:
            error = float(np.sqrt(0.99 * 0.01 / (blocks * len(losses))))
            levels += [99 - 100 * error, min(99 + 100 * error, 100.0)]
        q = np.percentile(losses, levels)
        self.around.append([(float(q[2 * i]), float(q[2 * i + 1])) for i in range(len(STAGES))])

    def figures(self) -> Dict[str, Any]:
        values = np.array(self.blocks)
        n = len(values)
        mean = values.mean(axis=0)
        error = values.std(axis=0, ddof=1) / n ** 0.5 if n > 1 else np.full(len(FIGURES), np.inf)
        out: Dict[str, Any] = {f: float(v) for f, v in zip(FIGURES, mean)}
        out["max"] = float(values[:, FIGURES.index("max")].max())
        errors = {f: float(e) for f, e in zip(FIGURES, error) if f not in ("max", "std")}
        # the widths were prepared for each stage; use the one for this number of blocks (or the widest)
        stage = next((i for i, blocks in enumerate(STAGES) if blocks == n), 0)
        low, high = np.array(self.around)[:, stage].mean(axis=0)
        errors["p99"] = max(errors["p99"], float(high - low) / 2)
        out["standard_error"] = errors
        return out


class Simulation:
    """One basis (before or after controls) of the closing figures, extended block by block."""

    def __init__(self, risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]], residual: bool,
                 correlations: Sequence[Pair]):
        self.risks, self.units, self.residual = risks, units, residual
        self.correlations = list(correlations)
        self.total = _Scope()
        self.by_risk = {rid: _Scope() for rid in risks}
        self.own = {uid: _Scope() for uid in units}
        self.rolled_up = {uid: _Scope() for uid in units}
        self.terms: Dict[str, _Scope] = {}
        self.term_info: Dict[str, Dict[str, Any]] = {}
        self.thresholds: Optional[np.ndarray] = None  # of the exceedance curve, from the first block
        self.exceeded: List[np.ndarray] = []
        self.correlation: Optional[Dict[str, Any]] = None
        self.achieved: List[List[float]] = []

    @property
    def blocks(self) -> int:
        return len(self.total.blocks)

    def add_block(self) -> None:
        result = risk_model.run_simulation(self.risks, self.units, BLOCK_YEARS, seed=self.blocks + 1,
                                           residual=self.residual, correlations=self.correlations, split=True)
        total = result.total_losses()
        self.total.add(total)
        for rid, losses in result.risk_losses.items():
            self.by_risk[rid].add(losses)
        for uid in self.units:
            self.own[uid].add(result.unit_losses(uid, include_children=False))
            self.rolled_up[uid].add(result.unit_losses(uid))
        self.term_info = result.term_info
        for key in result.term_info:  # a block can have no event for a term
            losses = result.term_losses.get(key, np.zeros(BLOCK_YEARS))
            self.terms.setdefault(key, _Scope()).add(losses)
        if self.thresholds is None:
            positive = total[total > 0]
            self.thresholds = (np.unique(np.quantile(positive, np.linspace(0, 0.999, CURVE_POINTS)))
                               if positive.size else np.zeros(0))
        self.exceeded.append(np.array([np.mean(total > t) for t in self.thresholds]))
        if result.correlation:
            self.correlation = result.correlation
            self.achieved.append([p["achieved"] for p in result.correlation["pairs"]])

    def report(self) -> Dict[str, Any]:
        """The same structure as other reports, with a `standard_error` for each set of figures."""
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
        if self.correlation:
            pairs = [{**p, "achieved": float(a)} for p, a
                     in zip(self.correlation["pairs"], np.mean(self.achieved, axis=0))]
            out["correlation"] = {**self.correlation, "pairs": pairs}
        return out

    def uncertain(self) -> List[Dict[str, Any]]:
        """P99 of the total and of the units whose standard error is above the target."""
        basis = "residual" if self.residual else "inherent"
        out = []
        for level, entity_id, name, scope in [("total", None, "Total", self.total)] + [
                ("unit", uid, u["name"], self.rolled_up[uid]) for uid, u in self.units.items()]:
            figures = scope.figures()
            value, error = figures["p99"], figures["standard_error"]["p99"]
            if not error <= TARGET * abs(value):
                out.append({"id": ":".join([basis, level, *([entity_id] if entity_id else []), "p99"]),
                            "basis": basis, "level": level, "entity_id": entity_id, "name": name, "figure": "p99",
                            "value": value, "standard_error": error,
                            "relative_error": error / abs(value) if value else None})
        return out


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
    plain = {rid: {**r, "drivers": []} for rid, r in risks.items()}
    expected = {basis: analytic.analyse(plain, units, residual=residual)
                for basis, residual in (("inherent", False), ("residual", True))}
    checks: List[Dict[str, Any]] = []
    for basis, report in expected.items():
        for level, entity_id, name, figures in [("total", None, "Total", report["total"])] + [
                ("unit", u["id"], u["name"], u["rolled_up"]) for u in report["business_units"]]:
            checks += [{"basis": basis, "level": level, "entity_id": entity_id, "name": name, "figure": f,
                        "analytic": figures[f], "std": figures["std"] or 0.0, "above": 0, "over": 0, "values": []}
                       for f in CONTROL_FIGURES]
    for block in range(1, CONTROL_BLOCKS + 1):
        for basis in expected:
            result = risk_model.run_simulation(plain, units, BLOCK_YEARS, seed=CONTROL_SEED + block,
                                               residual=basis == "residual", split=True)
            gains = any(float(x.min()) < 0 for x in result.risk_losses.values())
            losses: Dict[Optional[str], np.ndarray] = {uid: result.unit_losses(uid) for uid in units}
            losses[None] = result.total_losses()
            for c in (c for c in checks if c["basis"] == basis):
                x, value = losses[c["entity_id"]], c["analytic"]
                # with gains as well as losses, the promise is a share of the amount and the standard deviation
                slack = TOLERANCE * (abs(value) + (c["std"] if gains else 0.0)) + 1e-9 * max(abs(value), 1e-9)
                c["above"] += int(np.count_nonzero(x >= value - slack))
                c["over"] += int(np.count_nonzero(x > value + slack))
                c["values"].append(float(np.percentile(x, float(c["figure"][1:]))))
            if progress:
                progress(1, "checking against the analytic engine")
    years = CONTROL_BLOCKS * BLOCK_YEARS
    level = CONTROL_LEVEL / len(checks)
    for c in checks:
        c["p_value"] = _disagreement(c.pop("above"), c.pop("over"), years, float(c["figure"][1:]))
        c["simulated"] = float(np.mean(c.pop("values")))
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


def calculate(risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]], correlations: Sequence[Pair],
              progress: Optional[Progress] = None) -> Dict[str, Any]:
    """Everything a closing needs. The control comes first: it is the quickest to stop on."""
    for residual in (False, True):  # before anything is simulated
        risk_model.check_simulation_size(risks, BLOCK_YEARS, residual, split=True)
    checked = control(risks, units, progress)
    reports, uncertain = simulate(risks, units, correlations, progress)
    inherent, residual_ = reports["inherent"]["total"], reports["residual"]["total"]
    return {**reports,
            "reduction_in_expected_loss": inherent["mean"] - residual_["mean"],
            "reduction_in_p99": inherent["p99"] - residual_["p99"],
            "closing": {"method": METHOD, "blocks": reports["residual"]["blocks"], "block_years": BLOCK_YEARS,
                        "seeds": [1, reports["residual"]["blocks"]],
                        "control_seeds": [CONTROL_SEED + 1, CONTROL_SEED + CONTROL_BLOCKS],
                        "target": TARGET, "versions": versions(), "control": checked, "uncertain": uncertain}}


def simulate(risks: Dict[str, Dict[str, Any]], units: Dict[str, Dict[str, Any]], correlations: Sequence[Pair],
             progress: Optional[Progress] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    The figures before and after controls, {"inherent": report, "residual": report}, and those
    that are still uncertain. Both always have the same number of blocks.
    """
    both = [Simulation(risks, units, residual, correlations) for residual in (False, True)]
    uncertain: List[Dict[str, Any]] = []
    for blocks in STAGES:
        while both[0].blocks < blocks:
            for s in both:
                s.add_block()
                if progress:
                    progress(1, "simulating")
        uncertain = [u for s in both for u in s.uncertain()]
        if not uncertain:
            break
    return {"inherent": both[0].report(), "residual": both[1].report()}, uncertain
