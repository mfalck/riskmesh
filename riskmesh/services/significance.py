"""
NIS2 significance: how often a single incident is big enough to be significant.

NIS2 art. 23(3) calls an incident significant when it causes (or can cause)
severe disruption or financial loss; for several digital providers
Implementing Regulation (EU) 2024/2690 adds thresholds such as a direct loss
above EUR 500,000 or 5% of turnover, whichever is lower. That is about ONE event, not a year,
so it is the loss per event that matters here, not annual percentiles.

Per risk: the share of its events whose loss exceeds the threshold (or whose
outage lasts longer than the hour threshold), times its expected number of
events per year, gives the expected significant incidents per year; and the
chance of at least one. Shares are estimated from 20,000 sampled events per
risk with a fixed seed, so the figures are repeatable. A working aid: whether
an incident is significant is decided on the facts, with the authority's
guidance.
"""

import hashlib
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

import numpy as np

from ..domain.consequences import Severity, losses_by_term
from ..domain.errors import ValidationError
from ..domain.models import Asset, Control, Risk
from ..domain.risk_model import sample_impact
from .control_assurance import credit
from .core import ServiceCore

SAMPLES = 20_000


def _seed(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "little")


def sampled_events(risk: Dict[str, Any], residual: bool, n: int = SAMPLES):
    """
    (loss, outage hours, u) of n sampled events of one risk, repeatable (a fixed seed per risk). u is the draw
    in [0, 1) that decides whether the event's failovers work (domain/consequences.py).
    """
    rng = np.random.default_rng(_seed("significance:" + str(risk.get("id"))))
    sev = Severity.from_risk(risk, residual)
    x = sample_impact(sev.impact, n, rng) if sev.impact else np.zeros(n)
    duration = (residual and risk.get("residual_outage_hours")) or risk.get("outage_hours")
    d = np.maximum(sample_impact(duration, n, rng), 0.0) if duration else np.zeros(n)
    if duration and sev.share < 1:   # only that share of the events takes anything down
        d = np.where(rng.random(n) < sev.share, d, 0.0)
    u = np.random.default_rng(_seed("failover:" + str(risk.get("id")))).random(n)
    return x + sum(losses_by_term(sev.terms, d, u).values(), np.zeros(n)), d, u


Outcomes = List[Tuple[float, float, Set[str], Dict[str, float]]]   # as RiskService._outage_outcomes gives them


def downtimes(outcomes: Outcomes, d: np.ndarray, u: np.ndarray) -> Dict[str, np.ndarray]:
    """
    Per service, how long each event has it down: the event's whole outage, or at most the time a failover that
    works takes. `d` and `u` are the events' outage hours and draws (sampled_events).
    """
    out: Dict[str, np.ndarray] = {}
    for lo, hi, hit, failover in outcomes:
        now = (u >= lo) & (u < hi)
        for sid in hit | set(failover):
            down = d if sid in hit else np.minimum(d, failover[sid])
            out[sid] = np.where(now, down, out.get(sid, np.zeros(len(d))))
    return out


def longest(down: Dict[str, np.ndarray], services: Any, n: int = SAMPLES) -> np.ndarray:
    """Per event, the longest downtime of any of these services (0: none of them is down)."""
    return np.max([down[s] for s in services if s in down] or [np.zeros(n)], axis=0)


def significant_share(risk: Dict[str, Any], residual: bool, loss: Optional[float], hours: Optional[float],
                      n: int = SAMPLES, outcomes: Optional[Outcomes] = None) -> float:
    """
    The share of one risk's events that are significant (loss above `loss` or outage above `hours`). With the
    risk's `outcomes`, an outage lasts as long as its services are down: only the failover when that works.
    """
    total, d, u = sampled_events(risk, residual, n)
    if outcomes and any(hit or failover for _, _, hit, failover in outcomes):
        down = downtimes(outcomes, d, u)
        d = longest(down, down, n)
    duration = (residual and risk.get("residual_outage_hours")) or risk.get("outage_hours")
    hit = np.zeros(n, dtype=bool)
    if loss is not None:
        hit |= total > loss
    if hours is not None and duration:
        hit |= d > hours
    return float(hit.mean())


