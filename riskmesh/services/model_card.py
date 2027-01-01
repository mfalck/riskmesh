"""
The model card: what a set of figures rests on and how far it is checked. The facts are gathered here;
domain/modelcard.py turns them into conditions and a page. Only reads.
"""

from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from ..domain import analytic, risk_model
from ..domain import dependence as copulas
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import AnalysisRun, AuditEntry, BusinessUnit, ReportingPeriod, Risk
from .core import ServiceCore, _package_version
from .integration import last_syncs

# what an estimate is made of: a change of anything else does not make it newer (the model card's "old" estimates)
ESTIMATE_FIELDS = frozenset(("frequency", "impact", "residual_frequency", "residual_impact", "events", "method",
                             "method_inputs"))
MANY_A_YEAR = 1_000        # more events a year than this looks like a wrong unit
LARGE_LOSS_BANDS = 1_000   # so does an average loss this many times the highest band of the scale


class ModelCard(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _copula_reach(self, risks: List[Risk], means: Optional[Dict[str, float]] = None) -> Dict[str, Any]: ...
        @staticmethod
        def _run_params(mode: str, engine: str, n_trials: int, seed: Optional[int], residual: bool,
                        unit_id: Optional[str], vary_drivers: bool = False,
                        copula: Optional[copulas.Copula] = None) -> Dict[str, Any]: ...
        def _scoped_engine(self, risks: List[Risk], scope: Optional[str]) -> Dict[str, Dict[str, Any]]: ...
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def _failure_links(self, leave_out: FrozenSet[str] = frozenset()) -> Dict[str, Dict[str, Any]]: ...
        def _shared_counted(self, risks: Sequence[Risk]) -> int: ...
        def analysis_fingerprint(self, params: Dict[str, Any]) -> str: ...
        def backtest(self, key: str, today: Optional[date] = None) -> Dict[str, Any]: ...
        def calibrate_risk(self, risk_id: str, expert_years: float = 2.0, expert_events: float = 5.0,
                           since: Optional[str] = None, today: Optional[date] = None) -> Dict[str, Any]: ...
        @property
        def copula(self) -> copulas.Copula: ...
        def correlation_pairs(self, risk_ids=None) -> List[Tuple[str, str, float]]: ...
        @property
        def currency_code(self) -> str: ...
        def dependence(self, unit_id: Optional[str] = None) -> Optional[str]: ...
        def dependence_bounds(self, residual: bool = True, unit_id: Optional[str] = None, n_trials: int = 50000,
                              seeds: Sequence[int] = (1, 2, 3, 4, 5)) -> Dict[str, Any]: ...
        def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                       full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]: ...
        def input_uncertainty(self, draws: int = 100, seed: int = 42, unit_id: Optional[str] = None,
                              stop: Optional[Callable[[], bool]] = None,
                              progress: Optional[Callable[[int, str], None]] = None, common: Optional[float] = None,
                              shared: Optional[float] = None) -> Dict[str, Any]: ...
        def list_periods(self) -> List[ReportingPeriod]: ...
        def run_meta(self, run: AnalysisRun, cached: Optional[bool] = None,
                     fingerprint: Optional[str] = None) -> Dict[str, Any]: ...

    # [model]: who owns the model, who validated its use here, and when; shown on the model card
    model_governance: Dict[str, Any] = {}

    def _estimates_changed(self) -> Dict[str, str]:
        """When each risk's estimates last changed, from the audit log: a new description does not make them newer."""
        out: Dict[str, str] = {}
        for e in self.repo.list(AuditEntry, entity_type=Risk.kind):
            if e.entity_id and (e.action == "CREATE" or ESTIMATE_FIELDS & set(e.changes or {})):
                out[e.entity_id] = max(out.get(e.entity_id, ""), e.timestamp)
        return out

    def _implausible(self, risk: Risk) -> List[str]:
        """Estimates that are allowed but look like a slip: a wrong unit, or before and after swapped."""
        found: List[str] = []
        try:
            before, after = self._own_events_and_loss(risk, ""), self._own_events_and_loss(risk, "residual_")
        except (ValueError, TypeError, KeyError, ArithmeticError):
            return found
        if before[0] > MANY_A_YEAR:
            found.append(f"'{risk.name}': {before[0]:,.0f} events a year.")
        if before[1] > LARGE_LOSS_BANDS * max(self.scoring.impact_bands):
            found.append(f"'{risk.name}': an average loss of {before[1]:,.0f} per event, more than {LARGE_LOSS_BANDS} "
                         "times the highest band of the scale.")
        for prefix, when in (("", "before"), ("residual_", "after")):
            spec = getattr(risk, prefix + "impact")
            if not spec or risk.events:
                continue
            try:
                dist = risk_model.build_impact_distribution(spec)
                low, p95, mean = (float(dist.ppf(0.001)), float(dist.ppf(0.95)), float(dist.mean())) if dist \
                    else (float(spec["value"]),) * 3
            except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
                continue
            if low < 0:
                found.append(f"'{risk.name}': the loss per event {when} controls can be negative, a gain that is set "
                             "off against other risks.")
            if mean > p95 > 0:
                found.append(f"'{risk.name}': the average loss per event {when} controls ({mean:,.0f}) is above what 95 of "
                             f"100 events cost ({p95:,.0f}): a few extreme losses decide it. Narrow the range or cap it.")
        for i, what in enumerate(("events a year", "average loss per event")):
            if after[i] > before[i] * 1.001:
                found.append(f"'{risk.name}': the {what} is higher after controls ({after[i]:,.2f}) than before "
                             f"({before[i]:,.2f}).")
        return found

    @staticmethod
    def _own_events_and_loss(risk: Risk, prefix: str) -> Tuple[float, float]:
        frequency = getattr(risk, prefix + "frequency") or risk.frequency
        impact = getattr(risk, prefix + "impact") or risk.impact
        events = risk_model.expected_annual_loss(frequency, {"dist": "fixed", "value": 1.0})
        loss = risk_model.build_impact_distribution(impact)
        return events, float(loss.mean()) if loss is not None else float(impact["value"])

    def model_card(self, unit_id: Optional[str] = None, run_id: Optional[str] = None, checks: bool = False,
                   stop: Optional[Callable[[], bool]] = None,
                   progress: Optional[Callable[[int, str], None]] = None) -> Dict[str, Any]:
        """
        What a set of figures is, what it rests on, how far it is checked, and the conditions for using
        it (domain/modelcard.py). For an analysis run (run_id) its unit and engine; otherwise the
        figures as the reports calculate them. checks: also the dependence bounds and the ranges from the
        uncertainty of the estimates (slow; both remembered while the data is unchanged). Only reads.
        """
        from ..domain import modelcard, uncertainty
        run_info = None
        if run_id:
            run = self._require(AnalysisRun, run_id, "Analysis run")
            meta = self.run_meta(run)
            unit_id = run.params.get("unit_id")
            run_info = {k: meta.get(k) for k in ("id", "number", "label", "created_at", "stale", "engine")}
        risks = self._scoped_risks(unit_id)
        if not risks:
            raise ValidationError("There are no risks to describe.")
        why = self.dependence(unit_id)
        # the copula the figures were made with: a run's own (its settings), otherwise the one in use
        copula = copulas.Copula.from_dict(run.params.get("copula")) if run_info is not None else self.copula
        if run_info is not None and run_info["engine"] != "closing":
            p = run.params
            engine, vary = p["engine"], bool(p.get("vary_drivers"))
            included = bool(why) and (engine == "monte_carlo" or vary)
        elif run_info is not None:
            engine, included = "closing", bool(why)
        else:
            engine, _, vary = self.engine_for("reports", unit_id)
            included = bool(why) and (engine == "monte_carlo" or vary)
        engine_name = {"analytic": "analytic", "monte_carlo": "Monte Carlo", "closing": "closing"}[engine]
        description = {"analytic": "Exact: the distributions are added up numerically, without simulation.",
                       "monte_carlo": "Simulated years; the tail figures have a sampling error.",
                       "closing": "A closing: the analytic engine, checked against a separate simulation."}[engine]

        engine_risks = self._scoped_engine(risks, unit_id)
        risks = [r for r in risks if r.id in engine_risks]  # a customer's own loss leaves some out
        means = {}
        for r in risks:
            try:
                means[r.id] = analytic.annual_loss(analytic._specs(engine_risks[r.id], True)).mean
            except (analytic.AccuracyError, ValueError):
                means[r.id] = 0.0
        total_mean = sum(means.values()) or 1.0
        by_source: Dict[str, int] = {}
        share: Dict[str, float] = {}
        calibrated = with_evidence = 0
        for r in risks:
            source = r.estimate_source or "none"
            by_source[source] = by_source.get(source, 0) + 1
            interval = None
            try:
                c = self.calibrate_risk(r.id)
                with_evidence += bool(c.get("has_evidence"))
                if c.get("has_evidence") and (c.get("frequency") or {}).get("interval"):
                    interval = tuple(c["frequency"]["interval"])
            except (ValidationError, ValueError):
                pass
            f = uncertainty.factors(engine_risks[r.id], interval)
            calibrated += f["frequency_from"] == "calibration with incidents"
            share[source] = share.get(source, 0.0) + means[r.id] / total_mean
        share["judgement"] = share.get("judgement", 0.0) + share.get("none", 0.0)
        methods: Dict[str, int] = {}
        for r in risks:
            label = r.method or "quantitative"
            if r.method and (r.method_inputs or {}).get("method_version"):
                label += f" v{r.method_inputs['method_version']}"
            methods[label] = methods.get(label, 0) + 1
        cutoff = (datetime.now(timezone.utc) - timedelta(days=modelcard.OLD_ESTIMATE_DAYS)).isoformat()
        estimated = self._estimates_changed()
        old = sum(1 for r in risks if max(estimated.get(r.id) or r.created_at or r.updated_at or cutoff,
                                          r.last_reviewed or "") < cutoff)
        implausible = [line for r in risks for line in self._implausible(r)]

        closed = [p for p in self.list_periods() if p.status == "closed" and p.run_id]
        last_check = None
        for period in closed:  # newest first
            try:
                b = self.backtest(period.key)
            except (ConflictError, ValidationError):
                continue
            if not b["complete"]:
                continue
            freq = b.get("frequency") or {}
            exc = b.get("exceedance") or {}
            summary = (f"{freq.get('observed', 0)} risks had incidents against {freq.get('expected', 0):.1f} "
                       "expected" if freq else "no risks to test")
            last_check = {"period": b["period"], "summary": summary, "frequency": freq.get("verdict"),
                          "p90": (exc.get("p90") or {}).get("verdict"), "p99": (exc.get("p99") or {}).get("verdict"),
                          "weak": bool(freq.get("power_note"))}
            break

        found: Dict[str, Any] = {}
        lines: List[str] = []
        if checks:
            if progress:
                progress(5, "the dependence bounds")
            if stop and stop():
                from .closing import PreparationStopped
                raise PreparationStopped("The calculation was stopped.")
            b = self.dependence_bounds(unit_id=unit_id)
            found["bounds"] = {"position": b.get("position"), "steady": (b.get("stability") or {}).get("steady")}
            rows = b["rows"]
            lines.append(f"Dependence bounds: P99 independent {rows['independent']['var']:,.0f}, modelled "
                         f"{rows['modelled']['var']:,.0f}, all bad together {rows['full_correlation']['var']:,.0f}.")
            if progress:
                progress(50, "the ranges from the estimates")
            u = self.input_uncertainty(unit_id=unit_id, stop=stop, progress=None)
            found["uncertainty"] = {"figures": u["figures"], "appetite": u["appetite"]}
            p99 = u["figures"]["p99"]
            lines.append(f"Ranges from the estimates ({u['draws']} draws): P99 {p99['p5']:,.0f} to "
                         f"{p99['p95']:,.0f}, today {p99['today']:,.0f}.")

        units = {r.business_unit_id for r in risks}
        unit_name = "the whole organisation"
        if unit_id:
            unit = self.repo.get(BusinessUnit, unit_id)
            unit_name = unit.name if unit else unit_id
        seq, head = self._chain_head()
        facts: Dict[str, Any] = {
            "scope": {"unit": unit_name, "unit_id": unit_id, "risks": len(risks), "units": len(units),
                      "currency": self.currency_code, "version": _package_version(),
                      "made": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                      "fingerprint": self.analysis_fingerprint(self._run_params("single", "analytic", 10_000, 42,
                                                                                True, unit_id)),
                      "audit_seq": seq, "audit_hash": head},
            "run": run_info,
            "method": {"engine": engine, "engine_name": engine_name, "description": description, "dependence": why,
                       "dependence_included": included,
                       "copula": {**copula.as_dict(), "name": copula.name(),
                                  "reach": self._copula_reach(risks, means),
                                  "applies": bool(self.correlation_pairs([r.id for r in risks]))}},
            "inputs": {"risks": len(risks), "by_source": by_source,
                       "share_of_expected_loss": share,
                       "share_by_source": dict(share),
                       "with_evidence": with_evidence, "calibrated": calibrated, "methods": methods, "old": old,
                       "without_owner": sum(1 for r in risks if not r.owner_id),
                       "implausible": implausible[:20]},
            "governance": {k: self.model_governance.get(k) or None for k in ("owner", "validator", "validated_on")},
            "sources": last_syncs(self),
            "outcomes": {"closed_periods": len(closed), "last_check": last_check},
            "checks": found, "check_lines": lines,
            "non_monetary": sum(1 for r in risks if r.non_monetary),
            "shared_weaknesses": self._shared_counted(risks),
            "common_failures": len({g["id"] for rid, x in self._failure_links().items() if rid in {r.id for r in risks}
                                    for g in x["groups"] if g["present"]}),
        }
        # the table shows "none" on its own row; its share is in judgement for the conditions only
        facts["inputs"]["share_by_source"]["judgement"] = share["judgement"] - share.get("none", 0.0)
        facts["conditions"] = modelcard.conditions(facts)
        facts["markdown"] = modelcard.markdown(facts)
        return facts
