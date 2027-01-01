"""
Period close and reporting (mixed into RiskService).

Closing a period freezes its figures. They come from a run that was prepared
with the fixed method (see services/closing.py). A flat fact table is written
for the total, every business unit (including sub-units), every category and
every risk, the facts' SHA-256 is recorded in the audit trail, and - if
configured - the audit chain is anchored. Reports (trend, comparison) only read these frozen facts, so they
always show what was reported, however the data changes afterwards.

The bridge explains the change in expected annual loss (after controls)
between two periods:
    total(B) - total(A) = new risks - removed risks + changed estimates - change in control effect
where "changed estimates" is the change in the inherent loss of risks present
in both periods and "control effect" is inherent minus residual loss.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence

from ..domain import analytic, audit, backtest, closing, transitions
from ..domain.errors import ConflictError, DomainError, NotFoundError, ValidationError
from ..domain.models import (
    AnalysisRun,
    AuditEntry,
    BusinessUnit,
    Control,
    Driver,
    DriverEffect,
    Incident,
    PeriodFact,
    ReportingPeriod,
    Risk,
    RiskEvent,
)
from ..domain.periods import parse_period
from .core import ServiceCore

if TYPE_CHECKING:  # the assembled service: the areas this module calls
    from ..domain.models import AuditAnchor


FACT_METRICS = ("risk_count", "high_risk_count", "eal_inherent", "eal_residual", "p50", "p90", "p99", "tvar99",
                "p99_inherent", "score_inherent", "score_residual", "controls", "control_effectiveness",
                "events", "actual_loss", "eal_net", "p99_net",
                "tvar99_net", "premium")


# figures that are simulated by the closing methods; a change of method changes them
SIMULATED_METRICS = ("p50", "p90", "p99", "tvar99", "p99_inherent", "p99_net", "tvar99_net")

# figures that can be added up, so closed periods can be shown on today's organisation
ADDITIVE_METRICS = ("risk_count", "high_risk_count", "eal_inherent", "eal_residual", "events", "actual_loss")


NET_FIELDS = ("eal_net", "p99_net", "tvar99_net", "premium")


def _facts_hash(facts: List[PeriodFact]) -> str:
    rows = sorted((f.to_dict() for f in facts), key=lambda d: (d["level"], d["entity_id"] or ""))
    for r in rows:  # ids and timestamps are storage details, not figures; nor is a later reopening
        for k in ("id", "created_at", "updated_at", "superseded"):
            r.pop(k, None)
        for k in NET_FIELDS:  # periods closed before these existed keep the hash they were given
            if r.get(k) is None:
                r.pop(k, None)
    return audit.sha256(rows)


def _ids(accepted: List[Dict[str, Any]]) -> List[str]:
    return [f["id"] for a in accepted for f in a["figures"]]


def _fact(fact: Optional[PeriodFact]) -> PeriodFact:
    """A fact known to exist in at least one of the two periods compared."""
    assert fact is not None
    return fact


def _run_figures(report: Dict[str, Any], fact: PeriodFact) -> Optional[Dict[str, Any]]:
    """The figures in a run's report that a fact was made from (categories have none)."""
    if fact.level == "total":
        return report.get("total")
    if fact.level == "unit":
        return next((u["rolled_up"] for u in report.get("business_units", []) if u["id"] == fact.entity_id), None)
    if fact.level == "risk":
        return next((r for r in report.get("risks", []) if r["id"] == fact.entity_id), None)
    return None


# the figure of a run behind each simulated field of a fact: (basis, figure)
CERTAINTY = {"p50": ("residual", "p50"), "p90": ("residual", "p90"), "p99": ("residual", "p99"),
             "tvar99": ("residual", "tvar99"), "p99_inherent": ("inherent", "p99"),
             "p99_net": ("net", "p99"), "tvar99_net": ("net", "tvar99")}
SAME_GROSS = ("closing-3", "closing-4")  # closing-4 added the figures net of insurance; the others are the same


def _basis_figures(run: AnalysisRun, basis: str, fact: PeriodFact) -> Optional[Dict[str, Any]]:
    """The figures of a closing's run behind a fact; "net": after insurance (None where there are none)."""
    if basis != "net":
        return _run_figures(run.report[basis], fact)
    if fact.eal_net is None or fact.level not in ("total", "unit"):
        return None
    net = run.report["residual"].get("net_of_insurance") or {}
    if fact.level == "total":
        found = net.get("total")
    else:
        found = next((u["figures"] for u in net.get("business_units", []) if u["id"] == fact.entity_id), None)
    return found or _run_figures(run.report["residual"], fact)  # nothing of it is insured: net is gross


def _certainty(run: Optional[AnalysisRun], accepted: List[Dict[str, Any]], fact: PeriodFact,
               field: str) -> Optional[bool]:
    """
    Whether a simulated figure in a closed period is uncertain. None: not known. closing-1 checked
    only some P99 figures, and in a way that could miss a jump, so only what was accepted as
    uncertain is known there. The analytic engine (earlier) has no such check.
    """
    if run is None or run.engine != "closing" or fact.level == "category":
        return None
    basis, figure = CERTAINTY[field]
    if run.params.get("method") == "closing-1":
        return True if closing.figure_id(basis, fact.level, fact.entity_id, figure) in _ids(accepted) else None
    figures = _basis_figures(run, basis, fact)
    return None if figures is None else figure in figures["uncertain"]


def _analytic_p99(run: Optional[AnalysisRun], fact: PeriodFact) -> Optional[float]:
    """P99 after controls from the analytic engine: the figure itself before closing-1, later from its control."""
    if run is None:
        return None
    if run.engine == "analytic":
        return fact.p99
    if run.engine != "closing":
        return None
    kept = run.report["closing"]["control"]["analytic"]["residual"]
    figures = (kept["total"] if fact.level == "total" else kept["units"].get(fact.entity_id) if fact.level == "unit"
               else kept["risks"].get(fact.entity_id) if fact.level == "risk" else None)
    return figures["p99"] if figures else None


def _signs_of_error(stats: Dict[str, Any], exact_mean: float, figures: Sequence[str]) -> List[Dict[str, Any]]:
    """How the figures of the old analytic engine show that its grid was too coarse for them."""
    out: List[Dict[str, Any]] = []
    if exact_mean and abs(stats["mean"] / exact_mean - 1) > analytic.TOLERANCE:
        out.append({"sign": "mean", "error": stats["mean"] / exact_mean - 1})
    for name in figures:
        q, value, step = float(name[1:]) / 100, stats.get(name), stats.get("grid_step") or 0.0
        if value is None:
            continue
        if value == 0 and exact_mean and stats.get("prob_any_loss", 0.0) > 1 - q + 1e-9:
            out.append({"sign": "zero", "figure": name, "step": step})
        elif value and step > analytic.TOLERANCE * abs(value):
            out.append({"sign": "step", "figure": name, "error": step / abs(value)})
    return out