def per_year(freq: Dict[str, Any], share: float):
    """(expected significant incidents per year, chance of at least one) for a frequency spec."""
    if freq["type"] == "bernoulli":
        p = float(freq["p"])
        return p * share, p * share
    m = float(freq["rate"]) * share
    if freq["type"] == "negbin":  # thinning a negative binomial keeps its shape
        k = float(freq["shape"])
        return m, 1.0 - (k / (k + m)) ** k
    return m, 1.0 - math.exp(-m)


# The economic threshold of a major incident by currency, when it is not configured: EUR 100,000 (Delegated
# Regulation (EU) 2024/1772 art. 9(6)), and about the same in DKK.
DORA_ECONOMIC_LOSS = {"EUR": 100_000.0, "DKK": 750_000.0}


@dataclass
class DoraThresholds:
    """
    The criteria of a major ICT-related incident that RiskMesh can model (DORA art. 18 and Delegated
    Regulation (EU) 2024/1772 art. 8 and 9; confirm them legally): an incident is major when it affects
    critical services and either meets the thresholds of at least two other criteria, or is a successful
    malicious unauthorised access that may lead to data losses (art. 8(1)(a), not modelled). Of the other
    criteria, three are modelled: the clients affected (more than client_share of those that use the affected
    service, art. 9(1)(a): an outage affects all of them), the duration (or a downtime of a service that
    supports a critical function, art. 9(3)) and the economic impact (art. 9(6)). The economic threshold is in the workspace's currency: None takes it from
    DORA_ECONOMIC_LOSS for that currency (for another currency it must be configured). Data losses,
    reputational impact and geographical spread are not modelled, so an incident can be major for those
    reasons too.
    """
    economic_loss: Optional[float] = None
    client_share: float = 0.10
    hours: float = 24.0
    critical_downtime_hours: float = 2.0
    minimum_criteria: int = 2


