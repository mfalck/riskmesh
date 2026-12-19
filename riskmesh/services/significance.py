"""
NIS2 significance: how often a single incident is big enough to be significant.

NIS2 art. 23(3) calls an incident significant when it causes (or can cause)
severe disruption or financial loss; for several digital providers
Implementing Regulation (EU) 2024/2690 adds thresholds such as a direct loss
above EUR 500,000 (or 5% of turnover). That is about ONE event, not a year,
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
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

import numpy as np

from ..domain.consequences import Severity, term_value
from ..domain.models import Control, Risk
from ..domain.risk_model import sample_impact
from .core import ServiceCore

SAMPLES = 20_000


def _seed(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "little")


def sampled_events(risk: Dict[str, Any], residual: bool, n: int = SAMPLES):
    """(loss, outage hours) of n sampled events of one risk, repeatable (a fixed seed per risk)."""
    rng = np.random.default_rng(_seed("significance:" + str(risk.get("id"))))
    sev = Severity.from_risk(risk, residual)
    x = sample_impact(sev.impact, n, rng) if sev.impact else np.zeros(n)
    duration = (residual and risk.get("residual_outage_hours")) or risk.get("outage_hours")
    d = np.maximum(sample_impact(duration, n, rng), 0.0) if duration else np.zeros(n)
    if duration and sev.share < 1:   # only that share of the events takes anything down
        d = np.where(rng.random(n) < sev.share, d, 0.0)
    return x + sum((term_value(t, d) for t in sev.terms), np.zeros(n)), d


def significant_share(risk: Dict[str, Any], residual: bool, loss: Optional[float], hours: Optional[float],
                      n: int = SAMPLES) -> float:
    """The share of one risk's events that are significant (loss above `loss` or outage above `hours`)."""
    total, d = sampled_events(risk, residual, n)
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


@dataclass
class DoraThresholds:
    """
    The criteria of a major ICT-related incident that RiskMesh can model (DORA art. 18 and Delegated
    Regulation (EU) 2024/1772, as we read them; confirm them legally): an incident is major when it affects
    critical services and meets the thresholds of at least two other criteria. Of those, three are modelled:
    the clients affected (a share of all customers), the duration (or a downtime of a critical service) and
    the economic impact (in the currency of the figures, ~EUR 100,000 by default). Data losses, reputational
    impact and geographical spread are not modelled, so an incident can be major for those reasons too.
    """
    economic_loss: float = 750_000
    client_share: float = 0.10
    hours: float = 24.0
    critical_downtime_hours: float = 2.0
    minimum_criteria: int = 2


