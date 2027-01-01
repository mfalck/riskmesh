"""
The run register: an analysis is stored with its settings, a fingerprint of the data it used and its place in the audit
trail, reused while the data is unchanged, and can be calculated again to show that it gives the same figures.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Optional, Tuple

from ..domain import analytic, audit, risk_model
from ..domain import dependence as copulas
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import AnalysisRun, BusinessUnit, Risk
from .core import ServiceCore, _now, _package_version, build_hash

RUN_WRITE_METHODS = ("label_run", "_store_run", "record_analysis_request")


class AnalysisRuns(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _insurance_inputs(self, risk_ids: List[str]) -> Optional[Dict[str, Any]]: ...
        def _non_monetary_inputs(self, risks: List[Risk]) -> Optional[Dict[str, Any]]: ...
        def _open_units(self) -> List[BusinessUnit]: ...
        def _run_checks(self, run: AnalysisRun, stale: bool) -> Dict[str, Any]: ...
        def _scoped_engine(self, risks: List[Risk], scope: Optional[str]) -> Dict[str, Dict[str, Any]]: ...
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        @contextmanager
        def _with_copula(self, copula: copulas.Copula) -> Iterator[None]: ...
        def appetites_for(self, unit_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
        def compare_inherent_residual(self, n_trials: int = 10000, seed: int = 42, unit_id: Optional[str] = None,
                                      engine: str = "analytic", vary_drivers: bool = False) -> Dict[str, Any]: ...
        @property
        def copula(self) -> copulas.Copula: ...
        def correlation_pairs(self, risk_ids=None) -> List[Tuple[str, str, float]]: ...
        @property
        def currency_code(self) -> str: ...
        def objective_specs(self, risk_ids=None) -> List[Dict[str, Any]]: ...
        def reproduce_closing_run(self, run_id: str, stop: Optional[Callable[[], bool]] = None,
                                  report_progress: Optional[Callable[[int, str], None]] = None) -> Dict[str, Any]: ...
        def simulation_report(self, n_trials: int = 50000, seed: Optional[int] = 42, residual: bool = True,
                              unit_id: Optional[str] = None, engine: str = "analytic",
                              vary_drivers: bool = False) -> Dict[str, Any]: ...

    def _analysis_inputs(self, unit_id: Optional[str]) -> Dict[str, Any]:
        """Exactly the data a report depends on (and nothing else)."""
        risks = self._scoped_risks(unit_id)
        fields = ("id", "name", "business_unit_id", "frequency", "impact", "residual_frequency", "residual_impact")
        shock = ("outage_hours", "residual_outage_hours", "consequences", "drivers", "shared", "failures")
        engine = self._scoped_engine(risks, unit_id)
        risks = [r for r in risks if r.id in engine]
        # outage fields only when used, so the fingerprints of runs made before they existed stay valid
        rows = [{**{f: getattr(r, f) for f in fields}, **{f: engine[r.id][f] for f in shock if engine[r.id].get(f)}}
                for r in risks]
        out: Dict[str, Any] = {
            "risks": sorted(rows, key=lambda r: r["id"]),
            "units": sorted(({"id": u.id, "name": u.name, "parent_id": u.parent_id}
                             for u in self._open_units()), key=lambda u: str(u["id"])),
        }
        # only when used, so the fingerprints of runs made before they existed stay valid
        pairs = self.correlation_pairs([r.id for r in risks])
        if pairs:
            out["correlations"] = [list(p) for p in pairs]
        appetites = self.appetites_for(unit_id)
        if appetites:
            out["appetites"] = appetites
        objectives = self.objective_specs([r.id for r in risks])
        if objectives:
            out["objectives"] = objectives
        non_monetary = self._non_monetary_inputs(risks)
        if non_monetary:
            out["non_monetary"] = non_monetary
        cover = None if (unit_id or "").startswith("customer-own:") else self._insurance_inputs([r.id for r in risks])
        if cover:
            out["insurance"] = cover
        return out

    @staticmethod
    def _run_params(mode: str, engine: str, n_trials: int, seed: Optional[int], residual: bool,
                    unit_id: Optional[str], vary_drivers: bool = False,
                    copula: Optional[copulas.Copula] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"mode": mode, "engine": engine, "unit_id": unit_id}
        if vary_drivers and engine == "analytic":   # only then, so earlier runs keep their fingerprints
            from ..domain import conditional
            params.update(vary_drivers=True, conditional_version=conditional.VERSION)
        if copula is not None and not copula.is_default and (engine == "monte_carlo" or vary_drivers):
            params["copula"] = copula.as_dict()   # only then, so earlier runs keep their fingerprints
        if mode == "single":
            params["residual"] = residual
        if engine == "monte_carlo":
            params.update(n_trials=n_trials, seed=seed, engine_version=risk_model.ENGINE_VERSION,
                          sampling=risk_model.SAMPLING, statistics=risk_model.STATISTICS)
        else:
            params.update(grid_points=analytic.DEFAULT_POINTS, engine_version=analytic.ENGINE_VERSION)
        return params

    def analysis_fingerprint(self, params: Dict[str, Any]) -> str:
        return audit.sha256({"params": params, "inputs": self._analysis_inputs(params.get("unit_id"))})

    def run_analysis(self, mode: str = "compare", engine: str = "analytic", n_trials: int = 10_000,
                     seed: Optional[int] = 42, residual: bool = True, unit_id: Optional[str] = None,
                     use_cache: bool = True, label: Optional[str] = None,
                     vary_drivers: bool = False) -> Dict[str, Any]:
        """
        Returns the report for these settings. If an earlier run has the same
        fingerprint (same data, engine and settings) its stored report is
        returned instantly; otherwise it is calculated and stored as a new run.
        The report carries a "run" block saying which run it is and whether it
        was cached. Monte Carlo without a seed is never reused (not repeatable).
        "checks" (report_checks) says what the tail figures can bear; it is made each time, not stored.
        """
        if mode not in ("single", "compare"):
            raise ValidationError("mode must be 'single' or 'compare'.")
        if engine not in ("analytic", "monte_carlo"):
            raise ValidationError("engine must be 'analytic' or 'monte_carlo'.")
        vary_drivers = vary_drivers and engine == "analytic"
        copula = self.copula
        params = self._run_params(mode, engine, n_trials, seed, residual, unit_id, vary_drivers, copula)
        fingerprint = self.analysis_fingerprint(params)
        repeatable = not (engine == "monte_carlo" and seed is None)

        if use_cache and repeatable:
            previous = sorted(self.repo.list(AnalysisRun, fingerprint=fingerprint), key=lambda r: r.number)
            if previous:
                run = previous[-1]
                if label and run.label != label:
                    run = self.label_run(run.id, label)
                return {**run.report, "checks": self._run_checks(run, stale=False),
                        "run": self.run_meta(run, cached=True, fingerprint=fingerprint)}

        for _ in range(3):
            started = datetime.now(timezone.utc)
            with self._with_copula(copula):   # the one in the run's settings
                if mode == "compare":
                    report = self.compare_inherent_residual(n_trials, seed if seed is not None else 42, unit_id, engine,
                                                            vary_drivers)
                else:
                    report = self.simulation_report(n_trials, seed, residual, unit_id, engine, vary_drivers)
            duration = (datetime.now(timezone.utc) - started).total_seconds() * 1000
            new = self._store_run(fingerprint, mode, engine, params, report, round(duration, 1), label)
            if new is not None:
                return {**report, "checks": self._run_checks(new, stale=False),
                        "run": self.run_meta(new, cached=False, fingerprint=fingerprint)}
            fingerprint = self.analysis_fingerprint(params)
        raise ConflictError("The data was changed while the analysis was running. Run it again.")

    def _store_run(self, fingerprint: str, mode: str, engine: str, params: Dict[str, Any],
                   report: Dict[str, Any], duration_ms: float, label: Optional[str],
                   inputs: Optional[Dict[str, Any]] = None) -> Optional[AnalysisRun]:
        """
        Writes the run (under the write lock; the calculation itself ran outside it). Returns None if
        the data has changed since: the report would be stored, and reused, for data it does not fit.
        """
        if self.analysis_fingerprint(params) != fingerprint:
            return None
        head_seq, head_hash = self._chain_head()
        last = self.repo.latest(AnalysisRun, "number")
        run = AnalysisRun(number=(last.number if last else 0) + 1, fingerprint=fingerprint,
                          mode=mode, engine=engine, params=params, report=report, created_by=self.actor,
                          package_version=_package_version(), audit_seq=head_seq, audit_hash=head_hash,
                          duration_ms=duration_ms, label=label or None, currency=self.currency_code,
                          inputs=inputs, build=build_hash())
        run.created_at = run.updated_at = _now()
        self.repo.save(run)
        self._audit("RUN", run.kind, run.id,
                    f"run #{run.number}: {mode} {engine}" + (f" '{label}'" if label else ""),
                    changes={"fingerprint": [None, fingerprint]}, state=audit.state_hash(run))
        return run

    def run_meta(self, run: AnalysisRun, cached: Optional[bool] = None,
                  fingerprint: Optional[str] = None) -> Dict[str, Any]:
        """Run information without the (large) report."""
        current = fingerprint or self.analysis_fingerprint(run.params)
        meta = {k: v for k, v in run.to_dict().items() if k not in ("report", "inputs")}
        meta["inputs_kept"] = run.inputs is not None
        meta["stale"] = current != run.fingerprint  # the data changed since this run
        if cached is not None:
            meta["cached"] = cached
        return meta

    def list_runs(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Newest first, without reports, each marked stale if the data has changed since."""
        runs = sorted(self.repo.list(AnalysisRun), key=lambda r: r.number, reverse=True)[:max(1, limit)]
        fingerprints: Dict[str, str] = {}
        out = []
        for run in runs:
            key = audit.canonical(run.params)
            if key not in fingerprints:
                fingerprints[key] = self.analysis_fingerprint(run.params)
            out.append(self.run_meta(run, fingerprint=fingerprints[key]))
        return out

    def get_run(self, run_id: str) -> Dict[str, Any]:
        run = self._require(AnalysisRun, run_id, "Analysis run")
        meta = self.run_meta(run)
        return {**run.report, "checks": self._run_checks(run, meta["stale"]), "run": meta}

    def record_analysis_request(self, run_id: str, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Records that a run answers a request in another application, with the control status that request was
        based on: in the audit log, as that application's statement. The run itself is not changed (a stored run
        can answer several requests), and the status is never used in the calculation: RiskMesh reads controls
        from AssuranceMesh itself.
        """
        run = self._require(AnalysisRun, run_id, "Analysis run")
        said = {"app": str(request["app"]), "id": str(request["id"]), "question": request.get("question"),
                "control_status": list(request.get("control_status") or [])}
        self._audit("ANSWER", run.kind, run.id, f"run #{run.number} answers {said['app']} request {said['id']}",
                    changes={"request": [None, said]}, state=audit.state_hash(run))   # the run as it still is
        return {**said, "recorded": True}

    def label_run(self, run_id: str, label: Optional[str]) -> AnalysisRun:
        """Names a run, e.g. the figures presented at a board meeting."""
        run = self._require(AnalysisRun, run_id, "Analysis run")
        old, run.label = run.label, (label or "").strip()[:200] or None
        run.updated_at = _now()
        self.repo.save(run)
        self._audit("LABEL", run.kind, run.id, f"run #{run.number}", changes={"label": [old, run.label]},
                    state=audit.state_hash(run))
        return run

    def reproduce_run(self, run_id: str) -> Dict[str, Any]:
        """
        Recalculates a run from the current data and compares it with the
        stored report. Only meaningful while the run is not stale.
        """
        run = self._require(AnalysisRun, run_id, "Analysis run")
        if run.engine == "closing":  # a heavy calculation, see services/closing.py
            result = self.reproduce_closing_run(run_id)
            return {"run": self.run_meta(run), **result}
        meta = self.run_meta(run)
        if meta["stale"]:
            return {"run": meta, "reproducible": None,
                    "message": "The data has changed since this run, so it cannot be recalculated from the "
                               "current data. The stored report is still what was reported at the time."}
        p = run.params
        with self._with_copula(copulas.Copula.from_dict(p.get("copula"))):   # the run's own
            if p["mode"] == "compare":
                fresh = self.compare_inherent_residual(p.get("n_trials", 10_000), p.get("seed") or 42,
                                                       p.get("unit_id"), p["engine"], bool(p.get("vary_drivers")))
            else:
                fresh = self.simulation_report(p.get("n_trials", 10_000), p.get("seed"), p.get("residual", True),
                                               p.get("unit_id"), p["engine"], bool(p.get("vary_drivers")))
        same = audit.sha256(fresh) == audit.sha256(run.report)
        return {"run": meta, "reproducible": same,
                "message": "Recalculation gives exactly the stored result." if same else
                           "Recalculation differs from the stored result (e.g. a different package version)."}
