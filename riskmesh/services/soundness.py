"""
What a report's tail figures can bear (domain/soundness.py): put beside the report when it is given out, never stored
with it, so a stored run stays what was reported and no figure or fingerprint depends on it.
"""

from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

from ..domain import audit, calibration, soundness
from ..domain.models import AnalysisRun, Incident, Observation, Risk
from .core import ServiceCore

# what was found per estimate: it depends on nothing but the key, so all services of the process share it
_SLIPS: Dict[str, List[str]] = {}


class Soundness(ServiceCore):
    if TYPE_CHECKING:
        from ..domain.dependence import Copula

        @property
        def copula(self) -> Copula: ...
        def _scoped_risks(self, unit_id: Optional[str]) -> List[Risk]: ...
        def _implausible(self, risk: Risk) -> List[str]: ...
        def _driver_links(self, levels: Optional[Dict[str, float]] = None) -> Dict[str, List[Dict[str, Any]]]: ...
        def correlation_pairs(self, risk_ids: Any = None) -> List[Any]: ...
        def scenario_overlap(self) -> Dict[str, Any]: ...

    def report_checks(self, report: Dict[str, Any], unit_id: Optional[str] = None, residual: bool = True,
                      copula: Optional[Dict[str, Any]] = None, current: bool = True) -> Dict[str, Any]:
        """
        `warnings`: too few simulated years, risks that may be one loss, and assumptions that do not fit together, each
        with a kind, a text and the risks it is about. `tail`: per risk whether its tail is fitted to losses, entered, assumed or bounded, and the
        share of the expected loss of each. report: a report of simulation_report, or a comparison before and after
        controls (then the figures after are described). current: False when the data has changed since the report,
        so that only the simulation can be judged.
        """
        compared = isinstance(report.get("residual"), dict)
        main = report["residual"] if compared else report
        after = compared or residual
        warnings = soundness.simulated_years(main)
        if not current:
            return {"warnings": warnings, "tail": None}
        means = {r["id"]: r["mean"] for r in main["risks"]}
        scoped = [r for r in self._scoped_risks(unit_id) if r.id in means]
        most = self._most_in_a_year()
        risks = [{"id": r.id, "name": r.name, "impact": self._loss_in_use(r, after), "fitted": self._tail_fitted(r, after),
                  "frequency": (r.residual_frequency if after else None) or r.frequency,
                  "most_in_a_year": most.get(r.id, 0), "exceedances": self._tail_exceedances(r, after)} for r in scoped]
        varying: Dict[str, Set[str]] = {
            rid: {link["id"] for link in links if link["sigma"] > 0} for rid, links in self._driver_links().items()}
        warnings += soundness.double_counts(risks, means, self._maybe_one_loss(scoped))
        pairs = self.correlation_pairs([r.id for r in scoped])
        joined = main.get("correlation")
        warnings += soundness.contradictions(risks, pairs, varying, copula or self.copula.as_dict(),
                                             bool(joined.get("applied")) if joined else None)
        warnings += soundness.thin_tails(risks, max(self.tail_min_exceedances, calibration.TAIL_ENOUGH))
        warnings += [{"kind": "estimate", "text": text, "risks": [r.name]} for r in scoped for text in self._slips(r)]
        # the customer's own loss is not the risks' loss per event, so there is no tail of theirs to describe
        own = bool(unit_id and unit_id.startswith("customer-own:"))
        return {"warnings": warnings, "tail": None if own else soundness.tails(risks, means)}

    def _maybe_one_loss(self, risks: List[Risk]) -> List[List[str]]:
        """Sets of risks with the same scenario, or with scenarios in one group of the scenario overlap reference data."""
        if sum(bool(r.scenario_ids) for r in risks) < 2:
            return []       # nothing to compare, so the reference data need not be read
        o = self.scenario_overlap()
        return [[r["id"] for r in x["risks"]] for x in [*o["same_scenario"], *o["groups"]]]

    def _run_checks(self, run: AnalysisRun, stale: bool) -> Dict[str, Any]:
        """The checks of a stored run. A closing states its own precision, and keeps the figures it was closed with."""
        if run.engine == "closing":
            return {"warnings": [], "tail": None}
        p = run.params
        return self.report_checks(run.report, p.get("unit_id"), p.get("residual", True), p.get("copula"), not stale)

    def _slips(self, risk: Risk) -> List[str]:
        """_implausible, remembered for as long as the estimate and the scale are the same."""
        key = audit.canonical([risk.name, risk.frequency, risk.impact, risk.residual_frequency, risk.residual_impact,
                               bool(risk.events), max(self.scoring.impact_bands)])
        found = _SLIPS.get(key)
        if found is None:
            if len(_SLIPS) >= 10_000:
                _SLIPS.clear()
            found = _SLIPS[key] = self._implausible(risk)
        return found

    @staticmethod
    def _loss_in_use(risk: Risk, after: bool) -> Dict[str, Any]:
        """The loss of one event; with how long it takes services down as a part, since that costs too."""
        loss = (risk.residual_impact if after else None) or risk.impact
        hours = (risk.residual_outage_hours if after else None) or risk.outage_hours
        return {"dist": "sum", "parts": [{"impact": loss}, {"impact": hours}]} if hours else loss

    def _tail_fitted(self, risk: Risk, after: bool) -> bool:
        """Whether the loss is as a calibration applied it: a later edit, or a control built in, changes the tail."""
        field = "residual_impact" if after and risk.residual_impact else "impact"
        kept = ((risk.calibration_review or {}).get("priors") or {}).get(field) or {}
        return bool(kept) and calibration.same_spec(kept.get("applied"), getattr(risk, field))

    def _tail_exceedances(self, risk: Risk, after: bool) -> Optional[int]:
        """
        How many losses above the threshold a fitted tail in use rests on; None without one. One applied before this was
        kept: at most its share of the events counted then.
        """
        field = "residual_impact" if after and risk.residual_impact else "impact"
        loss = getattr(risk, field)
        if not self._tail_fitted(risk, after) or loss.get("dist") != "spliced":
            return None
        review = risk.calibration_review or {}
        kept = review["priors"][field].get("tail")
        return int(kept["n_exceedances"]) if kept else round(loss["tail_share"] * int(review.get("events") or 0))

    def _most_in_a_year(self) -> Dict[str, int]:
        """
        Per risk the most events recorded for it within 365 days. The register of incidents and the observations can
        hold the same events, so they are counted apart. An observation of several events counts as one: they may be
        from a longer period that ended on its date.
        """
        found: Dict[Any, List[Any]] = {}
        for o in self.repo.list(Observation):
            if o.risk_id and o.count > 0:
                found.setdefault((o.risk_id, "observation"), []).append(date.fromisoformat(o.date[:10]))
        for i in self.repo.list(Incident):
            if i.risk_id:
                found.setdefault((i.risk_id, "incident"), []).append(date.fromisoformat(i.detected_at[:10]))
        out: Dict[str, int] = {}
        for (risk_id, _), days in found.items():
            days.sort()
            first = 0
            for i, day in enumerate(days):
                while days[first] <= day - timedelta(days=365):
                    first += 1
                out[risk_id] = max(out.get(risk_id, 0), i - first + 1)
        return out