class Significance(ServiceCore):
    """Mixin for RiskService (uses engine_risks and the configured thresholds)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def _graph(self) -> Dict[str, Any]: ...
        def _outage_outcomes(self, risk: Risk, g: Dict[str, Any]) -> List[Tuple[float, float, Set[str],
                                                                                Dict[str, float]]]: ...
        @property
        def currency_code(self) -> str: ...

    dora_thresholds: DoraThresholds = DoraThresholds()
    dora_perspective: str = "entity"

    def response_times(self, tolerance: float = 0.25) -> List[Dict[str, Any]]:
        """
        FAIR-CAM's detection and response: per risk with an outage, the implemented controls that say how soon
        they detect an incident and how soon it is contained and restored once detected. Per event each control
        works or fails by its failure rate, on its own; an outage then lasts at most the fastest detection of the
        detecting controls that work plus the fastest response of the responding ones that work, and as long as
        before controls when no detector or no responder works (one that AssuranceMesh does not conclude to work
        always fails). So a fast control that often fails is backed by a
        slower one that does not. That gives the outage hours
        and their cost per event the controls imply, compared with the estimate after controls. Listed: every
        such risk, with a verdict when the estimate after controls is off by more than `tolerance`. Only reads.
        """
        controls = [c for c in self.repo.list(Control) if c.implementation_status == "IMPLEMENTED"
                    and (c.detection_hours is not None or c.response_hours is not None)]
        by_id = {r.id: r for r in self.repo.list(Risk)}
        risks = self.engine_risks([r for r in by_id.values() if r.outage_hours])
        out = []
        for rid, r in sorted(risks.items(), key=lambda x: x[1]["name"].lower()):
            acting = [c for c in controls if rid in c.risk_ids]
            detect = [c for c in acting if c.detection_hours is not None]
            respond = [c for c in acting if c.response_hours is not None]
            if not acting:
                continue
            row: Dict[str, Any] = {"risk_id": rid, "risk": r["name"], "controls": [
                {"id": c.id, "name": c.name, "detection_hours": c.detection_hours, "response_hours": c.response_hours,
                 "failure_rate": c.failure_rate} for c in acting]}
            if not detect or not respond:
                row.update(verdict="incomplete", limit_hours=None,
                           explanation="Both a time to detect and a time to respond are needed to limit an outage: "
                                       + ("no control says how soon it responds." if detect
                                          else "no control says how soon it detects."))
                out.append(row)
                continue
            d_ctl = min(detect, key=lambda c: c.detection_hours or 0.0)
            r_ctl = min(respond, key=lambda c: c.response_hours or 0.0)
            limit = float(d_ctl.detection_hours or 0.0) + float(r_ctl.response_hours or 0.0)
            rng = np.random.default_rng(_seed("response:" + rid))
            sev = Severity.from_risk(r, False)
            d = np.maximum(sample_impact(r["outage_hours"], SAMPLES, rng), 0.0)
            if sev.share < 1:
                d = np.where(rng.random(SAMPLES) < sev.share, d, 0.0)

            def fastest(group: List[Control], hours: str, rng: np.random.Generator = rng) -> np.ndarray:
                """Per event: the fastest time of the controls in the group that work (inf when none does)."""
                best: np.ndarray = np.full(SAMPLES, np.inf)
                for c in sorted(group, key=lambda c: c.id):
                    working = rng.random(SAMPLES) >= ((c.failure_rate or 0.0) if credit(c) else 1.0)
                    best = np.where(working, np.minimum(best, float(getattr(c, hours) or 0.0)), best)
                return best
            limits = fastest(detect, "detection_hours") + fastest(respond, "response_hours")
            ok = np.isfinite(limits)
            works = float(ok.mean())
            capped = np.where(ok, np.minimum(d, np.where(ok, limits, 0.0)), d)
            u = np.random.default_rng(_seed("failover:" + rid)).random(SAMPLES)
            cost = sum(losses_by_term(sev.terms, d, u).values(), np.zeros(SAMPLES))
            cost_capped = sum(losses_by_term(sev.terms, capped, u).values(), np.zeros(SAMPLES))
            stated = r.get("residual_outage_hours")
            stated_mean = None
            if stated:
                s = np.maximum(sample_impact(stated, SAMPLES, np.random.default_rng(_seed("stated:" + rid))), 0.0)
                stated_mean = float(np.where(rng.random(SAMPLES) < sev.share, s, 0.0).mean()) if sev.share < 1 \
                    else float(s.mean())
            implied = float(capped.mean())
            verdict = "agrees"
            if stated_mean is None:
                verdict = "no_estimate" if implied < 0.95 * float(d.mean()) else "agrees"
            elif implied > 0:
                ratio = stated_mean / implied
                if ratio < 1 / (1 + tolerance):
                    verdict = "lower"
                elif ratio > 1 + tolerance:
                    verdict = "higher"
            row.update(
                verdict=verdict, limit_hours=limit, works=works,
                limit_hours_typical=float(np.median(limits[ok])) if ok.any() else None,
                detected_by=d_ctl.name, responded_by=r_ctl.name,
                outage_hours_before=float(d.mean()), outage_hours_implied=implied,
                outage_hours_stated=stated_mean,
                outage_cost_before=float(cost.mean()), outage_cost_implied=float(cost_capped.mean()),
                explanation={
                    "agrees": "The outage hours after controls agree with the detection and response times.",
                    "no_estimate": "The controls shorten the outages, but the risk has no outage hours after "
                                   "controls: its figures after controls do not include it.",
                    "lower": "The outage hours after controls are shorter than the detection and response times "
                             "explain.",
                    "higher": "The outage hours after controls are longer than the detection and response times "
                              "imply: the times may be optimistic, or the estimate leaves them out.",
                }[verdict])
            out.append(row)
        return out

    def dora_major_incidents(self, residual: bool = True, thresholds: Optional[DoraThresholds] = None,
                             perspective: Optional[str] = None) -> Dict[str, Any]:
        """
        DORA: how often a single incident would be a major ICT-related incident, by the criteria that can be
        modelled (see DoraThresholds). A working aid, not a classification: that is made on the facts.

        perspective "entity": we are the financial entity; our customers are the clients, our losses the
        economic impact, and per risk that affects a critical service the share of its incidents that are
        major. A risk without outage hours cannot be assessed (the clients and the duration need them): it is
        listed as such, never counted as 0.

        perspective "provider": we are an ICT provider to financial entities (customers under DORA). Each of
        them classifies an incident with its own clients and costs; per customer this gives how often an
        incident takes its services down (each one it has to classify), how often longer than the duration
        threshold, and how often major by the duration and its own loss per outage hour when that is known.
        """
        perspective = perspective or self.dora_perspective
        if perspective not in ("entity", "provider"):
            raise ValidationError("perspective must be 'entity' or 'provider'.")
        t = thresholds or self.dora_thresholds
        economic = t.economic_loss if t.economic_loss is not None else DORA_ECONOMIC_LOSS.get(self.currency_code)
        g = self._graph()
        by_id = {r.id: r for r in self.repo.list(Risk)}
        risks = self.engine_risks(list(by_id.values()))
        out: Dict[str, Any] = {
            "perspective": perspective, "currency": self.currency_code,
            "thresholds": {"economic_loss": economic, "client_share": t.client_share, "hours": t.hours,
                           "critical_downtime_hours": t.critical_downtime_hours,
                           "minimum_criteria": t.minimum_criteria},
            "residual": residual,
            "not_modelled": ["data losses", "reputational impact", "geographical spread (two or more member states)",
                             "malicious unauthorised access to a critical service that may lead to data losses (it "
                             "makes an incident major by itself, art. 8(1)(a))",
                             "recurring incidents with the same root cause (two or more in 6 months count as one, "
                             "art. 8(2))"],
        }
        if economic is None:
            out["not_modelled"].insert(0, f"the economic impact (no threshold for {self.currency_code}: set "
                                          "[dora] economic_loss)")
        if perspective == "provider":
            out.update(self._dora_provider(risks, by_id, g, t, economic, residual))
            return out
        all_customers = len(g["customers"])
        rows: List[Dict[str, Any]] = []
        not_assessable: List[Dict[str, Any]] = []
        p_none, expected_total = 1.0, 0.0

        def affected(hit: Set[str]) -> Tuple[List[str], float]:
            """The critical services among these, and the share of the customers that use any of them."""
            critical = sorted(g["services"][s].name for s in hit if g["services"][s].criticality == "CRITICAL")
            # a service that supports a customer's critical or important function counts as critical too
            critical += sorted(g["services"][s].name for s in hit if g["services"][s].criticality != "CRITICAL"
                               and any(g["customers"][c].critical_function for c in g["customers_of"].get(s, ())))
            customers = {c for s in hit for c in g["customers_of"].get(s, ())}
            return critical, len(customers) / all_customers if all_customers else 0.0
        for rid, r in risks.items():
            # what is down, and how long, depends on whether the failovers work: a service that switches to a
            # backup is down for the failover
            found = self._outage_outcomes(by_id[rid], g)
            outcomes = [(lo, hi, *affected(hit | set(failover))) for lo, hi, hit, failover in found]
            outcomes = [o for o in outcomes if o[2]]
            if not outcomes:
                continue   # the primary criterion: no critical service affected, never major
            critical, client_share = outcomes[0][2], max(o[3] for o in outcomes)
            total, d, u = sampled_events(r, residual)
            econ = total > economic if economic is not None else np.zeros(SAMPLES, dtype=bool)
            if not ((residual and r.get("residual_outage_hours")) or r.get("outage_hours")):
                not_assessable.append({
                    "id": rid, "name": r["name"], "critical_services": critical, "client_share": client_share,
                    "economic_share": float(econ.mean()) if economic is not None else None,
                    "reason": "no outage hours: the clients affected and the duration cannot be assessed"})
                continue
            major = np.zeros(SAMPLES, dtype=bool)
            hours = downtimes(found, d, u)
            of_critical = longest(hours, [s for s in hours if g["services"][s].name in critical])
            of_any = longest(hours, hours)
            for lo, hi, _, clients in outcomes:
                down = (of_critical > 0) & (u >= lo) & (u < hi)
                met = ((of_any > t.hours) | (of_critical > t.critical_downtime_hours)).astype(int) + econ
                if clients > 0 and t.client_share < 1:   # all the clients of the service that is down
                    met = met + 1
                major |= down & (met >= t.minimum_criteria)
            share = float(major.mean())
            freq = (residual and r.get("residual_frequency")) or r["frequency"]
            expected, p_any = per_year(freq, share)
            expected_total += expected
            p_none *= 1.0 - p_any
            rows.append({"id": rid, "name": r["name"], "critical_services": critical,
                         "client_share": client_share, "share_of_events": share,
                         "expected_per_year": expected, "prob_at_least_one": p_any})
        rows.sort(key=lambda x: x["expected_per_year"], reverse=True)
        served = sorted(c.name for c in g["customers"].values() if "DORA" in c.regulations)
        out.update({
            "risks": rows, "not_assessable": not_assessable,
            "total": {"expected_per_year": expected_total, "prob_at_least_one": 1.0 - p_none,
                      "once_in_years": (1.0 / expected_total) if expected_total > 0 else None,
                      # risks left out because they cannot be assessed: with any, the total is a lower bound
                      "not_included": len(not_assessable)},
            "note": ("A major ICT-related incident (DORA art. 18, Delegated Regulation (EU) 2024/1772): it affects a "
                     "critical service and meets at least two other criteria. Three of the six criteria are "
                     "modelled (clients affected, duration, economic impact); an incident can also be major through "
                     "the others. Risks without outage hours are listed as not assessable, not counted as 0. The "
                     "thresholds are configurable ([dora]); have them confirmed legally. An outage affects all the "
                     "clients that use the service, so for a critical service with customers a downtime above "
                     f"{t.critical_downtime_hours:g} hours is enough"
                     + (f", and the limit of {t.hours:g} hours for other services decides nothing here: an incident "
                        "that hits no critical service is not major." if t.critical_downtime_hours <= t.hours else ".")
                     + (f" This is as if you were the financial entity. You serve {', '.join(served)}, which are under "
                        "DORA: as their ICT provider, use the provider's perspective." if served else "")),
        })
        return out

    def _dora_provider(self, risks: Dict[str, Dict[str, Any]], by_id: Dict[str, Risk], g: Dict[str, Any],
                       t: DoraThresholds, economic: Optional[float], residual: bool) -> Dict[str, Any]:
        """The provider's perspective of dora_major_incidents: per customer under DORA."""
        dora = [c for c in g["customers"].values() if "DORA" in c.regulations]
        outcomes = {rid: self._outage_outcomes(by_id[rid], g) for rid in risks}
        rows = []
        for c in sorted(dora, key=lambda c: c.name):
            limit = t.critical_downtime_hours if c.critical_function else t.hours
            sums = {"incidents": [0.0, 1.0], "long": [0.0, 1.0], "major": [0.0, 1.0]}
            own_loss = c.own_loss_per_outage_hour
            by_risk, unassessed = [], []
            for rid, r in risks.items():
                if not any((hit | set(failover)) & set(c.service_ids) for _, _, hit, failover in outcomes[rid]):
                    continue
                if not ((residual and r.get("residual_outage_hours")) or r.get("outage_hours")):
                    unassessed.append(r["name"])
                    continue
                _, d, u = sampled_events(r, residual)
                d = longest(downtimes(outcomes[rid], d, u), c.service_ids)   # how long the customer is down
                down = d > 0
                long = d > limit
                met = long.astype(int)
                if own_loss is not None and economic is not None:
                    met += own_loss * d > economic
                major = down & (met >= t.minimum_criteria) if c.critical_function else np.zeros(SAMPLES, bool)
                freq = (residual and r.get("residual_frequency")) or r["frequency"]
                row = {"name": r["name"]}
                for key, mask in (("incidents", down), ("long", long), ("major", major)):
                    e, p = per_year(freq, float(mask.mean()))
                    sums[key][0] += e
                    sums[key][1] *= 1.0 - p
                    row[key] = e
                by_risk.append(row)
            by_risk.sort(key=lambda x: x["incidents"], reverse=True)
            rows.append({
                "id": c.id, "name": c.name, "critical_function": c.critical_function,
                "duration_threshold_hours": limit, "own_loss_per_outage_hour": own_loss,
                **{f"{k}_per_year": v[0] for k, v in sums.items()},
                **{f"{k}_prob_at_least_one": 1.0 - v[1] for k, v in sums.items()},
                "major_assessable": bool(c.critical_function and own_loss is not None and economic is not None),
                "risks": by_risk, "not_assessable": unassessed})
        return {
            "customers": rows,
            "note": ("We are an ICT provider: each financial entity classifies an incident with its own clients and "
                     "costs. Per customer under DORA (regulations), 'incidents' is how often one of our incidents "
                     "takes its services down (each one it has to classify), 'long' how often longer than the "
                     "duration threshold (a critical function: the critical downtime), and 'major' how often it "
                     "also meets the economic threshold with the customer's own loss per outage hour; without that "
                     "figure, or for a customer without a critical function, major is not assessed. Risks without "
                     "outage hours are listed as not assessable. Have the thresholds confirmed legally."),
        }

    significant_loss: Optional[float] = None
    significant_outage_hours: Optional[float] = None

    def significance_report(self, residual: bool = True, loss: Optional[float] = None,
                            hours: Optional[float] = None) -> Dict[str, Any]:
        loss = self.significant_loss if loss is None else loss
        hours = self.significant_outage_hours if hours is None else hours
        stored = self.repo.list(Risk)
        physical = {a.id for a in self.repo.list(Asset) if (a.asset_type or "").lower() == "physical"}

        def ict(r: Risk) -> bool:
            """Whether the risk's incidents affect network and information systems (what NIS2 is about)."""
            return (r.category or "").lower() == "cyber" or bool(r.service_ids or r.supplier_ids or r.threat_ids) \
                or any(a not in physical for a in r.asset_ids)
        excluded = sorted(r.name for r in stored if not ict(r))
        amount_only = sorted(r.name for r in stored if ict(r)
                             and not ((residual and r.residual_outage_hours) or r.outage_hours))
        risks = self.engine_risks([r for r in stored if ict(r)])
        g = self._graph()
        by_id = {r.id: r for r in stored}
        rows = []
        p_none = 1.0
        expected_total = 0.0
        if loss is not None or hours is not None:
            for rid, r in risks.items():
                freq = (residual and r.get("residual_frequency")) or r["frequency"]
                share = significant_share(r, residual, loss, hours, outcomes=self._outage_outcomes(by_id[rid], g))
                expected, p_any = per_year(freq, share)
                expected_total += expected
                p_none *= 1.0 - p_any
                if expected > 0:
                    rows.append({"id": rid, "name": r["name"], "share_of_events": share,
                                 "expected_per_year": expected, "prob_at_least_one": p_any})
        rows.sort(key=lambda x: x["expected_per_year"], reverse=True)
        return {
            "threshold": {"loss": loss, "outage_hours": hours},
            "residual": residual,
            "risks": rows,
            "excluded": excluded,
            # without outage hours only the loss of these can make them significant, never the disruption
            "assessed_on_amount_only": amount_only,
            "not_modelled": ["successful, suspectedly malicious and unauthorised access that can cause severe "
                             "operational disruption (2024/2690 art. 3(1)(e))", "trade secrets taken out (b)",
                             "death or considerable damage to health (c, d)",
                             "recurring incidents: two or more in 6 months with the same apparent root cause that "
                             "together exceed the financial loss (art. 4)",
                             "the criteria of each kind of provider (art. 5-14)"],
            "total": {"expected_per_year": expected_total, "prob_at_least_one": 1.0 - p_none,
                      "once_in_years": (1.0 / expected_total) if expected_total > 0 else None},
            "note": ("A single incident is counted as significant above the threshold; NIS2 art. 23(3) and, for "
                     "some providers, Implementing Regulation (EU) 2024/2690. Only risks whose incidents affect "
                     "network and information systems count: cyber risks and risks linked to a service, a "
                     "supplier, a threat or a non-physical asset; the others are listed as excluded (link a risk "
                     "to what it takes down to include it). An outage counts for as long as a service is down: only "
                     "the failover, when it works. "
                     + (f"{len(amount_only)} risk(s) have no outage hours, so only their amount is assessed: "
                        f"{', '.join(amount_only)}. " if amount_only else "")
                     + "The regulation's financial threshold is EUR 500,000 or 5% of last year's turnover, whichever is "
                       "lower. Confirm the thresholds that apply."),
        }