def _signs_in_closing_1(run: AnalysisRun, fact: PeriodFact, accepted: List[str]) -> List[Dict[str, Any]]:
    """
    What a closing-1 run shows about figures that are averages of percentiles of blocks.
    * accepted: it was accepted as uncertain, so it is such an average near a jump or a flat part.
    * blocks: the blocks differed by more than 1% of the figure (one standard error).
    * jump_at_zero: the share of years without a loss is within 4 standard errors of the
      percentile, so it is at the jump from 0 to the smallest loss (also if all blocks agreed).
    * analytic: less than half or more than twice the analytic figure. Correlations and
      drivers can also cause this, but not for the percentiles of a single risk without drivers.
    """
    out: List[Dict[str, Any]] = []
    kept = run.report["closing"]["control"]["analytic"]
    for field, (basis, figure) in CERTAINTY.items():
        stats = _run_figures(run.report.get(basis) or {}, fact)
        if stats is None:
            continue
        value, error = stats[figure], (stats.get("standard_error") or {}).get(figure) or 0.0
        found: List[Dict[str, Any]] = []
        if closing.figure_id(basis, fact.level, fact.entity_id, figure) in accepted:
            found.append({"sign": "accepted"})
        if error > closing.TARGET * abs(value) and figure != "tvar99":
            found.append({"sign": "blocks", "error": error / abs(value) if value else None})
        if figure != "tvar99":
            q = int(figure[1:]) / 100
            near = 4 * (q * (1 - q) / run.report[basis]["n_trials"]) ** 0.5
            if abs((1 - stats["prob_any_loss"]) - q) <= near:
                found.append({"sign": "jump_at_zero"})
        level = {"total": "total", "unit": "units", "risk": "risks"}[fact.level]
        other = kept[basis][level] if fact.level == "total" else kept[basis][level].get(fact.entity_id)
        if other and figure in other and figure != "tvar99" and not (
                0.5 * other[figure] <= value <= 2 * other[figure]):
            found.append({"sign": "analytic", "analytic": other[figure]})
        out += [{"basis": basis, "figure": field, "value": value, **f} for f in found]
    return out


CLOSING_1_UNDECIDED = (
    "Not stored, so it cannot be decided: what the percentiles of all the years together would have been, jumps "
    "other than the one at 0 where all blocks happened to agree, and whether TVaR counted too much of a "
    "loss that occurs often. No signs is therefore not a guarantee. The frozen figures are kept as they are: "
    "reopening the period would delete them, and closing again uses today's data.")


DRIVER_METHODS = ("closing-1", "closing-2")  # closing methods that reordered all the years together

DRIVER_UNDECIDED = (
    "Before closing-3, correlating a risk reordered its years across all the years, which removed the "
    "dependence its varying drivers gave with the other risks of the same drivers. So P50-P99 and TVaR of "
    "sums that contain such a risk together with other risks of the same driver - the total, and units "
    "with both - may be too low; by how much cannot be decided from what was stored. Each risk's own "
    "figures and all expected losses are not affected. The frozen figures are kept as they are: reopening "
    "the period would delete them, and closing again uses today's data.")


