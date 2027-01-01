"""
From the register to figures: which risks a calculation covers, how their dependence is included, which engine is used,
and the reports on the total. The mathematics is in domain/; nothing here is stored (see runs.py for that).
"""

import logging
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from ..domain import analytic, audit, common_failure, risk_model
from ..domain import dependence as copulas
from ..domain.errors import NotFoundError, ValidationError
from ..domain.models import BusinessUnit, Customer, Risk
from .core import ServiceCore, _package_version

log = logging.getLogger(__name__)
# the copula of the calculation this thread is in (None: the one chosen), see RiskService._with_copula
_PINNED_COPULA: ContextVar[Optional[copulas.Copula]] = ContextVar("riskmesh_copula", default=None)


# How far every pair of risks is moved from what is stated towards always having their bad years together.
STRONGER = (0.0, 0.1, 0.25, 0.5)
STRONGER_NOTE = ("Nobody can measure how much rare events hang together. If a small step raises the P99 a lot, the P99 rests on "
                 "that assumption: say so when you report it. The steps change no other figure.")


class Quantification(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _analysis_inputs(self, unit_id: Optional[str]) -> Dict[str, Any]: ...
        def _driver_links(self, levels: Optional[Dict[str, float]] = None) -> Dict[str, List[Dict[str, Any]]]: ...
        def _graph(self) -> Dict[str, Any]: ...
        def _open_units(self) -> List[BusinessUnit]: ...
        def _own_loss_terms(self, risk: Risk, customer: Customer, g: Dict[str, Any]) -> List[Dict[str, Any]]: ...
        def appetites_for(self, unit_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
        def calibrate_risk(self, risk_id: str, expert_years: float = 2.0, expert_events: float = 5.0,
                           since: Optional[str] = None, today: Optional[date] = None) -> Dict[str, Any]: ...
        def correlation_pairs(self, risk_ids=None) -> List[Tuple[str, str, float]]: ...
        def customer_profile(self, customer_id: str) -> Dict[str, Any]: ...
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def get_customer(self, customer_id: str) -> Customer: ...
        def get_risk(self, risk_id: str) -> Risk: ...
        def insurance_block(self, report: Dict[str, Any], unit_id: Optional[str], residual: bool,
                            dependent: bool = False) -> Optional[Dict[str, Any]]: ...
        def list_risks(self, unit_id: Optional[str] = None, category: Optional[str] = None,
                       include_children: bool = False) -> List[Risk]: ...
        def non_monetary_figures(self, scope: Optional[str] = None, residual: bool = True,
                                 economic_mean: Optional[float] = None,
                                 engine: Optional[Dict[str, Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]: ...
        def objective_specs(self, risk_ids=None) -> List[Dict[str, Any]]: ...
        def policy_specs(self, risk_ids=None, status: str = "IN_FORCE") -> List[Dict[str, Any]]: ...
        def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...

    # How much to calculate (analysis.interactive / analysis.reports in the config): "exact" adds the
    # risks up exactly with the analytic engine and leaves their dependence out (said in a note);
    # "full" includes the dependence: exactly where the analytic engine can (domain/conditional.py),
    # otherwise by simulation.
    calculation: Dict[str, str] = {"interactive": "exact", "reports": "full"}
    # How correlated risks' bad years are joined (analysis.copula, degrees_of_freedom and tail_stress in
    # the config; see domain/dependence.py). The Gaussian copula without stress is the default.
    _chosen_copula: copulas.Copula = copulas.GAUSSIAN

    @property
    def copula(self) -> copulas.Copula:
        """The copula of the calculation this thread is in, or the one chosen."""
        return _PINNED_COPULA.get() or self._chosen_copula

    @contextmanager
    def _with_copula(self, copula: copulas.Copula) -> Iterator[None]:
        """
        One copula for a whole calculation in this thread, whatever is chosen meanwhile: the API's
        requests share this service, so a result must never be stored under another copula than its own.
        """
        token = _PINNED_COPULA.set(copula)
        try:
            yield
        finally:
            _PINNED_COPULA.reset(token)

    def set_copula(self, copula: Optional[str] = None, degrees_of_freedom: Optional[float] = None,
                   tail_stress: Optional[float] = None) -> Dict[str, Any]:
        """
        Chooses the copula for the calculations of this service from now on (checked; ValidationError if
        not allowed). Stored runs keep theirs: the copula is part of a run's settings when it is not the
        default, so a run with another one is never reused for it.
        """
        self._chosen_copula = copulas.Copula.make(copula, degrees_of_freedom, tail_stress)
        return self.copula_info()

    def copula_info(self) -> Dict[str, Any]:
        """The copula in use, in words too, and what can be chosen."""
        return {**self.copula.as_dict(), "name": self.copula.name(), "default": self.copula.is_default,
                "choices": list(copulas.COPULAS), "reach": self._copula_reach(self.repo.list(Risk)),
                "degrees_of_freedom_range": [copulas.LEAST_DEGREES_OF_FREEDOM, copulas.MOST_DEGREES_OF_FREEDOM]}

    def _copula_reach(self, risks: List[Risk], means: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        """
        How much of the portfolio the t-copula or the tail stress can reach: only risks with a correlation. The
        others keep their independence in the worst years too, so the stress depends on which pairs are entered.
        """
        ids = [r.id for r in risks]
        paired = {i for a, b, rho in self.correlation_pairs(ids) if rho for i in (a, b)}
        if means is None:
            g = self._graph()
            means = {r.id: float(self.risk_scores(r, g)["residual"]["expected_annual_loss"] or 0) for r in risks}
        total = sum(means.values())
        return {"risks": len(paired), "of": len(ids),
                "share_of_expected_loss": sum(means.get(i, 0.0) for i in paired) / total if total else 0.0}

    def _copula_params(self) -> Dict[str, Any]:
        """For a run's settings: the copula, only when it is not the default (earlier runs keep their fingerprints)."""
        return {} if self.copula.is_default else {"copula": self.copula.as_dict()}

    @staticmethod
    def _customer_scope(scope: Optional[str]):
        """("customer"|"customer-own", customer id) for a customer scope, else None."""
        if scope and scope.startswith(("customer:", "customer-own:")):
            kind, _, cid = scope.partition(":")
            return kind, cid
        return None

    def _scoped_risks(self, scope: Optional[str]) -> List[Risk]:
        """
        The risks a report covers. scope is a business unit id (with its children), or
        "customer:<id>" / "customer-own:<id>": the risks that can hit the customer's services,
        directly or through the suppliers behind them.
        """
        cs = self._customer_scope(scope)
        if cs:
            ids = {r["id"] for r in self.customer_profile(cs[1])["risks"]}
            return [r for r in self.repo.list(Risk) if r.id in ids]
        return self.list_risks(scope, include_children=True) if scope else self.repo.list(Risk)

    def _scoped_engine(self, risks: List[Risk], scope: Optional[str]) -> Dict[str, Dict[str, Any]]:
        """
        The engine view of the risks. For "customer-own:<id>" each risk becomes the customer's own
        loss: its outage hours times the customer's loss per outage hour (risks that take nothing
        down cost the customer nothing measurable here and are left out).
        """
        engine = self.engine_risks(risks)
        cs = self._customer_scope(scope)
        if not cs or cs[0] != "customer-own":
            return engine
        c = self.get_customer(cs[1])
        if not c.own_loss_per_outage_hour:
            raise ValidationError(f"Set {c.name}'s own loss per outage hour to see the customer's perspective.")
        g = self._graph()
        by_id = {r.id: r for r in risks}
        out = {}
        for rid, d in engine.items():
            if not (d.get("outage_hours") or d.get("residual_outage_hours")):
                continue
            terms = self._own_loss_terms(by_id[rid], c, g)
            if not terms:   # a backup takes over at once, and always works
                continue
            zero = {"dist": "fixed", "value": 0}
            out[rid] = {**d, "impact": zero, "residual_impact": zero if d.get("residual_impact") else None,
                        "consequences": {"terms": terms}}
        if not out:
            raise ValidationError(f"None of the risks to {c.name}'s services has an outage duration that takes "
                                  "them down, so the customer's own loss cannot be estimated.")
        return out

    def simulate(self, n_trials: int = 50_000, seed: Optional[int] = 42,
                 residual: bool = True, unit_id: Optional[str] = None) -> risk_model.SimulationResult:
        """Monte Carlo simulation of all risks (or those under unit_id). seed None: other years each time."""
        if not 100 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 100 and 1,000,000.")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to simulate.")
        units = {u.id: u.to_dict() for u in self._open_units()}
        engine = self._scoped_engine(risks, unit_id)
        own = unit_id and unit_id.startswith("customer-own:")   # the customer's own loss: not our insurance
        return risk_model.run_simulation(engine, units, n_trials=n_trials, seed=seed,
                                         residual=residual,
                                         correlations=self.correlation_pairs([r.id for r in risks]),
                                         policies=None if own else self.policy_specs(list(engine)),
                                         copula=self.copula)

    def tail_contributions(self, n_trials: int = 100_000, seed: Optional[int] = 42, residual: bool = True,
                           unit_id: Optional[str] = None, level: float = 99, engine: str = "auto") -> Dict[str, Any]:
        """
        Which risks, units and categories cause the bad years (see _tail_contributions). Remembered
        while the data is unchanged (see services/memo.py), except Monte Carlo without a seed.
        """
        if seed is None and engine != "independent":
            return self._tail_contributions(n_trials, seed, residual, unit_id, level, engine)
        return self._remembered("tail", {"n_trials": n_trials, "seed": seed, "residual": residual, "level": level,
                                         "engine": engine}, unit_id,
                                lambda: self._tail_contributions(n_trials, seed, residual, unit_id, level, engine))

    def _tail_contributions(self, n_trials: int, seed: Optional[int], residual: bool,
                            unit_id: Optional[str], level: float, engine: str) -> Dict[str, Any]:
        """
        Which risks, units and categories cause the bad years: TVaR at `level` split over the
        risks (Euler allocation). Not stored as a run.

        engine="analytic": exact, without simulation (euler.py); also with drivers that vary from
        year to year and correlations, where domain/conditional.py can integrate them out.
        engine="independent": exact as well, leaving the correlations and the drivers' variation out
        (said in a note). engine="monte_carlo": from `n_trials` simulated years, with each
        contribution's standard error; the same data and seed give the same figures. engine="auto"
        (the default) is analytic where it can be, and says why when it is not.
        """
        from ..domain import euler
        if not 50 <= level <= 99.9:
            raise ValidationError("level must be between 50 and 99.9.")
        if engine not in ("auto", "analytic", "independent", "monte_carlo"):
            raise ValidationError("engine must be auto, analytic, independent or monte_carlo.")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        why_simulate = self._needs_simulation(risks, unit_id)
        left_out = why_simulate if engine == "independent" else None
        if left_out:
            why_simulate = None
        if why_simulate and engine in ("auto", "analytic") and self._dependence_exactly(unit_id):
            from ..domain.conditional import Joint
            specs = self._scoped_engine(risks, unit_id)
            try:
                joint = Joint(specs, residual, self.correlation_pairs(list(specs)), self.copula)
                alloc = joint.tail_contributions(specs, level)
            except analytic.AccuracyError as e:
                if engine == "analytic":
                    raise ValidationError(str(e)) from e
            else:
                units = {u.id: u.to_dict() for u in self._open_units()}
                result = {"engine": "analytic", "n_trials": None, "seed": None, "vary_drivers": True,
                          **risk_model.allocation_breakdown(alloc, specs, units,
                                                            {rid: joint.annual_loss(rid).mean for rid in specs})}
                result["residual"] = residual
                result["note"] = self._exact_note(risks, unit_id, why_simulate)
                return result
        if engine == "analytic" and why_simulate:
            raise ValidationError(f"The contributions cannot be calculated exactly: {why_simulate}. "
                                  "Use Monte Carlo.")
        if engine != "monte_carlo" and not why_simulate:
            specs = self._scoped_engine(risks, unit_id)
            try:
                losses = {rid: analytic.annual_loss(analytic._specs(r, residual)) for rid, r in specs.items()}
                alloc = euler.contributions(losses, level)
            except analytic.AccuracyError as e:
                if engine in ("analytic", "independent"):
                    raise ValidationError(str(e)) from e
                why_simulate = str(e)
            else:
                units = {u.id: u.to_dict() for u in self._open_units()}
                result = {"engine": "analytic", "n_trials": None, "seed": None,
                          **risk_model.allocation_breakdown(alloc, specs, units,
                                                            {rid: d.mean for rid, d in losses.items()})}
                result["residual"] = residual
                if left_out:
                    result["note"] = (f"Exact, as if the risks were independent: {left_out}, and that is "
                                      "left out here.")
                return result
        result = self.simulate(n_trials, seed, residual, unit_id).tail_allocation(level)
        result["residual"] = residual
        notes = []
        if why_simulate and engine == "auto":
            notes.append(f"Simulated, because {why_simulate}; each contribution has a standard error.")
        if result["tail_years"] < 100:
            notes.append(f"Only {result['tail_years']} simulated years are in the tail, so the contributions "
                         "are uncertain: see their standard errors, or simulate more years.")
        if notes:
            result["note"] = " ".join(notes)
        return result

    def _remembered(self, kind: str, params: Dict[str, Any], unit_id: Optional[str],
                    calculate: Callable[[], Any]) -> Any:
        """
        The result of a heavy calculation, remembered under a fingerprint of what was asked, the
        data it reads (that of a run, see _analysis_inputs, plus every objective and the risks'
        categories) and the engines' versions (see services/memo.py).
        """
        from ..domain import conditional
        from .memo import MEMO
        copula = self.copula   # read once: the key and the calculation must agree
        risks = self._scoped_risks(unit_id)
        engine = self._scoped_engine(risks, unit_id) if risks else {}
        key = audit.sha256({
            # the storage too: two workspaces with the same data never share a result, so the time an
            # answer takes cannot tell one workspace what another has just calculated
            "store": id(self.repo),
            "kind": kind, "params": params, "unit_id": unit_id, "inputs": self._analysis_inputs(unit_id),
            "objectives": self.objective_specs(), "categories": {rid: d.get("category") for rid, d in engine.items()},
            "versions": [analytic.ENGINE_VERSION, analytic.DEFAULT_POINTS, risk_model.ENGINE_VERSION, risk_model.SAMPLING,
                         risk_model.STATISTICS, conditional.VERSION, _package_version()],
            "copula": copula.as_dict()})

        def pinned() -> Any:
            with self._with_copula(copula):
                return calculate()
        return MEMO.get(key, pinned)

    def prepare_figures(self) -> List[str]:
        """
        Calculates in advance what the pages and reports ask for in the full mode (see engine_for),
        so they are ready when opened: the tail split of the heat map, the objectives' and the
        appetite's figures, and the whole portfolio's figures of the customer reports. Remembered
        (see _remembered); nothing is stored. Only when something makes the risks depend on each
        other (otherwise the full mode is the exact one, and quick). Returns what was prepared; a
        figure that cannot be calculated is left for its page, which says why.
        """
        from .customer_report import REPORT_TRIALS
        from .objectives import CHECK_TRIALS
        if not self.dependence():
            return []
        done = []
        engine, _, vary = self.engine_for("interactive", full=True)
        reports, _, reports_vary = self.engine_for("reports")
        work: List[Tuple[str, Callable[[], Any]]] = [
            ("tail contributions", lambda: self.tail_contributions(50_000, 42, True, None, 99, "auto")),
            ("objectives", lambda: self.simulation_report(CHECK_TRIALS, 42, residual=True, engine=engine,
                                                          vary_drivers=vary)),
            ("appetite", lambda: self.compare_inherent_residual(CHECK_TRIALS, 42, None, engine, vary)),
            ("customer reports", lambda: self.simulation_report(REPORT_TRIALS, 42, engine=reports,
                                                                vary_drivers=reports_vary)),
        ]
        for name, calculate in work:
            try:
                calculate()
            except (ValidationError, ValueError) as e:
                log.info("Not prepared (%s): %s", name, e)
            else:
                done.append(name)
        return done

    def input_sensitivity(self, swing: float = 0.2, unit_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Which estimates the total depends on most: every risk's frequency and loss per event moved
        `swing` down and up, one at a time, exactly (see domain/sensitivity.py). Remembered while the
        data is unchanged (see _remembered); nothing is stored.
        """
        from ..domain import sensitivity
        if isinstance(swing, bool) or not isinstance(swing, (int, float)) or not 0.01 <= swing <= 0.9:
            raise ValidationError("swing must be between 0.01 and 0.9 (0.2 is 20% down and up).")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")

        def calculate() -> Dict[str, Any]:
            try:
                out = sensitivity.tornado(self._scoped_engine(risks, unit_id), self.appetites_for(unit_id),
                                          float(swing))
            except analytic.AccuracyError as e:
                raise ValidationError(str(e)) from e
            dependence = self.dependence(unit_id)
            if dependence:
                out["notes"].append(f"In the model {dependence[0].lower() + dependence[1:]}; that is left out "
                                    "here, so the figures are those of independent risks.")
            return out
        return self._remembered("sensitivity", {"swing": float(swing)}, unit_id, calculate)

    def _calibrated_interval(self, risk_id: str) -> Optional[Tuple[float, float]]:
        """The 90% interval of the risk's frequency from calibration with incidents, when there is one."""
        try:
            c = self.calibrate_risk(risk_id)
        except (ValidationError, ValueError):
            return None   # no calibration for this risk: its source decides
        interval = (c.get("frequency") or {}).get("interval")
        return (float(interval[0]), float(interval[1])) if c.get("has_evidence") and interval else None

    def input_uncertainty(self, draws: int = 100, seed: int = 42, unit_id: Optional[str] = None,
                          stop: Optional[Callable[[], bool]] = None,
                          progress: Optional[Callable[[int, str], None]] = None,
                          common: Optional[float] = None, shared: Optional[float] = None) -> Dict[str, Any]:
        """
        The figures as ranges from the uncertainty of the estimates: each risk's frequency and loss
        factors (its own, from calibration with incidents, or from the source of its estimates) drawn
        `draws` times, each draw exact (see domain/uncertainty.py). Remembered while the data is
        unchanged (see _remembered); nothing is stored. `stop` (true: stop, PreparationStopped) and
        `progress` (percent, what) are for a calculation in a thread.
        """
        from ..domain import uncertainty
        if isinstance(draws, bool) or not isinstance(draws, int) or not 20 <= draws <= 5_000:
            raise ValidationError("draws must be a whole number from 20 to 5,000.")
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")

        def calculate() -> Dict[str, Any]:
            engine = self._scoped_engine(risks, unit_id)
            factors = {}
            for r in risks:
                if r.id not in engine:  # a customer's own loss leaves some out
                    continue
                factors[r.id] = uncertainty.factors(engine[r.id], self._calibrated_interval(r.id))
            def tick(done: int) -> None:
                if stop is not None and stop():
                    from .closing import PreparationStopped
                    raise PreparationStopped("The calculation was stopped.")
                if progress is not None:
                    progress(int(100 * done / draws), f"draw {done} of {draws}")
            try:
                out = uncertainty.propagate(engine, factors, self.appetites_for(unit_id), draws, seed, tick,
                                            common=uncertainty.COMMON if common is None else common,
                                            shared=uncertainty.SHARED if shared is None else shared,
                                            units={u.id: u.to_dict() for u in self.repo.list(BusinessUnit)})
            except analytic.AccuracyError as e:
                raise ValidationError(str(e)) from e
            except ValueError as e:
                raise ValidationError(str(e)) from e
            dependence = self.dependence(unit_id)
            if dependence:
                out["notes"].append(f"In the model {dependence[0].lower() + dependence[1:]}; that is left out "
                                    "here, so the ranges are those of independent risks.")
            return out
        return self._remembered("uncertainty", {"draws": draws, "seed": seed, "common": common, "shared": shared},
                                unit_id, calculate)

    def dependence_bounds(self, residual: bool = True, unit_id: Optional[str] = None, n_trials: int = 50_000,
                          seeds: Sequence[int] = (1, 2, 3, 4, 5)) -> Dict[str, Any]:
        """
        The total's P99 and TVaR with independent risks, as modelled and with full correlation, and
        how steady the simulation is across `seeds` (see domain/bounds.py). Remembered while the data
        is unchanged (see _remembered); nothing is stored.
        """
        if not 1_000 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 1,000 and 1,000,000.")
        seeds = tuple(int(s) for s in seeds)
        if not 1 <= len(seeds) <= 20 or len(set(seeds)) != len(seeds):
            raise ValidationError("Give between 1 and 20 different seeds.")
        if n_trials * len(seeds) > 2_000_000:
            raise ValidationError("At most 2,000,000 simulated years in all: use fewer trials or seeds.")
        return self._remembered("bounds", {"residual": residual, "n_trials": n_trials, "seeds": list(seeds)},
                                unit_id, lambda: self._dependence_bounds(residual, unit_id, n_trials, seeds))

    def _dependence_bounds(self, residual: bool, unit_id: Optional[str], n_trials: int,
                           seeds: Sequence[int]) -> Dict[str, Any]:
        from ..domain import bounds
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to analyse.")
        units = {u.id: u.to_dict() for u in self._open_units()}
        engine = self._scoped_engine(risks, unit_id)
        pairs = self.correlation_pairs([r.id for r in risks])
        dependent = self.dependence(unit_id) is not None
        try:
            independent = analytic.analyse(engine, units, residual=residual)
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e
        exact, why = None, ""
        if dependent:
            try:
                self._joint(risks, unit_id)
                exact = analytic.analyse(engine, units, residual=residual, vary_drivers=True,
                                         correlations=pairs, copula=self.copula)["total"]
            except (analytic.AccuracyError, ValueError) as e:  # the simulation stands in for it
                why = str(e).replace(" Use Monte Carlo instead.", "")
        simulated = [(seed, self.simulate(n_trials, seed, residual, unit_id).report()["total"]) for seed in seeds]
        report = bounds.summarise(independent["total"], independent["risks"], exact, simulated, n_trials,
                                  dependent, any(rho < 0 for _, _, rho in pairs),
                                  copula=self.copula if pairs else None)
        report["residual"] = residual
        report["stronger"] = self._stronger(engine, pairs, units, residual, n_trials, seeds[0])
        if exact is None and dependent:
            report["notes"].append("The modelled figures are the average of the seeds, because the dependence "
                                   f"cannot be calculated exactly here ({why[:1].lower() + why[1:].rstrip('.')}).")
        return report

    def _total_with(self, engine: Dict[str, Dict[str, Any]], pairs: Sequence[Tuple[str, str, float]],
                    residual: bool) -> Dict[str, float]:
        """The total's figures with the dependence, without simulation (AccuracyError when it cannot be done)."""
        from ..domain.conditional import Joint
        caps = analytic.binding_caps(engine, residual)
        if caps:
            raise analytic.AccuracyError("An annual cap on penalties joins the risks behind it.")
        s = Joint(engine, residual, pairs, self.copula).total(engine).statistics((90, 99))
        return {k: float(s[k]) for k in ("mean", "p90", "p99", "tvar99")}

    def _total_simulated(self, engine: Dict[str, Dict[str, Any]], pairs: Sequence[Tuple[str, str, float]],
                         units: Dict[str, Dict[str, Any]], residual: bool, n_trials: int, seed: int) -> Dict[str, float]:
        s = risk_model.run_simulation(engine, units, n_trials=n_trials, seed=seed, residual=residual,
                                      correlations=list(pairs), copula=self.copula).report()["total"]
        return {k: float(s[k]) for k in ("mean", "p90", "p99", "tvar99")}

    def _totals_alike(self, cases: Sequence[Tuple[Dict[str, Dict[str, Any]], Sequence[Tuple[str, str, float]]]],
                      units: Dict[str, Dict[str, Any]], residual: bool, n_trials: int, seed: int
                      ) -> Tuple[List[Dict[str, float]], str]:
        """The total of each (risks, correlations), all exactly or all simulated with the same draws, and which."""
        try:
            return [self._total_with(e, p, residual) for e, p in cases], "exact"
        except (analytic.AccuracyError, ValueError):
            return [self._total_simulated(e, p, units, residual, n_trials, seed) for e, p in cases], "simulation"

    def _stronger(self, engine: Dict[str, Dict[str, Any]], pairs: Sequence[Tuple[str, str, float]],
                  units: Dict[str, Dict[str, Any]], residual: bool, n_trials: int, seed: int) -> Optional[Dict[str, Any]]:
        """
        What the total would be if the risks had their bad years together more than stated: every pair moved a share of
        the way to full correlation (dependence.strengthened). Changes no other figure. None with one risk only.
        """
        if len(engine) < 2:
            return None
        found, source = self._totals_alike([(engine, copulas.strengthened(list(engine), pairs, s)) for s in STRONGER],
                                           units, residual, n_trials, seed)
        base = found[0]
        steps = [{"share": s, **row, **{f"{k}_change": (row[k] / base[k] - 1.0) if base[k] > 0 else None
                                        for k in ("p90", "p99", "tvar99")}} for s, row in zip(STRONGER, found)]
        return {"steps": steps, "source": source, "note": STRONGER_NOTE}

    def dependence(self, unit_id: Optional[str] = None) -> Optional[str]:
        """What makes the risks (of a unit, with the units below it) depend on each other, or None."""
        risks = self._scoped_risks(unit_id)
        return self._needs_simulation(risks, unit_id) if risks else None

    def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                   full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]:
        """
        (engine, note on the dependence or None, vary_drivers) for a calculation. purpose
        "interactive" (pages one clicks through) or "reports" picks the mode from `calculation`;
        `full` overrides it. Exact: the analytic engine, the dependence left out. Full: the analytic
        engine with the dependence (vary_drivers: the drivers' variation from year to year and the
        correlations, see domain/conditional.py) where it can integrate it out; otherwise Monte
        Carlo. Independent risks: the analytic engine (exact then).
        """
        if purpose not in self.calculation:
            raise ValidationError("purpose must be 'interactive' or 'reports'.")
        if full is None:
            full = self.calculation[purpose] == "full"
        why = self.dependence(unit_id)
        if not why:
            return "analytic", None, False
        if not full:
            return "analytic", f"Exact, as if the risks were independent: {why}, and that is left out here.", False
        if self._dependence_exactly(unit_id):
            return "analytic", self._exact_note(self._scoped_risks(unit_id), unit_id, why), True
        if not self.copula.is_default and self.correlation_pairs([r.id for r in self._scoped_risks(unit_id)]):
            reason = self._why_not_exactly(unit_id) or ""
            return "monte_carlo", (f"Simulated, because {why}, joined by a {self.copula.name()}, which the analytic "
                                   f"engine cannot integrate out here ({reason})."), False
        return "monte_carlo", f"Simulated, because {why}.", False

    def _dependence_exactly(self, unit_id: Optional[str] = None) -> bool:
        """Whether the analytic engine can include the dependence (drivers that vary, correlations)."""
        risks = self._scoped_risks(unit_id)
        if not risks:
            return False
        try:
            self._joint(risks, unit_id)
        except analytic.AccuracyError:
            return False
        return True

    def _why_not_exactly(self, unit_id: Optional[str] = None) -> Optional[str]:
        """Why the analytic engine cannot include the dependence here (None if it can, or nothing depends)."""
        risks = self._scoped_risks(unit_id)
        if not risks:
            return None
        try:
            self._joint(risks, unit_id)
        except analytic.AccuracyError as e:
            return str(e)
        return None

    def _exact_note(self, risks: List[Risk], unit_id: Optional[str], why: str) -> str:
        """The note on a result that includes the dependence without simulation."""
        engine = self._scoped_engine(risks, unit_id)
        what = []
        if any(float(link.get("sigma") or 0) > 0 for d in engine.values() for link in d.get("drivers") or []):
            what.append("the drivers' variation from year to year")
        if any(common_failure.links(d, True) for d in engine.values()):
            what.append("the years when controls fail together")
        if self.correlation_pairs([r.id for r in risks]):
            what.append("the correlations" if self.copula.is_default else f"the correlations ({self.copula.name()})")
        return f"Exact, with {' and '.join(what)} ({why})."

    @staticmethod
    def _binding_caps(engine: Dict[str, Dict[str, Any]]) -> List[str]:
        """The customers whose annual penalty cap can be reached, before or after controls."""
        return sorted(set(analytic.binding_caps(engine, True)) | set(analytic.binding_caps(engine, False)))

    def _joint(self, risks: List[Risk], unit_id: Optional[str]) -> None:
        """Raises an AccuracyError when the analytic engine cannot include the dependence between the risks."""
        from ..domain.conditional import Joint
        engine = self._scoped_engine(risks, unit_id)
        caps = self._binding_caps(engine)
        if caps:
            raise analytic.AccuracyError(f"The annual cap on the penalties to {', '.join(caps)} joins the risks "
                                         "behind them.")
        Joint(engine, True, self.correlation_pairs([r.id for r in risks]), self.copula)

    def _needs_simulation(self, risks: List[Risk], unit_id: Optional[str]) -> Optional[str]:
        """Why these risks cannot be added up exactly (they are not independent), or None."""
        pairs = self.correlation_pairs([r.id for r in risks])
        engine = self._scoped_engine(risks, unit_id)
        varying = sum(any(float(link.get("sigma") or 0) > 0 for link in d.get("drivers") or [])
                      for d in engine.values())
        reasons = []
        if pairs:
            reasons.append(f"{len(pairs)} pairs of risks are correlated")
        if varying:
            reasons.append(f"{varying} risks depend on drivers that vary from year to year")
        failing = sum(bool(common_failure.links(d, True)) for d in engine.values())
        if failing:
            reasons.append(f"{failing} {'risk gets' if failing == 1 else 'risks get'} worse in the years when controls fail together")
        caps = self._binding_caps(engine)
        if caps:
            reasons.append(f"the annual cap on the penalties to {', '.join(caps)} can be reached")
        return " and ".join(reasons) or None

    def risk_spec(self, risk_id: str, residual: bool = True, event_id: Optional[str] = None) -> Tuple[Any, Any]:
        """
        The frequency and loss of one event of a risk as the engine sees it (the loss incl. the
        consequences of outages, as a Severity), or of one of its events.
        """
        risk = self.get_risk(risk_id)
        engine = self.engine_risks([risk])[risk.id]
        if event_id is None:
            return analytic._specs(engine, residual)
        event = next((e for e in engine.get("events") or [] if e["id"] == event_id), None)
        if event is None:
            raise NotFoundError(f"Risk '{risk.name}' has no event {event_id}.")
        return ((residual and event.get("residual_frequency")) or event["frequency"],
                (residual and event.get("residual_impact")) or event["impact"])

    def risk_curves(self, risk_id: str, residual: bool = True, event_id: Optional[str] = None) -> Dict[str, Any]:
        """The loss curve of a risk or one of its events, the density of one event's loss and the figures."""
        from ..domain import curves
        try:
            return curves.risk_curves(*self.risk_spec(risk_id, residual, event_id))
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e

    def impact_preview(self, impact: Dict[str, Any]) -> Dict[str, Any]:
        """The loss of one event as `impact` gives it: its density, mean and percentiles (nothing is stored)."""
        from ..domain import curves
        try:
            risk_model.check_impact(impact)
            return curves.event_preview(impact)
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e
        except (ValueError, TypeError, AttributeError, KeyError, ArithmeticError) as e:
            raise ValidationError(f"The loss per event: {e}") from e

    def total_curves(self, residual: bool = True, unit_id: Optional[str] = None) -> Dict[str, Any]:
        """
        The loss curve of all risks (or those under unit_id) added up as independent, with a lognormal
        and a gamma of the same mean and variance. Correlations and drivers are left out.
        """
        from ..domain import curves
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to add up.")
        engine = self._scoped_engine(risks, unit_id)
        try:
            return curves.sum_curves([analytic._specs(r, residual) for r in engine.values()])
        except analytic.AccuracyError as e:
            raise ValidationError(str(e)) from e

    def approximate_total(self, residual: bool = True, unit_id: Optional[str] = None, compare: bool = True,
                          n_trials: int = 100_000, seed: Optional[int] = 42) -> Dict[str, Any]:
        """
        The total annual loss approximated by a lognormal and a gamma with its exact mean and variance,
        overall and per category, and with compare=True the Monte Carlo figures beside it. Quick, and
        a check of the shape of the tail; not stored as a run.
        """
        from ..domain import approximation
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to add up.")
        engine = self._scoped_engine(risks, unit_id)
        groups: Dict[str, List[str]] = defaultdict(list)
        for r in risks:
            groups[r.category or "(no category)"].append(r.id)
        try:
            result = approximation.approximate(engine, residual, dict(groups))
        except analytic.AccuracyError as e:
            raise ValidationError(f"The approximation needs the mean and variance of every risk: {e}") from e
        result["residual"] = residual
        result["risks"] = {r.id: {"name": r.name, "category": r.category, **result["risks"][r.id]} for r in risks}
        notes = []
        if self.correlation_pairs([r.id for r in risks]):
            notes.append("The correlations between risks are left out of the approximation.")
        if any(float(link.get("sigma") or 0) > 0 for d in engine.values() for link in d.get("drivers") or []):
            notes.append("The drivers' variation from year to year is left out of the approximation.")
        if residual and any(common_failure.links(d, True) for d in engine.values()):
            notes.append("The years when controls fail together are in the mean only, not in the approximation's tail.")
        if compare:
            if not 100 <= n_trials <= 1_000_000:
                raise ValidationError("n_trials must be between 100 and 1,000,000.")
            sim = self.simulate(n_trials, seed, residual, unit_id)
            total = sim.total_losses()
            row = {"mean": float(total.mean()), "std": float(total.std())}
            row.update({f"p{q}": risk_model.sample_percentile(total, q) for q in approximation.PERCENTILES})
            row["tvar99"] = risk_model.loss_statistics(total)["tvar99"]   # exactly the worst 1% of the years
            result["monte_carlo"] = {**row, "n_trials": n_trials, "seed": seed}
        result["notes"] = notes
        return result

    def heatmap(self, residual: bool = True, unit_id: Optional[str] = None, tail_level: Optional[float] = None,
                n_trials: int = 100_000, seed: Optional[int] = 42, tail_engine: str = "auto") -> Dict[str, Any]:
        """
        The quantitative heat map: each risk by expected events a year and loss per event (log
        scales), with lines of equal expected annual loss. With tail_level, also each risk's
        contribution to the total's TVaR at that level (Monte Carlo, see tail_contributions).
        """
        from ..domain import heatmap
        risks = self._scoped_risks(unit_id)
        engine = self._scoped_engine(risks, unit_id) if risks else {}
        tail = None
        if tail_level is not None and engine:
            t = self.tail_contributions(n_trials, seed, residual, unit_id, tail_level, tail_engine)
            tail = {"level": t["level"], "tvar": t["tvar"], "engine": t["engine"], "n_trials": t["n_trials"],
                    "seed": t["seed"], "tail_years": t["tail_years"], "note": t.get("note"),
                    "contributions": {r["id"]: r["contribution"] for r in t["risks"]},
                    "std_errors": {r["id"]: r["std_error"] for r in t["risks"]},
                    "concentration": t.get("concentration")}
        return heatmap.build(engine, residual, tail, {u.id: u.name for u in self.repo.list(BusinessUnit)})

    def simulation_report(self, n_trials: int = 50_000, seed: Optional[int] = 42,
                          residual: bool = True, unit_id: Optional[str] = None,
                          engine: str = "analytic", vary_drivers: bool = False) -> Dict[str, Any]:
        """
        Loss-distribution report for all risks (or those under unit_id).

        engine="analytic": exact distributions via FFT (fast, no sampling noise,
        n_trials/seed are ignored); with vary_drivers, the drivers' variation from year to
        year counts too (see domain/conditional.py). engine="monte_carlo": simulation, needed
        once risks are correlated.
        """
        if engine == "analytic":
            risks = self._scoped_risks(unit_id)
            if not risks:
                raise ValidationError("There are no risks to analyse.")
            units = {u.id: u.to_dict() for u in self._open_units()}

            def calculate_exactly() -> Dict[str, Any]:
                try:
                    out = analytic.analyse(self._scoped_engine(risks, unit_id), units, residual=residual,
                                            appetites=self.appetites_for(unit_id),
                                            correlated=len(self.correlation_pairs([r.id for r in risks])),
                                            objectives=self.objective_specs([r.id for r in risks]),
                                            vary_drivers=vary_drivers,
                                            correlations=self.correlation_pairs([r.id for r in risks])
                                            if vary_drivers else None, copula=self.copula)
                except analytic.AccuracyError:
                    raise
                except ValueError as e:
                    raise ValidationError(f"{e} (try engine='monte_carlo')") from e
                dependent = bool((out.get("drivers") or {}).get("varying")
                                 or (out.get("correlation") or {}).get("applied"))
                block = self.insurance_block(out, unit_id, residual, dependent)
                if block:   # gross, net and premium (services/insurance.py)
                    out["insurance"] = block
                return out
            report = self._remembered("analytic", {"residual": residual, "vary_drivers": vary_drivers}, unit_id,
                                      calculate_exactly)
        elif engine == "monte_carlo":
            def simulated() -> Dict[str, Any]:
                return self.simulate(n_trials, seed, residual, unit_id).report(
                    appetites=self.appetites_for(unit_id), objectives=self.objective_specs())
            report = (simulated() if seed is None else
                      self._remembered("monte_carlo", {"n_trials": n_trials, "seed": seed, "residual": residual},
                                       unit_id, simulated))
            report["engine"] = "monte_carlo"
        else:
            raise ValidationError("engine must be 'analytic' or 'monte_carlo'.")
        report["residual"] = residual
        cs = self._customer_scope(unit_id)
        if cs:
            c = self.get_customer(cs[1])
            scoped = self._scoped_risks(unit_id)
            included = {r["id"] for r in report["risks"]}
            report["scope"] = {"customer_id": c.id, "customer": c.name,
                               "perspective": "customer" if cs[0] == "customer-own" else "ours",
                               "left_out": [r.name for r in scoped if r.id not in included]}
        non_monetary = self.non_monetary_figures(unit_id, residual, report["total"]["mean"])
        if non_monetary:  # a separate figure: the economic one above is unchanged
            report["non_monetary"] = non_monetary
        risks_ = self._scoped_risks(unit_id)
        driven = {link["id"] for links in self._driver_links().values() for link in links}
        if driven and risks_:
            exact = report.get("drivers") or {}   # from the analytic engine with vary_drivers
            report["drivers"] = {"count": len(driven), "variation_applied": engine == "monte_carlo" or bool(exact),
                                 "note": None if engine == "monte_carlo" else exact.get("note") or
                                 "The analytic engine applies the drivers' levels, not their year-to-year variation; "
                                 "use Monte Carlo for that."}
            if exact:
                report["drivers"]["groups"] = exact["groups"]
        return report

    def compare_inherent_residual(self, n_trials: int = 10_000, seed: int = 42,
                                  unit_id: Optional[str] = None, engine: str = "analytic",
                                  vary_drivers: bool = False) -> Dict[str, Any]:
        inherent = self.simulation_report(n_trials, seed, residual=False, unit_id=unit_id, engine=engine,
                                          vary_drivers=vary_drivers)
        residual = self.simulation_report(n_trials, seed, residual=True, unit_id=unit_id, engine=engine,
                                          vary_drivers=vary_drivers)
        return {
            "inherent": inherent,
            "residual": residual,
            "reduction_in_expected_loss": inherent["total"]["mean"] - residual["total"]["mean"],
            "reduction_in_p99": inherent["total"]["p99"] - residual["total"]["p99"],
        }
