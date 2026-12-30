"""
Evidence: our own observed events and public benchmarks, and what they say
about the estimates.

An observation is evidence for a risk when it names the risk, or when its
category is one of the risk's evidence categories (or the risk's own
category) and its level fits the risk:

- at a supplier: the risk names that supplier (or one it subcontracts to);
- at a business unit: the unit is the risk's unit or one below it;
- at group level: the risk belongs to a top-level unit.

The period the data covers runs from when recording started - the first
entry in the sources those observations come from (or of those categories
when no source is given) - to today, unless `since` is given. A benchmark is
evidence when its category matches. See domain/calibration.py for the maths;
nothing changes until apply_calibration is called.

The review list (calibration_check, calibration_reviews): a risk whose observed events disagree with
its estimate says so - its estimate outside the calibrated 90% interval of the frequency, or a fitted
loss tail heavier than its own. Someone then decides: apply the calibrated value, or keep the estimate
("seen, kept"), each with a reason in the audit log. Either keeps the risk off the list until new events
are recorded for it.
"""

import math
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence

from ..domain import calibration as cal
from ..domain import risk_model
from ..domain.errors import ValidationError
from ..domain.methods import QUANTITATIVE
from ..domain.models import Benchmark, BusinessUnit, Incident, Observation, Risk, RiskEvent, Supplier
from .core import ServiceCore

MAX_POINTS_PER_ROW = 1000


REVIEW_AGAIN_DAYS = 365   # a kept or applied estimate that still disagrees is looked at again after this