def _avg(values: List[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


class Reporting(ServiceCore):

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _descendant_ids(self, unit_id: str, units: Optional[List[BusinessUnit]] = None) -> List[str]: ...
        def current_unit_id(self, unit_id: Optional[str]) -> Optional[str]: ...
        def contradicted_residuals(self) -> Dict[str, Dict[str, Any]]: ...
        def uncounted_controls(self) -> List[Dict[str, Any]]: ...
        anchor_on_period_close: bool
        @property
        def currency_code(self) -> str: ...
        def anchoring_enabled(self) -> bool: ...
        require_anchor: bool
        def _check_closing_time(self, key: str, start: date, end: date, note: Optional[str]) -> List[str]: ...
        def _check_closer(self, run: AnalysisRun) -> List[str]: ...
        def _check_sources(self, key: str, note: Optional[str]) -> List[str]: ...
        def control_effectiveness(self) -> Optional[float]: ...
        def create_anchor(self, reason: Optional[str] = None) -> AuditAnchor: ...
        def list_risk_views(self, **filters: Any) -> List[Dict[str, Any]]: ...
        def label_run(self, run_id: str, label: Optional[str]) -> AnalysisRun: ...
        def closing_run(self) -> Optional[AnalysisRun]: ...
        def model_card(self, unit_id: Optional[str] = None, run_id: Optional[str] = None,
                       checks: bool = False) -> Dict[str, Any]: ...
        def prepare_closing(self, stop: Any = None, report_progress: Any = None) -> AnalysisRun: ...
        def _check_accepted(self, run: AnalysisRun, accept: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]: ...
        def _record_accepted(self, run: AnalysisRun, period: ReportingPeriod, accepted: Dict[str, Any]) -> None: ...
        @staticmethod
        def _parse_open_period(key: str, existing: List[ReportingPeriod]) -> Any: ...


    # -- periods -------------------------------------------------------------------

    def list_periods(self) -> List[ReportingPeriod]:
        return sorted(self.repo.list(ReportingPeriod), key=lambda p: (p.end, p.period_type), reverse=True)

    def get_period(self, key: str) -> ReportingPeriod:
        normalised = parse_period(key)[0]
        found = self.repo.list(ReportingPeriod, key=normalised)
        if not found:
            raise NotFoundError(f"Period {normalised} has not been closed.")
        return found[0]

    def close_period(self, key: str, note: Optional[str] = None, accept: Optional[Dict[str, Any]] = None,
                     prepare: bool = True) -> ReportingPeriod:
        """
        Freezes the figures of a period. Closing again needs reopen_period() first.

        With prepare=True the figures are calculated first if that has not been done (it can take
        minutes). With prepare=False they must have been: see prepare_closing() and closing_status().
        `accept` is {"run_id", "figures", "reason"}: exactly the uncertain figures of that run.
        """
        self.check_period_can_close(key)  # before a long calculation
        existing = self._periods_like(key)
        if existing and existing[0].versions:
            self._check_duties(f"closing period {existing[0].key} again after it was reopened",
                               existing[0].versions[-1].get("reopened_by"))
        if prepare:
            self.prepare_closing()
        period = self._close_prepared(key, note, accept)
        if self.anchoring_enabled() and (self.anchor_on_period_close or self.require_anchor):
            anchor = self.create_anchor(reason=f"period {period.key} closed")
            period = self._set_period_anchor(period.id, anchor.id)
        return period

    def check_period_can_close(self, key: str) -> None:
        """
        Raises if the key is not a period, the period is already closed, or (with [audit] residual_check =
        "require") an estimate after controls is contradicted by the implemented controls and not explained.
        """
        name, _, start, _ = self._parse_open_period(key, self._periods_like(key))
        if start > date.today():
            self._check_closing_time(name, start, start, None)
        if self.require_anchor and not self.anchoring_enabled():
            raise ConflictError(
                "The period cannot be closed: where users sign in, a closing must be anchored, and anchoring is not set "
                "up. Make a key with 'riskmesh audit keygen', set [audit] signing_key to it (or tsa_url to a "
                "time-stamp authority), and keep a copy of the anchors outside the database ('riskmesh audit anchors "
                "--export'). [audit] require_anchor = false closes without.")
        self._check_residuals_explained()

    def _check_residuals_explained(self) -> None:
        open_ = list(self.contradicted_residuals().values()) if self.residual_check == "require" else []
        if open_:
            names = ", ".join(f"'{r['risk']}'" for r in open_[:5]) + (f" and {len(open_) - 5} more" if len(open_) > 5
                                                                       else "")
            raise ConflictError(f"The period cannot be closed: the implemented controls contradict the estimate after "
                                f"controls of {names}. Correct the estimate or the controls, or explain why the "
                                "estimate stands (riskmesh residual-check).")
        rows = [r for r in self.uncounted_controls() if not r["said"]] if self.residual_check == "require" else []
        if rows:
            names = ", ".join(f"'{r['risk']}'" for r in rows[:5]) + (f" and {len(rows) - 5} more" if len(rows) > 5 else "")
            raise ConflictError(f"The period cannot be closed: the effect of the implemented controls is not in the "
                                f"figures of {names}. Say whether their estimate is from before or after the controls "
                                "(riskmesh residual-check).")

    def _periods_like(self, key: str) -> List[ReportingPeriod]:
        return self.repo.list(ReportingPeriod, key=parse_period(key)[0])

    def _close_prepared(self, key: str, note: Optional[str], accept: Optional[Dict[str, Any]]) -> ReportingPeriod:
        """One write: the data is checked against the run, and the figures frozen, under the same lock."""
        existing = self._periods_like(key)
        key, ptype, start, end = self._parse_open_period(key, existing)
        self._check_residuals_explained()
        run = self.closing_run()
        if run is None:
            raise ConflictError("The figures have not been prepared, or something has changed since (data, method "
                                "or package versions). Prepare the closing first.")
        remarks = (self._check_closing_time(key, start, end, note) + self._check_sources(key, note)
                   + self._check_closer(run))
        accepted = self._check_accepted(run, accept)
        run = self.label_run(run.id, f"Period {key}")
        facts = self._build_facts(key, start, end, run.report)
        card = self._closing_card(run.id)
        period = self._store_period(existing[0] if existing else None, key, ptype, start, end, run.id, facts, note,
                                    card, remarks)
        if accepted:
            self._record_accepted(run, period, accepted)
        return period

    def _closing_card(self, run_id: str) -> Dict[str, Any]:
        """
        The model card of a closing's figures, to keep with the period: what they rested on and the
        conditions for using them, as they were. A card that cannot be made does not stop the closing.
        """
        try:
            card = self.model_card(run_id=run_id)
        except (DomainError, ValueError) as e:
            return {"error": str(e)}
        return {k: v for k, v in card.items() if k != "markdown"}

    def period_model_card(self, key: str) -> Dict[str, Any]:
        """The model card kept with a closed period, with its Markdown."""
        from ..domain import modelcard
        period = self.get_period(key)
        if period.status != "closed":
            raise ConflictError(f"Period {period.key} is not closed.")
        card = period.model_card or {}
        if not card:
            raise ConflictError(f"Period {period.key} was closed before model cards were kept with closings.")
        if card.get("error"):
            raise ConflictError(f"No model card could be made when period {period.key} was closed: {card['error']}")
        return {**card, "period": period.key, "markdown": modelcard.markdown(card)}

    def _store_period(self, existing, key, ptype, start, end, run_id, facts, note,
                      card: Optional[Dict[str, Any]] = None, remarks: Sequence[str] = ()) -> ReportingPeriod:
        before = ReportingPeriod.from_dict(existing.to_dict()) if existing else None
        period = existing or ReportingPeriod(key=key, period_type=ptype, start=start.isoformat(), end=end.isoformat())
        period.status = "closed"
        period.closed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        period.closed_by = self.actor
        period.run_id = run_id
        period.note = note
        period.anchor_id = None
        period.facts_hash = _facts_hash(facts)
        period.model_card = card or {}
        period.remarks = list(remarks)
        period.settings = self._closing_settings()
        run = self.repo.get(AnalysisRun, run_id) if run_id else None
        period.currency = (run.currency if run else None) or self.currency_code
        for fact in facts:
            self.repo.save(fact)
        total = next(f for f in facts if f.level == "total")
        self._save(period, "UPDATE" if before else "CREATE", before,
                   details=f"period {key} closed: {total.risk_count} risks, expected loss "
                           f"{total.eal_residual:,.0f}, {len(facts)} facts" + "".join(f". {r}" for r in remarks))
        return period

    def _closing_settings(self) -> Dict[str, Any]:
        """The scale the scores were given on and which controls held, to keep with the period."""
        return {"likelihood_bands": list(self.scoring.likelihood_bands), "impact_bands": list(self.scoring.impact_bands),
                "segregation_of_duties": self.segregation_of_duties, "residual_check": self.residual_check,
                "require_anchor": self.require_anchor}

    def _set_period_anchor(self, period_id: str, anchor_id: str) -> ReportingPeriod:
        period = self._require(ReportingPeriod, period_id, "Period")
        before = ReportingPeriod.from_dict(period.to_dict())
        period.anchor_id = anchor_id
        self._save(period, "UPDATE", before, details=f"period {period.key} anchored")
        return period

    def reopen_period(self, key: str, reason: Optional[str] = None) -> ReportingPeriod:
        """
        Opens a closed period so it can be closed again, with the reason why. The frozen figures are
        not deleted: they are kept as an earlier version of the period (`versions`, and the facts with
        `superseded` set), so what was reported stays on record. Recorded in the audit trail.
        """
        reason = (reason or "").strip()
        if not reason:
            raise ValidationError("Give the reason for reopening the period: its figures may have been reported.")
        if len(reason) > 1000:
            raise ValidationError("The reason is at most 1,000 characters.")
        period = self.get_period(key)
        if period.status != "closed":
            raise ConflictError(f"Period {period.key} is not closed.")
        self._check_duties(f"reopening period {period.key}", period.closed_by)
        before = ReportingPeriod.from_dict(period.to_dict())
        version = len(period.versions or []) + 1
        for fact in self._current_facts(period_key=period.key):
            fact.superseded = version
            self.repo.save(fact)
        period.versions = list(period.versions or []) + [{
            "version": version, "closed_at": period.closed_at, "closed_by": period.closed_by,
            "run_id": period.run_id, "facts_hash": period.facts_hash, "note": period.note,
            "currency": period.currency, "anchor_id": period.anchor_id, "model_card": period.model_card,
            "remarks": period.remarks, "settings": period.settings,
            "reopened_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "reopened_by": self.actor,
            "reason": reason}]
        period.status = "open"
        period.facts_hash = None
        period.model_card = {}
        period.remarks, period.settings = [], {}
        with self.context(reason=reason):
            self._save(period, "UPDATE", before,
                       details=f"period {period.key} reopened; the figures of closing {version} are kept")
        return period

    def _current_facts(self, **filters: Any) -> List[PeriodFact]:
        """The facts of the current closings, without those of earlier closings of reopened periods."""
        return [f for f in self.repo.list(PeriodFact, **filters) if f.superseded is None]

    def period_facts(self, key: Optional[str] = None, level: Optional[str] = None,
                     version: Optional[int] = None) -> List[PeriodFact]:
        """The frozen figures; with `version`, those of an earlier closing of a reopened period."""
        filters = {k: v for k, v in (("period_key", parse_period(key)[0] if key else None), ("level", level)) if v}
        facts = self._current_facts(**filters) if version is None else \
            [f for f in self.repo.list(PeriodFact, **filters) if f.superseded == version]
        return sorted(facts, key=lambda f: (f.period_end, f.level, f.name or ""))

    def check_periods(self) -> List[Dict[str, Any]]:
        """
        For verify_audit(): the stored facts of every closed period, and of every earlier closing of a
        reopened one, must match the recorded hash.
        """
        errors = []
        for p in self.repo.list(ReportingPeriod):
            if p.status == "closed" and _facts_hash(self._current_facts(period_key=p.key)) != p.facts_hash:
                errors.append({"entity_type": "reporting_period", "entity_id": p.id,
                               "error": f"the frozen figures of period {p.key} were changed"})
            if not p.versions:
                continue
            kept = self.repo.list(PeriodFact, period_key=p.key)
            for v in p.versions:
                rows = [f for f in kept if f.superseded == v.get("version")]
                if v.get("facts_hash") and _facts_hash(rows) != v["facts_hash"]:
                    errors.append({"entity_type": "reporting_period", "entity_id": p.id,
                                   "error": f"the kept figures of closing {v['version']} of period {p.key} "
                                            "were changed"})
        return errors

    def transitions(self, a: Optional[str] = None, b: Optional[str] = None, period_type: Optional[str] = None,
                    basis: str = "residual") -> Dict[str, Any]:
        """
        How the risks moved between the levels of the 5x5 heat map (see domain/transitions.py), from
        the frozen scores of closed periods. Either two periods (`a`, `b`), or every consecutive
        pair of the closed periods of one type (`period_type`: year, quarter or month), added up.
        `basis`: residual (after controls, the default) or inherent. Only reads.
        """
        if basis not in ("residual", "inherent"):
            raise ValidationError("basis must be residual or inherent.")
        if a and b and not period_type:
            periods = [self.get_period(a), self.get_period(b)]
            for p in periods:
                if p.status != "closed":
                    raise ConflictError(f"Period {p.key} is not closed.")
        elif period_type and not (a or b):
            if period_type not in ("year", "quarter", "month"):
                raise ValidationError("period_type must be year, quarter or month.")
            periods = sorted((p for p in self.repo.list(ReportingPeriod)
                              if p.status == "closed" and p.period_type == period_type), key=lambda p: p.end)
            if len(periods) < 2:
                raise ConflictError(f"There are fewer than two closed periods of type {period_type}.")
        else:
            raise ValidationError("Give two periods, or a period type.")

        def scores(key: str) -> Dict[str, Dict[str, Any]]:
            return {f.entity_id: {"name": f.name, "likelihood": getattr(f, f"likelihood_{basis}"),
                                  "impact": getattr(f, f"impact_{basis}"), "score": getattr(f, f"score_{basis}"),
                                  "eal_inherent": f.eal_inherent, "eal_residual": f.eal_residual}
                    for f in self._current_facts(period_key=key, level="risk") if f.entity_id}

        pairs = []
        for x, y in zip(periods, periods[1:]):
            pairs.append((x.key, y.key, transitions.moves(scores(x.key), scores(y.key))))
        everything = [m for _, _, pair_moves in pairs for m in pair_moves]
        return {"basis": basis, "periods": [p.key for p in periods], **transitions.matrix(everything),
                "pairs": [{"from": x, "to": y, "moves": [m for m in pair_moves if m["direction"] != "same"]}
                          for x, y, pair_moves in pairs],
                "unchanged_throughout": transitions.unchanged_throughout(pairs) if len(periods) > 2 else []}

    def backtest(self, key: str, today: Optional[date] = None) -> Dict[str, Any]:
        """
        Tests the forecast of a closed period against the incidents of the year after it (the test
        year), risk by risk, after controls: see domain/backtest.py. Only reads.

        Until the test year is over `complete` is False and there are no tests, only what has
        happened so far. The incidents are those of the incident register that name the risk that
        materialised, and the risk events of type INCIDENT (near misses and audit findings do not
        count). One of each on the same risk and day is the same incident, counted once, with the
        register's amount when it has one. Risks that were not in the forecast but had incidents are
        listed in `not_forecast`; register incidents that name no risk are only counted in a note.
        """
        period = self.get_period(key)
        if period.status != "closed":
            raise ConflictError(f"Period {period.key} is not closed.")
        run = self._period_run(period)
        if run is None:
            raise ConflictError(f"The analysis run of period {period.key} is not stored, so its forecast is not known.")
        end = date.fromisoformat(period.end)
        start = end + timedelta(days=1)
        try:
            last = start.replace(year=start.year + 1) - timedelta(days=1)
        except ValueError:  # 29 February
            last = start.replace(year=start.year + 1, day=28)
        today = today or date.today()
        complete = today > last

        forecast_currency = period.currency or run.currency
        comparable = forecast_currency is None or forecast_currency == self.currency_code
        forecasts = run.report["residual"]["risks"]
        first, upto = start.isoformat(), min(last, today).isoformat()
        # (risk, day) -> the amounts of the register's incidents and of the risk events that day
        register: Dict[tuple, List[Optional[float]]] = defaultdict(list)
        unlinked = 0
        for i in self.repo.list(Incident):
            if first <= i.detected_at[:10] <= upto:
                if i.risk_id:
                    register[(i.risk_id, i.detected_at[:10])].append(i.financial_impact)
                else:
                    unlinked += 1
        logged: Dict[tuple, List[Optional[float]]] = defaultdict(list)
        for e in self.repo.list(RiskEvent):
            if e.event_type == "INCIDENT" and first <= e.date[:10] <= upto:
                logged[(e.risk_id, e.date[:10])].append(e.financial_impact)
        outcomes: Dict[str, Dict[str, Any]] = defaultdict(
            lambda: {"events": 0, "loss": 0.0, "unknown_loss": 0, "from_register": 0, "from_risk_events": 0})
        in_both = 0
        for key_ in register.keys() | logged.keys():
            reg, log = register.get(key_, []), logged.get(key_, [])
            # paired one to one: the register's amount, else the risk event's
            paired = min(len(reg), len(log))
            in_both += paired
            amounts = [r if r is not None else e for r, e in zip(reg, log)] + reg[paired:] + log[paired:]
            o = outcomes[key_[0]]
            o["events"] += len(amounts)
            o["from_register"] += len(reg)
            o["from_risk_events"] += len(log) - paired
            for amount in amounts:
                if amount is None:
                    o["unknown_loss"] += 1
                else:
                    o["loss"] += float(amount)
        in_forecast = {f["id"] for f in forecasts}
        names = {r.id: r.name for r in self.repo.list(Risk)}
        not_forecast = [{"id": rid, "name": names.get(rid), **o} for rid, o in sorted(outcomes.items())
                        if rid not in in_forecast]

        result = backtest.evaluate(forecasts, outcomes, comparable)
        total = run.report["residual"]["total"]
        actual = sum(o["loss"] for o in outcomes.values())
        notes = []
        if not complete:
            notes.append(f"The test year ends on {last.isoformat()}; until then there are no tests.")
            result.update(frequency=None, brier=None, exceedance={level: None for level, _ in backtest.LEVELS})
        if not comparable:
            notes.append(f"The forecast is in {forecast_currency} and the losses in {self.currency_code}, "
                         "so the losses are not tested.")
        unknown = sum(o["unknown_loss"] for o in outcomes.values())
        if unknown:
            notes.append(f"{unknown} incidents have no amount: their risks are left out of the tests of P90 and P99, "
                         "and the total loss is at least the amount shown.")
        if not_forecast:
            notes.append(f"{len(not_forecast)} risks had incidents but were not in the forecast.")
        if in_both:
            notes.append(f"{in_both} {'incident is' if in_both == 1 else 'incidents are'} both in the incident "
                         "register and among the risk events (same risk and day) and "
                         f"{'counts' if in_both == 1 else 'count'} once.")
        if unlinked:
            notes.append(f"{unlinked} {'incident' if unlinked == 1 else 'incidents'} in the register "
                         f"{'names' if unlinked == 1 else 'name'} no risk that materialised, so "
                         f"{'it is' if unlinked == 1 else 'they are'} not counted: link "
                         f"{'it' if unlinked == 1 else 'them'} to a risk.")
        return {
            "period": period.key, "run_id": run.id, "run_number": run.number, "method": self._method_of(run),
            "test_year": {"start": start.isoformat(), "end": last.isoformat()}, "complete": complete,
            "currency": forecast_currency or self.currency_code,
            **result,
            "total": {"actual_loss": actual if comparable else None, "mean": total.get("mean"),
                      "p50": total.get("p50"), "p90": total.get("p90"), "p99": total.get("p99"),
                      "position": backtest.position(actual, total) if comparable and complete else None},
            "not_forecast": not_forecast, "notes": notes,
        }

    def backtest_all(self, today: Optional[date] = None) -> Dict[str, Any]:
        """The tests of `backtest` over every closed period with a complete test year, taken together. Only reads."""
        results, periods = [], []
        end: Optional[str] = None
        for p in sorted((p for p in self.list_periods() if p.status == "closed" and p.run_id), key=lambda p: p.end):
            try:
                b = self.backtest(p.key, today=today)
            except (ConflictError, ValidationError):
                continue
            # test years that overlap would count the same incidents twice: only the first of them is used
            if b["complete"] and (end is None or b["test_year"]["start"] > end):
                results.append(b)
                periods.append(p.key)
                end = b["test_year"]["end"]
        return {"periods": periods, **backtest.pooled(results)}

    def period_accuracy(self) -> List[Dict[str, Any]]:
        """
        Closed figures that may be inaccurate. Only reads, and there are two kinds (`kind`).

        "closing-1": its percentiles were averages of the percentiles of blocks, which is wrong
        at jumps and where the curve is flat (see _signs_in_closing_1). `undecided` says what
        the stored data cannot show.

        "driver": closed with closing-1 or closing-2, and correlated risks also had a varying
        driver. Their correlation removed the dependence the driver gave (see dependence.py), so
        the percentiles of sums with them may be too low. See _driver_accuracy.

        "grid": before analytic-3 the engine used one grid per
        risk or sum, and could round away (or up) losses that were small compared with its step.
        Compares each period's frozen figures with the run they came from. The
        expected loss in a period comes from a formula instead of a grid, so if the run's own
        mean is different, the percentiles next to it are off as well. A step that is large
        compared with a percentile shows the same. One row per closed period calculated that way.

        `outages`: the period has risks with outage consequences. Their expected loss and 1-5
        scores could be wrong too (see README), which cannot be seen from the frozen figures.
        """
        out = []
        for period in self.list_periods():
            if period.status != "closed":
                continue
            run = self._period_run(period)
            if run is not None and run.engine == "closing":
                if run.params.get("method") == "closing-1":
                    out.append(self._closing_1_accuracy(period, run))
                if run.params.get("method") in DRIVER_METHODS:
                    driven = self._driver_accuracy(period, run)
                    if driven is not None:
                        out.append(driven)
                continue
            if run is not None and (run.engine != "analytic"
                                    or run.params.get("engine_version") == analytic.ENGINE_VERSION):
                continue
            row: Dict[str, Any] = {"kind": "grid", "period": period.key, "run_id": period.run_id,
                                   "undecided": None,
                                   "run_number": run.number if run else None,
                                   "engine_version": run.params.get("engine_version") if run else None,
                                   "run_found": run is not None, "affected": [],
                                   "outages": bool(run and any((run.report.get(side) or {}).get("consequences")
                                                               for side in ("inherent", "residual")))}
            facts = self.period_facts(period.key) if run else []
            for fact in sorted(facts, key=lambda f: ("total", "unit", "category", "risk").index(f.level)):
                problems = []
                # the only percentile before controls in a period is P99
                for side, eal, figures in (("residual", fact.eal_residual, ("p50", "p90", "p99")),
                                           ("inherent", fact.eal_inherent, ("p99",))):
                    stats = _run_figures(run.report.get(side) or {}, fact)  # type: ignore[union-attr]
                    if stats is not None:
                        problems += [{"basis": side, **p} for p in _signs_of_error(stats, eal or 0.0, figures)]
                if problems:
                    row["affected"].append({"level": fact.level, "entity_id": fact.entity_id, "name": fact.name,
                                            "problems": problems})
            out.append(row)
        return out

    def _closing_1_accuracy(self, period: ReportingPeriod, run: AnalysisRun) -> Dict[str, Any]:
        accepted = _ids(self._accepted_in(run, period))
        affected = []
        facts = [f for f in self.period_facts(period.key) if f.level != "category"]
        for fact in sorted(facts, key=lambda f: ("total", "unit", "risk").index(f.level)):
            problems = _signs_in_closing_1(run, fact, accepted)
            if problems:
                affected.append({"level": fact.level, "entity_id": fact.entity_id, "name": fact.name,
                                 "problems": problems})
        return {"kind": "closing-1", "period": period.key, "run_id": run.id, "run_number": run.number,
                "engine_version": "closing-1", "run_found": True, "affected": affected, "outages": False,
                "undecided": CLOSING_1_UNDECIDED}

    def _driver_accuracy(self, period: ReportingPeriod, run: AnalysisRun) -> Optional[Dict[str, Any]]:
        """
        A closing run whose correlated risks (stored in the run) had a varying driver. The drivers
        are not stored in the run, so today's are used, if they have not changed since the run was
        made (the audit log shows that). Otherwise it cannot be decided: `decided` is False and
        `affected` lists the correlated risks that have a varying driver today. Only drivers of
        more than one risk count: alone, a risk has no dependence through it to lose. None: no
        correlations, or none of the correlated risks had such a driver.
        """
        correlated = {p[k] for basis in ("inherent", "residual")
                      for p in ((run.report.get(basis) or {}).get("correlation") or {}).get("pairs", [])
                      for k in ("risk_a_id", "risk_b_id")}
        if not correlated:
            return None
        varying = {d.id: d for d in self.repo.list(Driver) if float(d.uncertainty or 1.0) > 1.0}
        drives: Dict[str, List[str]] = defaultdict(list)
        for e in self.repo.list(DriverEffect):
            if e.driver_id in varying and (e.frequency_sensitivity or e.impact_sensitivity):
                drives[e.driver_id].append(e.risk_id)
        drivers: Dict[str, List[str]] = defaultdict(list)
        for d, risks in drives.items():
            for rid in risks if len(set(risks)) > 1 else []:
                drivers[rid].append(d)
        changed = any(e.seq > run.audit_seq and e.entity_type in (Driver.kind, DriverEffect.kind)
                      for e in self.repo.list(AuditEntry))
        names = {r.id: r.name for r in self.repo.list(Risk)}
        affected = [{"level": "risk", "entity_id": rid, "name": names.get(rid),
                     "problems": [{"sign": "driver_and_correlation", "basis": "residual",
                                   "drivers": sorted(varying[d].name for d in drivers[rid])}]}
                    for rid in sorted(correlated, key=lambda r: names.get(r) or r) if drivers.get(rid)]
        if not affected and not changed:
            return None
        return {"kind": "driver", "period": period.key, "run_id": run.id, "run_number": run.number,
                "engine_version": run.params.get("method"), "run_found": True, "affected": affected,
                "outages": False, "decided": not changed, "undecided": DRIVER_UNDECIDED,
                "note": None if not changed else ("The drivers or their effects have changed since the period was "
                                                  "closed, so the risks listed are those with a varying driver "
                                                  "today; which had one then cannot be decided.")}

    # -- building the fact table ---------------------------------------------------------

    def _build_facts(self, key: str, start: date, end: date, result: Dict[str, Any]) -> List[PeriodFact]:
        end_s = end.isoformat()
        residual = {r["id"]: r for r in result["residual"]["risks"]}
        inherent = {r["id"]: r for r in result["inherent"]["risks"]}
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        controls = self.repo.list(Control)
        events = [e for e in self.repo.list(RiskEvent) if start.isoformat() <= e.date[:10] <= end_s]
        ev_count: Dict[str, int] = defaultdict(int)
        ev_loss: Dict[str, float] = defaultdict(float)
        for e in events:
            ev_count[e.risk_id] += 1
            ev_loss[e.risk_id] += e.financial_impact or 0.0

        facts: List[PeriodFact] = []
        risk_rows = {}
        for r in self.list_risk_views():
            inh, res = r["scores"]["inherent"], r["scores"]["residual"]
            sim = residual.get(r["id"], {})
            fact = PeriodFact(
                period_key=key, period_end=end_s, level="risk", entity_id=r["id"], name=r["name"],
                business_unit_id=r["business_unit_id"], category=r.get("category"), risk_count=1,
                high_risk_count=int(inh["score"] >= 9), eal_inherent=inh["expected_annual_loss"],
                eal_residual=res["expected_annual_loss"], p50=sim.get("p50"), p90=sim.get("p90"),
                p99=sim.get("p99"), tvar99=sim.get("tvar99"), p99_inherent=inherent.get(r["id"], {}).get("p99"),
                likelihood_inherent=inh["likelihood"], impact_inherent=inh["impact"], score_inherent=inh["score"],
                likelihood_residual=res["likelihood"], impact_residual=res["impact"], score_residual=res["score"],
                controls=len(r["control_ids"]), events=ev_count[r["id"]], actual_loss=ev_loss[r["id"]])
            facts.append(fact)
            risk_rows[r["id"]] = fact

        def summary(rows: List[PeriodFact], **fields) -> PeriodFact:
            return PeriodFact(
                period_key=key, period_end=end_s, risk_count=len(rows),
                high_risk_count=sum(f.high_risk_count or 0 for f in rows),
                eal_inherent=sum(f.eal_inherent or 0.0 for f in rows),
                eal_residual=sum(f.eal_residual or 0.0 for f in rows),
                score_inherent=_avg([f.score_inherent for f in rows if f.score_inherent is not None]),
                score_residual=_avg([f.score_residual for f in rows if f.score_residual is not None]),
                events=sum(f.events or 0 for f in rows), actual_loss=sum(f.actual_loss or 0.0 for f in rows),
                **fields)

        sim_units_inh = {u["id"]: u for u in result["inherent"]["business_units"]}
        # after the insurance in force; what is not insured is the same net as gross
        cover = result["residual"].get("net_of_insurance") or {}
        net_units = {u["id"]: u for u in cover.get("business_units", [])}

        def net(fact: PeriodFact, gross: Dict[str, Any], figures: Optional[Dict[str, Any]],
                recovered: float) -> PeriodFact:
            fact.eal_net = (fact.eal_residual or 0.0) - recovered
            fact.p99_net, fact.tvar99_net = (figures or gross)["p99"], (figures or gross)["tvar99"]
            return fact
        for u in result["residual"]["business_units"]:
            subtree = set(self._descendant_ids(u["id"]))
            rows = [f for f in risk_rows.values() if f.business_unit_id in subtree]
            stats = u["rolled_up"]
            covered = net_units.get(u["id"]) or {}
            facts.append(net(summary(rows, level="unit", entity_id=u["id"], name=units[u["id"]].name if u["id"] in units
                                 else u["name"], business_unit_id=u["parent_id"], p50=stats["p50"], p90=stats["p90"],
                                 p99=stats["p99"], tvar99=stats["tvar99"],
                                 p99_inherent=sim_units_inh.get(u["id"], {}).get("rolled_up", {}).get("p99"),
                                 controls=sum(1 for c in controls if c.business_unit_id in subtree)),
                             stats, covered.get("figures"), covered.get("recovered_mean", 0.0)))

        by_category: Dict[str, List[PeriodFact]] = defaultdict(list)
        for f in risk_rows.values():
            by_category[f.category or "uncategorised"].append(f)
        for cat, rows in sorted(by_category.items()):
            facts.append(summary(rows, level="category", entity_id=cat, name=cat, category=cat))

        total = result["residual"]["total"]
        facts.append(net(summary(list(risk_rows.values()), level="total", premium=cover.get("premium", 0.0), name="Total", p50=total["p50"],
                             p90=total["p90"], p99=total["p99"], tvar99=total["tvar99"],
                             p99_inherent=result["inherent"]["total"]["p99"], controls=len(controls),
                             control_effectiveness=self.control_effectiveness()),
                         total, cover.get("total"), cover.get("recovered_mean", 0.0)))
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for f in facts:
            f.created_at = f.updated_at = now
        return facts

    # -- the method a period was closed with ---------------------------------------------------------

    def _period_run(self, period: ReportingPeriod) -> Optional[AnalysisRun]:
        return self.repo.get(AnalysisRun, period.run_id) if period.run_id else None

    @staticmethod
    def _method_of(run: Optional[AnalysisRun]) -> Optional[str]:
        """The closing method, or for earlier periods the version of the analytic engine (None: the run is not stored)."""
        if run is None:
            return None
        return run.params.get("method") if run.engine == "closing" else run.params.get("engine_version") or run.engine

    @staticmethod
    def _accepted_in(run: Optional[AnalysisRun], period: ReportingPeriod) -> List[Dict[str, Any]]:
        """What was accepted when the period was (last) closed."""
        if run is None or run.engine != "closing" or not run.report["closing"]["uncertain"]:
            return []
        mine = [a for a in run.report["closing"].get("accepted", []) if a["period"] == period.key]
        return mine[-1:]

    def period_details(self) -> Dict[str, Dict[str, Any]]:
        """
        For each closed period, its `method`, the uncertain figures that were `accepted` (with the
        reason, by whom and when), and `uncertain_count`: how many figures of its total, units and
        risks are uncertain (None: not known with its method). Read from its run: the frozen
        figures have no such fields.
        """
        out: Dict[str, Dict[str, Any]] = {}
        for p in self.repo.list(ReportingPeriod):
            if p.status == "closed":
                run = self._period_run(p)
                method = self._method_of(run)
                count = None
                if run is not None and run.engine == "closing" and method != "closing-1":
                    frozen = set(CERTAINTY.values())
                    count = sum(1 for u in closing.all_uncertain(run.report) if (u["basis"], u["figure"]) in frozen)
                out[p.key] = {"method": method, "accepted": self._accepted_in(run, p), "uncertain_count": count,
                              "currency": p.currency or (run.currency if run else None),
                              "remarks": list(p.remarks or []) + (
                                  [f"Closed again: closing {len(p.versions) + 1} of the period. The earlier figures "
                                   "are kept."] if p.versions else [])}
        return out

    def facts_certainty(self, facts: List[PeriodFact]) -> List[Dict[str, Optional[bool]]]:
        """For each fact: {simulated field: uncertain (True, False, or None: not known)}."""
        periods = {p.key: p for p in self.repo.list(ReportingPeriod) if p.status == "closed"}
        known: Dict[str, Any] = {}
        out = []
        for f in facts:
            if f.period_key not in known:
                period = periods.get(f.period_key)
                run = self._period_run(period) if period else None
                known[f.period_key] = run, self._accepted_in(run, period) if period else []
            run, accepted = known[f.period_key]
            out.append({field: _certainty(run, accepted, f, field) for field in CERTAINTY})
        return out

    def facts_with_certainty(self, key: Optional[str] = None, level: Optional[str] = None) -> List[Dict[str, Any]]:
        facts = self.period_facts(key, level)
        return [{**f.to_dict(), "uncertain": c} for f, c in zip(facts, self.facts_certainty(facts))]

    # -- reports ---------------------------------------------------------------------------------

    def trend(self, metric: str = "eal_residual", level: str = "total",
              entity_id: Optional[str] = None, period_type: Optional[str] = None,
              structure: str = "reported") -> List[Dict[str, Any]]:
        """
        One value per closed period, oldest first (e.g. expected loss of a unit per quarter).
        For a unit, structure="current" adds the risks of each period up on today's
        organisation. Only for figures that can be added up (percentiles cannot). The
        frozen figures themselves never change. `unallocated` is the part of the period
        that cannot be placed in a unit today (e.g. a deleted risk in a unit that was split).
        """
        if structure not in ("reported", "current"):
            raise ValidationError("structure must be 'reported' or 'current'.")
        if structure == "current" and (level != "unit" or metric not in ADDITIVE_METRICS):
            raise ValidationError("Only units can be shown on today's organisation, and only "
                                  f"{', '.join(ADDITIVE_METRICS)}: other figures cannot be added up.")
        if metric not in FACT_METRICS:
            raise ValidationError(f"metric must be one of {', '.join(FACT_METRICS)}.")
        closed = {p.key: p for p in self.repo.list(ReportingPeriod) if p.status == "closed"
                  and (period_type is None or p.period_type == period_type)}
        rows = [f for f in self._current_facts(level=level)
                if f.period_key in closed and (entity_id is None or f.entity_id == entity_id)]
        if level != "total" and entity_id is None:
            raise ValidationError("Give entity_id for unit, category or risk trends.")
        if structure == "current":
            return self._trend_on_current(metric, str(entity_id), closed)
        details = self.period_details()
        runs = {k: self._period_run(p) for k, p in closed.items()} if metric in SIMULATED_METRICS else {}
        out = []
        for f in sorted(rows, key=lambda f: f.period_end):
            row: Dict[str, Any] = {"period": f.period_key, "period_end": f.period_end, "value": getattr(f, metric),
                                   "method": details[f.period_key]["method"]}
            if metric in SIMULATED_METRICS:
                run = runs.get(f.period_key)
                row["uncertain"] = _certainty(run, details[f.period_key]["accepted"], f, metric)
                row["interval"] = None
                if run is not None and run.engine == "closing":
                    basis, figure = CERTAINTY[metric]
                    figures = _basis_figures(run, basis, f) or {}
                    row["interval"] = figures.get("interval", {}).get(figure)
            out.append(row)
        return out

    def _trend_on_current(self, metric: str, unit_id: str, closed: Dict[str, ReportingPeriod]) -> List[Dict[str, Any]]:
        unit = self._require(BusinessUnit, unit_id, "Business unit")
        if unit.closed_on:
            raise ValidationError(f"'{unit.name}' is closed, so it is not part of today's organisation; "
                                  "use structure='reported'.")
        subtree = set(self._descendant_ids(unit_id))
        risk_unit = {r.id: r.business_unit_id for r in self.repo.list(Risk)}
        where: Dict[Optional[str], Optional[str]] = {}
        out = []
        for period in sorted(closed.values(), key=lambda p: p.end):
            value = unallocated = 0.0
            for f in self._current_facts(period_key=period.key, level="risk"):
                now = risk_unit.get(str(f.entity_id))
                if now is None:  # deleted since: where its unit then belongs today
                    if f.business_unit_id not in where:
                        where[f.business_unit_id] = self.current_unit_id(f.business_unit_id)
                    now = where[f.business_unit_id]
                amount = getattr(f, metric) or 0
                if now in subtree:
                    value += amount
                elif now is None:
                    unallocated += amount
            out.append({"period": period.key, "period_end": period.end, "value": value, "unallocated": unallocated})
        return out

    def compare_periods(self, a: str, b: str) -> Dict[str, Any]:
        """
        Risk-by-risk comparison of two closed periods, with the bridge and heat-map moves.

        If one was closed with the analytic engine and the other with a closing method, the change
        in P99 of the total, units and risks is split (`p99_split`): `risk` is the change according
        to the analytic engine, which can calculate both periods in the same way, and `method` is
        the rest. Between two closing methods it is None: both have the correlations and the
        drivers' variation, so the rest would also contain real changes in those.
        """
        pa, pb = self.get_period(a), self.get_period(b)
        for p in (pa, pb):
            if p.status != "closed":
                raise ConflictError(f"Period {p.key} is not closed.")
        run_a, run_b = self._period_run(pa), self._period_run(pb)
        methods = [self._method_of(r) for r in (run_a, run_b)]
        changed = methods[0] != methods[1] and not set(methods) <= set(SAME_GROSS)
        closings = all(r is not None and r.engine == "closing" for r in (run_a, run_b))
        accepted = [self._accepted_in(r, p) for r, p in ((run_a, pa), (run_b, pb))]
        fa = {(f.level, f.entity_id): f for f in self._current_facts(period_key=pa.key)}
        fb = {(f.level, f.entity_id): f for f in self._current_facts(period_key=pb.key)}

        def diff_rows(level: str) -> List[Dict[str, Any]]:
            keys = sorted({k for k in fa if k[0] == level} | {k for k in fb if k[0] == level},
                          key=lambda k: (_fact(fb.get(k) or fa.get(k)).name or ""))
            out = []
            for k in keys:
                x, y = fa.get(k), fb.get(k)
                row: Dict[str, Any] = {"id": k[1], "name": _fact(y or x).name, "status": "new" if x is None else "removed" if y is None
                       else "changed" if any(getattr(x, m) != getattr(y, m) for m in ("eal_inherent", "eal_residual"))
                       else "unchanged"}
                for m in ("eal_inherent", "eal_residual", "p99", "score_inherent", "score_residual", "actual_loss"):
                    va, vb = getattr(x, m) if x else None, getattr(y, m) if y else None
                    row[m] = {"a": va, "b": vb, "change": (vb or 0) - (va or 0) if va is not None or vb is not None
                              else None}
                if level in ("total", "unit"):  # after insurance: only known for periods closed with closing-4
                    for m in ("eal_net", "p99_net", "premium") if level == "total" else ("eal_net", "p99_net"):
                        va, vb = getattr(x, m) if x else None, getattr(y, m) if y else None
                        row[m] = {"a": va, "b": vb, "change": vb - va if va is not None and vb is not None else None}
                if level != "category":  # true, false, or null: not known (or not in the period)
                    row["p99_uncertain"] = {
                        "a": _certainty(run_a, accepted[0], x, "p99") if x is not None else None,
                        "b": _certainty(run_b, accepted[1], y, "p99") if y is not None else None}
                if changed and level != "category":
                    row["p99_split"] = None
                    if x is not None and y is not None and not closings:
                        ex, ey = _analytic_p99(run_a, x), _analytic_p99(run_b, y)
                        if ex is not None and ey is not None and x.p99 is not None and y.p99 is not None:
                            row["p99_split"] = {"risk": ey - ex, "method": (y.p99 - ey) - (x.p99 - ex)}
                if level == "risk":
                    row["heatmap"] = {"a": [x.likelihood_residual, x.impact_residual] if x else None,
                                      "b": [y.likelihood_residual, y.impact_residual] if y else None}
                out.append(row)
            return out

        risks = diff_rows("risk")
        new = sum(r["eal_residual"]["b"] for r in risks if r["status"] == "new")
        removed = sum(r["eal_residual"]["a"] for r in risks if r["status"] == "removed")
        common = [r for r in risks if r["status"] in ("changed", "unchanged")]
        estimates = sum(r["eal_inherent"]["change"] for r in common)
        control_effect = sum((r["eal_inherent"]["b"] - r["eal_residual"]["b"])
                             - (r["eal_inherent"]["a"] - r["eal_residual"]["a"]) for r in common)
        ta, tb = fa[("total", None)], fb[("total", None)]
        engines = {r.params.get("engine_version") if r.engine == "analytic" else r.params.get("analytic_version")
                   for r in (run_a, run_b) if r is not None}
        note = None
        old_drivers = (" Before closing-3, a correlation removed the dependence that a shared varying driver gives, "
                       "so where correlated risks had such a driver, sums came out too low (see period accuracy).")
        if changed and closings:
            note = "The periods were closed with different closing methods, which can change P50-P99 and TVaR."
            if "closing-1" in methods:
                note += (" The percentiles of closing-1 are averages of blocks of years, so at a jump in the losses, "
                         "or where the curve is flat, the difference can be large.")
            if DRIVER_METHODS[0] in methods or DRIVER_METHODS[1] in methods:
                note += old_drivers
            note += (" Both methods include the correlations and the drivers, so the change of method cannot be "
                     "separated from the change in the risk.")
        elif changed:
            note = ("The periods were closed with different methods, which changes P50-P99 and TVaR. P99 is split "
                    "into the change in the risk and the change of method.")
            if "closing-1" in methods:
                note += (" The percentiles of closing-1 could be averages across a jump, which is then part of the "
                         "change of method.")
            if DRIVER_METHODS[0] in methods or DRIVER_METHODS[1] in methods:
                note += old_drivers + " That is then part of the change of method."
            if None in (run_a, run_b):
                note += " The run of one of them is not stored, so this cannot be done here."
            elif len(engines) > 1:
                note += (" They used different versions of the analytic engine, so its corrections are part of "
                         "the change in the risk as well. They cannot be separated.")
        scales = [{k: (p.settings or {}).get(k) for k in ("likelihood_bands", "impact_bands")} for p in (pa, pb)]
        scale_changed = None if not all(s["impact_bands"] for s in scales) else scales[0] != scales[1]
        if scale_changed:
            note = ((note + " ") if note else "") + (
                "The 1-5 scales were changed between the two closings, so scores and places in the heat map cannot be "
                "compared: a move can come from the scale alone. The amounts are not affected.")
        remarks = {p.key: self.period_details()[p.key]["remarks"] for p in (pa, pb)}
        return {
            "a": pa.key, "b": pb.key, "scale_changed": scale_changed, "remarks": remarks,
            "method": {"a": methods[0], "b": methods[1], "changed": changed, "note": note},
            "total": diff_rows("total")[0],
            "bridge": {k: v + 0.0 for k, v in (  # + 0.0 turns -0.0 into 0.0
                ("start", ta.eal_residual or 0.0), ("new_risks", new), ("removed_risks", -removed),
                ("changed_estimates", estimates), ("controls", -control_effect), ("end", tb.eal_residual or 0.0))},
            "risks": risks,
            "units": diff_rows("unit"),
            "categories": diff_rows("category"),
            "heatmap_moves": [{"id": r["id"], "name": r["name"], **r["heatmap"]} for r in risks
                              if r["heatmap"]["a"] != r["heatmap"]["b"]],
        }


def facts_to_csv(facts: List[PeriodFact], details: Optional[Dict[str, Dict[str, Any]]] = None,
                 certainty: Optional[List[Dict[str, Optional[bool]]]] = None, demo_notice: Optional[str] = None,
                 sandbox_notice: Optional[str] = None, currency: Optional[str] = None,
                 danish_excel: bool = False) -> str:
    """
    All facts as CSV (UTF-8 with BOM, so Excel shows æøå correctly). With the details of the
    periods and the certainty of the facts (see period_details and facts_certainty), also the
    method and which figures are uncertain: true, false, or empty when it is not known. On demo data
    (demo_notice) and in a sandbox (sandbox_notice) every row starts with a column that says so. The
    column `currency` says what each period's amounts are in (`currency` for periods that do not say). danish_excel: see spreadsheet.CsvWriter.
    """
    import io

    from .spreadsheet import CsvWriter
    columns = [c for c in PeriodFact.field_names() if c not in ("id", "created_at", "updated_at", "superseded")]
    buf = io.StringIO()
    writer = CsvWriter(buf, danish_excel)
    extra = details is not None and certainty is not None
    marks = [n for n in (demo_notice, sandbox_notice) if n]
    writer.row([*(["demo_data"] if demo_notice else []), *(["sandbox"] if sandbox_notice else []), *columns,
                "currency", *(["method", *(f"{field}_uncertain" for field in CERTAINTY)] if extra else [])])
    for n, f in enumerate(facts):
        row = [getattr(f, c) for c in columns] + [(details or {}).get(f.period_key, {}).get("currency") or currency]
        if details is not None and certainty is not None:
            row += [details.get(f.period_key, {}).get("method"), *certainty[n].values()]
        writer.row([*marks, *row])
    return "\ufeff" + buf.getvalue()


REPORTING_WRITE_METHODS = ("_close_prepared", "_store_period", "_set_period_anchor", "reopen_period")