class Significance(ServiceCore):
    """Mixin for RiskService (uses engine_risks and the configured thresholds)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def _graph(self) -> Dict[str, Any]: ...
        def _services_disrupted(self, risk: Risk, g: Dict[str, Any]) -> Set[str]: ...

    dora_thresholds: DoraThresholds = DoraThresholds()

    def response_times(self, tolerance: float = 0.25) -> List[Dict[str, Any]]:
        """
        FAIR-CAM's detection and response: per risk with an outage, the implemented controls that say how soon
        they detect an incident and how soon it is contained and restored once detected. When both work (each
        1 - its failure rate, the response depending on the detection), an outage lasts at most the fastest
        detection plus the fastest response; otherwise as long as before controls. That gives the outage hours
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
            works = (1.0 - (d_ctl.failure_rate or 0.0)) * (1.0 - (r_ctl.failure_rate or 0.0))
            rng = np.random.default_rng(_seed("response:" + rid))
            sev = Severity.from_risk(r, False)
            d = np.maximum(sample_impact(r["outage_hours"], SAMPLES, rng), 0.0)
            if sev.share < 1:
                d = np.where(rng.random(SAMPLES) < sev.share, d, 0.0)
            ok = rng.random(SAMPLES) < works
            capped = np.where(ok, np.minimum(d, limit), d)
            cost = sum((term_value(t, d) for t in sev.terms), np.zeros(SAMPLES))
            cost_capped = sum((term_value(t, capped) for t in sev.terms), np.zeros(SAMPLES))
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

    def dora_major_incidents(self, residual: bool = True,
                             thresholds: Optional[DoraThresholds] = None) -> Dict[str, Any]:
        """
        DORA: how often a single incident of each risk would be a major ICT-related incident, by the criteria
        that can be modelled (see DoraThresholds). Per event: the services it takes down (and so the customers
        and whether a service is critical) come from the risk's links; its loss and outage hours are sampled.
        A working aid, not a classification: that is made on the facts of the incident.
        """
        t = thresholds or self.dora_thresholds
        g = self._graph()
        all_customers = len(g["customers"])
        by_id = {r.id: r for r in self.repo.list(Risk)}
        risks = self.engine_risks(list(by_id.values()))
        rows, p_none, expected_total = [], 1.0, 0.0
        for rid, r in risks.items():
            hit = self._services_disrupted(by_id[rid], g)
            critical = sorted(g["services"][s].name for s in hit if g["services"][s].criticality == "CRITICAL")
            customers = {c for s in hit for c in g["customers_of"].get(s, ())}
            # a service that supports a customer's critical or important function counts as critical too
            critical += sorted(g["services"][s].name for s in hit if g["services"][s].criticality != "CRITICAL"
                               and any(g["customers"][c].critical_function for c in g["customers_of"].get(s, ())))
            if not critical:
                continue   # the primary criterion: no critical service affected, never major
            total, d = sampled_events(r, residual)
            down = d > 0
            met = np.zeros(SAMPLES, dtype=int)
            client_share = len(customers) / all_customers if all_customers else 0.0
            if client_share > t.client_share:
                met += down
            met += (d > t.hours) | (d > t.critical_downtime_hours)
            met += total > t.economic_loss
            major = down & (met >= t.minimum_criteria)
            share = float(major.mean())
            freq = (residual and r.get("residual_frequency")) or r["frequency"]
            expected, p_any = per_year(freq, share)
            expected_total += expected
            p_none *= 1.0 - p_any
            rows.append({"id": rid, "name": r["name"], "critical_services": critical,
                         "client_share": client_share, "share_of_events": share,
                         "expected_per_year": expected, "prob_at_least_one": p_any})
        rows.sort(key=lambda x: x["expected_per_year"], reverse=True)
        return {
            "thresholds": {"economic_loss": t.economic_loss, "client_share": t.client_share, "hours": t.hours,
                           "critical_downtime_hours": t.critical_downtime_hours,
                           "minimum_criteria": t.minimum_criteria},
            "residual": residual, "risks": rows,
            "total": {"expected_per_year": expected_total, "prob_at_least_one": 1.0 - p_none,
                      "once_in_years": (1.0 / expected_total) if expected_total > 0 else None},
            "not_modelled": ["data losses", "reputational impact", "geographical spread (two or more member states)"],
            "note": ("A major ICT-related incident (DORA art. 18, Delegated Regulation (EU) 2024/1772): it affects a "
                     "critical service and meets at least two other criteria. Only the clients affected, the duration "
                     "and the economic impact are modelled, so the figures are a lower bound. The thresholds are "
                     "our reading and are configurable ([dora]); have them confirmed legally."),
        }


    significant_loss: Optional[float] = None
    significant_outage_hours: Optional[float] = None

    def significance_report(self, residual: bool = True, loss: Optional[float] = None,
                            hours: Optional[float] = None) -> Dict[str, Any]:
        loss = self.significant_loss if loss is None else loss
        hours = self.significant_outage_hours if hours is None else hours
        risks = self.engine_risks(self.repo.list(Risk))
        rows = []
        p_none = 1.0
        expected_total = 0.0
        if loss is not None or hours is not None:
            for rid, r in risks.items():
                freq = (residual and r.get("residual_frequency")) or r["frequency"]
                share = significant_share(r, residual, loss, hours)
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
            "total": {"expected_per_year": expected_total, "prob_at_least_one": 1.0 - p_none,
                      "once_in_years": (1.0 / expected_total) if expected_total > 0 else None},
            "note": ("A single incident is counted as significant above the threshold; NIS2 art. 23(3) and, for "
                     "some providers, Implementing Regulation (EU) 2024/2690. Confirm the thresholds that apply."),
        }