class Evidence(ServiceCore):
    """Mixin for RiskService (uses _create/_update/_delete/_require/repo/_descendant_ids/update_risk)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        @staticmethod
        def _chain(supplier_ids, suppliers: Dict[str, Supplier]) -> Dict[str, int]: ...
        def _descendant_ids(self, unit_id: str, units: Optional[List[BusinessUnit]] = None) -> List[str]: ...
        def get_risk(self, risk_id: str) -> Risk: ...
        def update_risk(self, risk_id: str, **changes: Any) -> Risk: ...
        def engine_risk(self, risk: Risk, g: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...


    # -- validation (called from RiskService._validate) --------------------------------

    def _validate_evidence(self, e) -> bool:
        if isinstance(e, Observation):
            if not e.category or not str(e.category).strip():
                raise ValidationError("An observation needs a category, e.g. 'data breach'.")
            e.category = str(e.category).strip()
            self._date(e.date, "date")
            e.date = str(e.date)[:10]
            if isinstance(e.count, bool) or not isinstance(e.count, (int, float)) or e.count < 0 \
                    or float(e.count) != int(e.count):
                raise ValidationError("count must be a whole number (0 or more).")
            e.count = int(e.count)
            self._non_negative(e.loss, "loss")
            self._non_negative(e.penalties_paid, "penalties_paid")
            if e.outage_hours is not None:
                if isinstance(e.outage_hours, bool) or not isinstance(e.outage_hours, (int, float)) \
                        or not 0 <= float(e.outage_hours) < 1e6:
                    raise ValidationError("outage_hours must be 0 or more: the hours the outage lasted per event "
                                          "(0: it took nothing down).")
                e.outage_hours = float(e.outage_hours)
            if e.penalties_paid is not None and e.loss is not None and e.penalties_paid > e.loss:
                raise ValidationError("penalties_paid is part of the loss, so it cannot be more than the loss.")
            if e.business_unit_id and e.supplier_id:
                raise ValidationError("An observation is at a business unit or at a supplier, not both.")
            return True
        if isinstance(e, Benchmark):
            self._name(e, "Benchmark")
            if not e.category or not str(e.category).strip():
                raise ValidationError("A benchmark needs a category, e.g. 'data breach'.")
            e.category = str(e.category).strip()
            self._non_negative(e.events_per_year, "events_per_year")
            self._non_negative(e.loss_p10, "loss_p10")
            self._non_negative(e.loss_p90, "loss_p90")
            if (e.loss_p10 is None) != (e.loss_p90 is None):
                raise ValidationError("Give both loss_p10 and loss_p90, or neither.")
            if e.loss_p10 is not None and e.loss_p90 is not None and not 0 < e.loss_p10 < e.loss_p90:
                raise ValidationError("loss_p10 must be positive and below loss_p90.")
            if e.events_per_year is None and e.loss_p10 is None:
                raise ValidationError("A benchmark needs events per year, a loss range, or both.")
            if isinstance(e.weight, bool) or not isinstance(e.weight, (int, float)) or e.weight <= 0:
                raise ValidationError("weight must be a positive number.")
            return True
        return False

    # -- CRUD ---------------------------------------------------------------------------------

    def create_observation(self, date: str, category: str, **optional: Any) -> Observation:
        return self._create(Observation, date=date, category=category, **optional)

    def get_observation(self, observation_id: str) -> Observation:
        return self._require(Observation, observation_id, "Observation")

    def list_observations(self, category: Optional[str] = None) -> List[Observation]:
        out = self.repo.list(Observation)
        if category:
            out = [o for o in out if o.category.lower() == category.lower()]
        return sorted(out, key=lambda o: o.date, reverse=True)

    def update_observation(self, observation_id: str, **changes: Any) -> Observation:
        return self._update(Observation, observation_id, changes)

    def delete_observation(self, observation_id: str) -> None:
        self._delete(Observation, observation_id)

    def create_benchmark(self, name: str, category: str, **optional: Any) -> Benchmark:
        return self._create(Benchmark, name=name, category=category, **optional)

    def get_benchmark(self, benchmark_id: str) -> Benchmark:
        return self._require(Benchmark, benchmark_id, "Benchmark")

    def list_benchmarks(self) -> List[Benchmark]:
        return sorted(self.repo.list(Benchmark), key=lambda b: (b.category.lower(), b.name))

    def update_benchmark(self, benchmark_id: str, **changes: Any) -> Benchmark:
        return self._update(Benchmark, benchmark_id, changes)

    def delete_benchmark(self, benchmark_id: str) -> None:
        self._delete(Benchmark, benchmark_id)

    def _delete_observations_at(self, field: str, value: str) -> None:
        """Observations at a deleted unit or supplier go with it (they must not become group-level)."""
        for o in self.repo.list(Observation, **{field: value}):
            self._delete(Observation, o.id)

    @staticmethod
    def observation_level(o: Observation) -> str:
        return "supplier" if o.supplier_id else "unit" if o.business_unit_id else "group"

    def evidence_categories(self) -> List[str]:
        """Every category used by observations, benchmarks or risks (for pick lists)."""
        cats = {o.category for o in self.repo.list(Observation)} | {b.category for b in self.repo.list(Benchmark)}
        for r in self.repo.list(Risk):
            cats.update(r.evidence_categories)
        return sorted(cats, key=str.lower)

    # -- matching -----------------------------------------------------------------------------

    @staticmethod
    def _categories(risk: Risk) -> set:
        cats = {c.strip().lower() for c in risk.evidence_categories if c and c.strip()}
        if risk.category:
            cats.add(risk.category.strip().lower())
        return cats

    def _matches(self, risk: Risk, observations: Sequence[Observation], units: Dict[str, BusinessUnit],
                 suppliers: Dict[str, Supplier]) -> List[Observation]:
        cats = self._categories(risk)
        below = set(self._descendant_ids(risk.business_unit_id, list(units.values())))
        top_level = not (units.get(risk.business_unit_id) and units[risk.business_unit_id].parent_id)
        chain = set(self._chain(risk.supplier_ids, suppliers)) if risk.supplier_ids else set()
        out = []
        for o in observations:
            if o.risk_id:
                if o.risk_id == risk.id:
                    out.append(o)
                continue
            if o.category.lower() not in cats:
                continue
            if o.supplier_id:
                hit = o.supplier_id in chain
            elif o.business_unit_id:
                hit = o.business_unit_id in below
            else:
                hit = top_level
            if hit:
                out.append(o)
        return out

    # -- calibration --------------------------------------------------------------------------

    @staticmethod
    def _before_data(risk: Risk, field: str) -> Dict[str, Any]:
        """
        The estimate a calibration starts from: the one from before the data was used, while the figure that a
        calibration stored still stands (otherwise the same events would count again each time); else the
        estimate itself.
        """
        spec: Dict[str, Any] = getattr(risk, field)
        kept = ((risk.calibration_review or {}).get("priors") or {}).get(field)
        return kept["prior"] if kept and cal.same_spec(kept.get("applied"), spec) else spec

    def calibrate_risk(self, risk_id: str, expert_years: float = 2.0, expert_events: float = 5.0,
                       since: Optional[str] = None, today: Optional[date] = None) -> Dict[str, Any]:
        """What the evidence says about the risk's frequency and loss, and the suggested specs."""
        risk = self.get_risk(risk_id)
        if expert_years <= 0 or expert_events <= 0:
            raise ValidationError("The expert's weight must be positive.")
        today = today or date.today()
        observations = self.repo.list(Observation)
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        suppliers = {s.id: s for s in self.repo.list(Supplier)}
        matched = self._matches(risk, observations, units, suppliers)
        cats = self._categories(risk)
        start: Optional[str]
        starts_with_event = False
        if since:
            self._date(since, "since")
            start = since[:10]
        else:
            # recording started with the first entry in the sources these events come from
            # (an incident log kept since 2025 also says when nothing happened)
            relevant = [o for o in observations if o.category.lower() in cats] + matched
            sources = {o.source for o in relevant if o.source}
            dates = [o.date for o in relevant] + [o.date for o in observations if o.source in sources]
            start = min(dates) if dates else None
            # when that first entry is one of the risk's own events, it is what started the clock: counting
            # it would put an event at the very start of every window and overstate the rate (n / T with the
            # first event at T's start). It only says when recording began.
            starts_with_event = start is not None and any(o.date == start for o in matched)
        in_window = [o for o in matched if start is None or o.date >= start]
        years = cal.years_between(start, today.isoformat()) if start else 0.0
        events = sum(o.count for o in in_window)
        not_counted = sum(o.count for o in in_window if o.date == start) if starts_with_event else 0
        events -= not_counted
        benchmarks = [b for b in self.repo.list(Benchmark) if b.category.lower() in cats]

        freq_field = "residual_frequency" if risk.residual_frequency else "frequency"
        impact_field = "residual_impact" if risk.residual_impact else "impact"
        frequency = cal.calibrate_frequency(
            self._before_data(risk, freq_field), events, years,
            [(b.events_per_year, b.weight) for b in benchmarks if b.events_per_year is not None], expert_years,
            current=getattr(risk, freq_field))
        outage = self._outage_backtest(risk, in_window, expert_events)
        losses: List[float] = []
        pooled_rows = pooled_events = no_hours = below_model = 0
        for o in in_window:
            if o.loss is not None and o.count > 1:
                # a row with several events gives their total only: n copies of the average would hide how
                # much the events differ (the spread and the tail), so it counts for the rate, not the loss
                pooled_rows += 1
                pooled_events += o.count
                continue
            if o.loss is not None and o.count > 0:
                own = o.loss / o.count
                if outage:
                    # the observed loss includes the outage's cost: what is left of it is the ordinary loss.
                    # Without the outage's length that cannot be told apart, so it is left out.
                    if o.outage_hours is None:
                        no_hours += 1
                        continue
                    own -= outage["cost_at"](o.outage_hours)
                    if own <= 0:
                        below_model += 1
                        continue
                losses.append(own)
        if outage:
            outage.pop("cost_at")
        impact = cal.calibrate_impact(
            self._before_data(risk, impact_field), losses,
            [(b.loss_p10, b.loss_p90, b.weight) for b in benchmarks
             if b.loss_p10 is not None and b.loss_p90 is not None], expert_events,
            current=getattr(risk, impact_field))
        review = risk.calibration_review or {}
        prior_note = None
        if review.get("decision") == "applied" and "priors" not in review:
            prior_note = (f"This estimate was calibrated on {review.get('date')} by an earlier version, which did not "
                          "keep the estimate from before the data: the events used then count again now. Enter the "
                          "original estimate (it is in the audit log) before calibrating.")
        # the tail of the loss per event, when there are enough losses: the body is the calibrated lognormal
        tail = cal.fit_tail(impact["suggested"] if impact else getattr(risk, impact_field), losses,
                            self.tail_min_exceedances)
        has_evidence = bool(in_window or benchmarks or years)
        return {
            "risk": {"id": risk.id, "name": risk.name, "category": risk.category,
                     "evidence_categories": sorted(cats)},
            "since": start, "years": round(years, 2), "has_evidence": has_evidence,
            # the window was read from the data, not stated: say when recording began (since) for a sound rate
            "since_inferred": not since and start is not None,
            "not_counted_at_start": not_counted,
            "window_note": (f"Recording is taken to start with the first entry, on {start}: the "
                            f"{not_counted} event(s) of that day only mark the start and are not counted. "
                            "State when recording began (since) for a sound rate.") if not_counted else
                           ("Recording is taken to start with the first entry. State when it began (since) "
                            "if it was earlier.") if not since and start else None,
            # a method derives the estimates from its inputs, so a calibrated estimate would be lost
            "apply_blocked": (
                "This risk has events, so its estimates follow from them. Use the suggestion to change the "
                "events." if risk.events else None) if (risk.method or QUANTITATIVE) == QUANTITATIVE else
            "This risk is assessed with a method, so its estimates follow from the method's inputs. Use the "
            "suggestion to change the inputs, or change the method to 'quantitative' first.",
            "frequency_field": freq_field, "frequency": frequency,
            "impact_field": impact_field, "impact": impact, "tail": tail, "outage": outage,
            "prior_note": prior_note,
            "impact_note": None if impact else "The loss is not a lognormal range (low P10 / high P90): "
                                               "compare it with the observed losses by hand.",
            "left_out_note": " ".join(x for x in (
                f"{no_hours} loss(es) without outage hours are left out of the loss per event: enter 0 hours for an "
                "event that took nothing down, so its loss counts." if no_hours else "",
                f"{below_model} loss(es) are smaller than the model's cost of the outage alone and are left out, "
                "which makes the suggested loss too high: check the cost per hour." if below_model else "") if x)
            or None,
            "pooled_note": (f"{pooled_rows} row(s) with {pooled_events} events give only a total loss: they count "
                            "for the rate but not for the loss per event, whose spread they cannot show. Record "
                            "events one per row to use their losses.") if pooled_rows else None,
            "observations": [{"id": o.id, "date": o.date, "category": o.category, "count": o.count, "loss": o.loss,
                              "level": self.observation_level(o), "source": o.source} for o in in_window],
            "benchmarks": [{"id": b.id, "name": b.name, "source": b.source, "year": b.year,
                            "events_per_year": b.events_per_year, "loss_p10": b.loss_p10, "loss_p90": b.loss_p90,
                            "weight": b.weight} for b in benchmarks],
            "settings": {"expert_years": expert_years, "expert_events": expert_events},
        }

    def _outage_backtest(self, risk: Risk, observations: Sequence[Observation],
                         expert_events: float) -> Optional[Dict[str, Any]]:
        """
        For a risk whose events take services down: the outage duration calibrated from the observed
        outages' hours, and a backtest of each observed outage: what the model says an outage of exactly
        that length costs (the mean ordinary loss plus every service's and customer's cost for those hours)
        against what it cost, and the penalties it predicts against those paid. None without outage hours.
        """
        field = "residual_outage_hours" if risk.residual_outage_hours else "outage_hours"
        spec = getattr(risk, field)
        if not spec:
            return None
        from ..domain.consequences import Severity
        residual = field == "residual_outage_hours" or bool(risk.residual_impact)
        sev = Severity.from_risk(self.engine_risk(risk), residual)
        terms = sev.terms
        ordinary = sev.impact_mean()

        def cost_at(hours: float) -> float:
            return sev.expected_at(hours)

        def penalties_at(hours: float) -> float:
            return sev.expected_at(hours, "customer")

        rows, durations = [], []
        pooled = 0
        known = [o for o in observations if o.outage_hours is not None and o.count > 0]
        with_outage = sum(o.count for o in known if (o.outage_hours or 0) > 0)
        events = sum(o.count for o in known)
        for o in observations:
            if not o.outage_hours or o.count <= 0:   # not known, or nothing was down
                continue
            if o.count == 1:
                durations.append(o.outage_hours)
            else:   # as for the loss: a row with several outages gives an average, which hides their spread
                pooled += 1
            row: Dict[str, Any] = {"id": o.id, "date": o.date, "count": o.count, "hours": o.outage_hours,
                                   "predicted": ordinary + cost_at(o.outage_hours),
                                   "predicted_penalties": penalties_at(o.outage_hours),
                                   "observed": o.loss / o.count if o.loss is not None else None,
                                   "penalties_paid": (o.penalties_paid / o.count
                                                      if o.penalties_paid is not None else None)}
            row["ratio"] = (row["predicted"] / row["observed"]) if row["observed"] else None
            rows.append(row)
        with_loss = [r for r in rows if r["observed"] is not None]
        predicted = sum(r["predicted"] * r["count"] for r in with_loss)
        observed = sum(r["observed"] * r["count"] for r in with_loss)
        with_pen = [r for r in rows if r["penalties_paid"] is not None]
        ratio = predicted / observed if observed > 0 else None
        note = None
        if ratio is not None and len(with_loss) >= 3 and not 0.5 <= ratio <= 2:
            note = (f"The model puts the observed outages at {ratio:.1f} times what they cost. Check the cost "
                    "per hour of the services, the customers' penalties and the ordinary loss of the risk.")
        calibrated = cal.calibrate_impact(self._before_data(risk, field), durations, [], expert_events,
                                          current=spec) if durations else None
        share: Dict[str, Any] = {"current": risk.outage_share if risk.outage_share is not None else 1.0, "events": events,
                 "with_outage": with_outage, "observed": with_outage / events if events else None}
        return {
            "field": field, "current": spec, "duration": calibrated, "share": share,
            "share_note": (f"{with_outage} of the {events} events with known hours took services down "
                           f"({with_outage / events:.0%}), against {share['current']:.0%} in the estimate "
                           "(outage_share).") if events >= 5 and abs(with_outage / events - share["current"]) > 0.2
            else None,
            "pooled_note": (f"{pooled} row(s) with several outages give only their average length: they do not count "
                            "for the duration. Record outages one per row.") if pooled else None,
            "duration_note": None if calibrated or not durations else
            "The outage duration is not a lognormal range (low P10 / high P90): compare it with the observed "
            "hours by hand.",
            "ordinary_mean": ordinary, "terms": len(terms), "outages": rows,
            "backtest": {"count": len(with_loss), "predicted": predicted, "observed": observed, "ratio": ratio,
                         "predicted_penalties": sum(r["predicted_penalties"] * r["count"] for r in with_pen),
                         "penalties_paid": sum(r["penalties_paid"] * r["count"] for r in with_pen),
                         "penalties_count": len(with_pen), "note": note},
            "loss_note": "The observed losses include the outage's cost: the loss per event is calibrated on "
                         "what is left after the modelled cost of the observed hours, and only from outages "
                         "with their hours.",
            "cost_at": cost_at,
        }

    def calibration_overview(self, expert_years: float = 2.0, expert_events: float = 5.0) -> List[Dict[str, Any]]:
        """One row per risk that has evidence: estimate, what the data says and the suggestion."""
        rows = []
        for risk in sorted(self.repo.list(Risk), key=lambda r: r.name):
            c = self.calibrate_risk(risk.id, expert_years, expert_events)
            if not c["has_evidence"]:
                continue
            f, i = c["frequency"], c["impact"]
            rows.append({"id": risk.id, "name": risk.name, "events": f["events"], "years": c["years"],
                         "benchmarks": len(c["benchmarks"]), "current_rate": f["current_rate"],
                         "observed_rate": f["observed_rate"], "calibrated_rate": f["calibrated_rate"],
                         "rate_change": f["change"], "impact_change": i["change_median"] if i else None,
                         "observed_losses": i["observed"]["count"] if i else 0})
        return rows

    def apply_calibration(self, risk_id: str, frequency: bool = True, impact: bool = True,
                          expert_years: float = 2.0, expert_events: float = 5.0, uncertain: bool = False,
                          tail: bool = False, reason: Optional[str] = None, outage: bool = False) -> Risk:
        """
        Replaces the risk's (residual) frequency and/or loss with the suggestion; recorded with its basis
        and the reason given (or the reason of the context). tail: the loss becomes the spliced one
        (calibrated lognormal body, GPD tail) instead. outage: the outage duration becomes the one
        calibrated from the observed outages' hours. The decision is kept with the risk
        (calibration_review), so it leaves the review list until new events are recorded.
        """
        reason = (reason or "").strip() or self.reason
        c = self.calibrate_risk(risk_id, expert_years, expert_events)
        if c["apply_blocked"]:
            raise ValidationError(c["apply_blocked"])
        changes: Dict[str, Any] = {}
        if frequency:
            # uncertain: keep the remaining uncertainty about the rate (a negative binomial)
            suggested = c["frequency"].get("suggested_uncertain") if uncertain else None
            changes[c["frequency_field"]] = suggested or c["frequency"]["suggested"]
        if tail:
            t = c["tail"]
            if t.get("exceedances", self.tail_min_exceedances) < self.tail_min_exceedances:
                raise ValidationError(f"The fitted tail rests on {t['exceedances']} losses above the threshold, and "
                                      f"{self.tail_min_exceedances} are needed to use it.")
            if not t.get("suggested"):
                raise ValidationError("There is no fitted tail to apply: it needs at least "
                                      f"{c['tail']['min_losses']} observed losses and a finite average.")
            changes[c["impact_field"]] = c["tail"]["suggested"]
        elif impact and c["impact"]:
            changes[c["impact_field"]] = c["impact"]["suggested"]
        if outage:
            o = c["outage"]
            if not (o and o["duration"]):
                raise ValidationError("There is no calibrated outage duration to apply: it needs observed outages "
                                      "with their hours and a duration given as a lognormal range.")
            changes[o["field"]] = o["duration"]["suggested"]
        if not changes:
            raise ValidationError("Nothing to apply.")
        risk = self.get_risk(risk_id)
        record = self._review_record("applied", reason, c)
        kept = {f: v for f, v in self._priors(risk).items() if f not in changes}
        record["priors"] = {**kept, **{f: {"prior": self._before_data(risk, f), "applied": (
            risk_model.normalise_frequency(spec) or spec) if f.endswith("frequency") else spec}
            for f, spec in changes.items()}}
        if tail:       # what the tail rests on, for as long as it is in use (see Soundness)
            u = c["tail"]["tail_uncertainty"]
            record["priors"][c["impact_field"]]["tail"] = {
                k: u[k] for k in ("n_exceedances", "min_exceedances", "p99_low", "p99_high", "ci_level")}
        changes["calibration_review"] = record
        f = c["frequency"]
        basis = (f"calibrated from {f['events']} observed events over {c['years']:g} years and "
                 f"{len(c['benchmarks'])} benchmarks (expert weight {f['weights']['expert_years']:g} years / "
                 f"{expert_events:g} events)")
        if c["not_counted_at_start"]:
            basis += (f"; {c['not_counted_at_start']} event(s) on {c['since']} only mark when recording began "
                      "and are not counted")
        if outage:
            basis += f"; outage duration from {c['outage']['duration']['observed']['count']} observed outages"
        if tail:
            t = c["tail"]
            basis += (f"; loss tail: GPD xi {t['xi']:.2f} over {t['threshold']:,.0f} fitted to the largest "
                      f"{t['exceedances']} of {t['count']} observed losses")
        with self.context(reason=f"{reason} - {basis}" if reason else basis):
            return self.update_risk(risk_id, **changes)

    # -- the review list: where the data disagrees with the estimate ------------------------------

    @staticmethod
    def _priors(risk: Risk) -> Dict[str, Any]:
        """The estimates from before the data that still stand behind the risk's figures, by field."""
        kept = (risk.calibration_review or {}).get("priors") or {}
        return {f: v for f, v in kept.items() if cal.same_spec(v.get("applied"), getattr(risk, f, None))}

    def _review_record(self, decision: str, reason: Optional[str], c: Dict[str, Any]) -> Dict[str, Any]:
        f = c["frequency"]
        return {"decision": decision, "reason": reason or None, "date": date.today().isoformat(),
                "by": self.actor, "events": f["events"],
                "last_event": max((o["date"] for o in c["observations"]), default=None),
                "current_rate": round(f["current_rate"], 6), "interval": [round(x, 6) for x in f["interval"]]}

    def calibration_check(self, risk_id: str, expert_years: float = 2.0, expert_events: float = 5.0,
                          today: Optional[date] = None, _calibration: Optional[Dict[str, Any]] = None
                          ) -> Dict[str, Any]:
        """
        Whether the risk's observed events disagree with its estimate (domain/calibration.disagreement),
        with the calibrated value and its interval. `needs_review`: it disagrees and no decision has been
        made since the last event was recorded. Only reads.

        status: no_data (no events of our own over a period), fits, disagrees (to review) or kept (it
        disagrees, but a decision was made within a year, and neither new events nor the years without any
        have changed what the data says; otherwise `reopened` says why it is back).
        """
        risk = self.get_risk(risk_id)
        c = _calibration or self.calibrate_risk(risk_id, expert_years, expert_events, today=today)
        f = c["frequency"]
        reasons = cal.disagreement(f, c["tail"]) if c["years"] > 0 else []
        backtest = (c.get("outage") or {}).get("backtest") or {}
        if c["years"] > 0 and backtest.get("note"):
            reasons.append({"kind": "outage_cost", "text": backtest["note"]})
        last_event = max((o["date"] for o in c["observations"]), default=None)
        review = risk.calibration_review
        new_events = review is not None and (
            f["events"] > int(review.get("events") or 0)
            or (last_event or "") > (review.get("last_event") or ""))
        # years without events are evidence too: a decision is looked at again after a year, or when what the
        # data says has moved outside the interval it was made on
        reopened = None
        if review and not new_events:
            then = review.get("interval") or []
            if review.get("date") and ((today or date.today()) - date.fromisoformat(review["date"][:10])).days \
                    > REVIEW_AGAIN_DAYS:
                reopened = f"The decision is from {review['date'][:10]}, more than a year ago."
            elif len(then) == 2 and not then[0] <= f["calibrated_rate"] <= then[1]:
                reopened = "The calibrated frequency has moved outside the interval the decision was made on."
        if not c["years"]:
            status = "no_data"
        elif not reasons:
            status = "fits"
        elif review and not new_events and not reopened:
            status = "kept"
        else:
            status = "disagrees"
        # incidents recorded elsewhere for this risk: calibration counts the observations
        since = c["since"] or ""
        register = sum(1 for i in self.repo.list(Incident) if i.risk_id == risk.id and i.detected_at[:10] >= since)
        logged = sum(1 for e in self.repo.list(RiskEvent)
                     if e.risk_id == risk.id and e.event_type == "INCIDENT" and e.date[:10] >= since)
        note = None
        if register or logged:
            note = (f"Since {since or 'the start'} the incident register has {register} and the risk events "
                    f"{logged} incident(s) for this risk. Calibration counts only the observations "
                    f"({f['events']}): an incident that is not also recorded as an observation is not counted.")
        impact = c["impact"]
        return {
            "risk_id": risk.id, "risk": risk.name, "business_unit_id": risk.business_unit_id,
            "owner_id": risk.owner_id, "status": status, "needs_review": status == "disagrees",
            "reasons": reasons, "since": c["since"], "years": c["years"], "events": f["events"],
            "last_event": last_event, "frequency_field": c["frequency_field"],
            "current_rate": f["current_rate"], "observed_rate": f["observed_rate"],
            "calibrated_rate": f["calibrated_rate"], "interval": f["interval"],
            "suggested_frequency": f["suggested"],
            "impact_field": c["impact_field"],
            "suggested_impact": impact["suggested"] if impact else None,
            "current_impact": impact["current"] if impact else None,
            "tail_verdict": c["tail"].get("verdict"),
            # risks that take services down: the observed outages against what the model says they cost
            "outage": {"field": c["outage"]["field"], "backtest": c["outage"]["backtest"],
                       "current_duration": c["outage"]["current"],
                       "suggested_duration": (c["outage"]["duration"] or {}).get("suggested")}
            if c.get("outage") else None,
            "apply_blocked": c["apply_blocked"], "window_note": c["window_note"], "incidents_note": note,
            "review": review, "new_events_since_review": bool(new_events), "reopened": reopened,
            "settings": c["settings"],
        }

    def calibration_reviews(self, expert_years: float = 2.0, expert_events: float = 5.0,
                            include_kept: bool = False, today: Optional[date] = None) -> List[Dict[str, Any]]:
        """
        The risks whose observed events disagree with their estimate and that wait for a decision (with
        include_kept also those kept or applied since their last event), the largest gap first.
        """
        rows = []
        for risk in self.repo.list(Risk):
            check = self.calibration_check(risk.id, expert_years, expert_events, today)
            if check["needs_review"] or (include_kept and check["status"] == "kept"):
                rows.append(check)

        def gap(r: Dict[str, Any]) -> float:
            """How many times the estimate is beyond the nearer end of the interval."""
            low, high = r["interval"]
            rate = r["current_rate"]
            if rate > high > 0:
                return rate / high
            if rate < low:
                return low / rate if rate > 0 else math.inf
            return 1.0
        rows.sort(key=lambda r: (not r["needs_review"], -gap(r), r["risk"].lower()))
        return rows

    def keep_estimate(self, risk_id: str, reason: str, expert_years: float = 2.0,
                      expert_events: float = 5.0) -> Risk:
        """
        Seen, kept: the estimate stays as it is, for the reason given (required, in the audit log). The
        risk leaves the review list until new events are recorded for it. Nothing else changes.
        """
        reason = (reason or "").strip()
        if not reason:
            raise ValidationError("Give a reason for keeping the estimate: it is recorded in the audit log.")
        c = self.calibrate_risk(risk_id, expert_years, expert_events)
        record = self._review_record("kept", reason, c)
        risk = self.get_risk(risk_id)
        if "priors" in (risk.calibration_review or {}):
            record["priors"] = self._priors(risk)
        with self.context(reason=f"Estimate kept against the calibration: {reason}"):
            return self._update(Risk, risk_id, {"calibration_review": record})


EVIDENCE_WRITE_METHODS = ("create_observation", "update_observation", "delete_observation", "create_benchmark",
                          "update_benchmark", "delete_benchmark", "apply_calibration", "keep_estimate")
