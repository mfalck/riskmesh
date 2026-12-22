"""A control that fails in some events leaves the whole loss in those: the tail is not thinned by the average."""

import numpy as np
import pytest

from riskmesh.domain import decisions as dec
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

LOSS = {"dist": "lognorm_p10_p90", "p10": 1e6, "p90": 20e6}


def world(q=0.2, **control):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    risk = svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.3}, impact=LOSS)
    c = svc.create_control(unit.id, "Backup", risk_ids=[risk.id], impact_reduction=0.9, failure_rate=q,
                           annual_cost=1_000, **control)
    return svc, unit, risk, c


def simulated(q=0.2, years=2_000_000):
    """Independent of RiskMesh: each event draws whether the backup works."""
    rng = np.random.default_rng(3)
    mu, sigma = np.log(np.sqrt(20) * 1e6), np.log(20) / (2 * 1.2815515655446004)
    n = rng.poisson(0.3, years)
    x = rng.lognormal(mu, sigma, n.sum()) * np.where(rng.random(n.sum()) < q, 1.0, 0.1)
    total = np.bincount(np.repeat(np.arange(years), n), weights=x, minlength=years)
    return total.mean(), np.quantile(total, 0.95), np.quantile(total, 0.99)


def test_the_tail_after_a_control_that_fails_in_a_fifth_of_the_events():
    mean, p95, p99 = simulated()
    svc, _, risk, c = world()
    valued = next(v for v in svc.control_values()["controls"] if v["id"] == c.id)
    assert valued["p99_with"] == pytest.approx(p99, rel=0.02)
    svc.implement_control(c.id)
    total = svc.simulation_report()["total"]
    assert total["mean"] == pytest.approx(mean, rel=0.01)
    assert total["p95"] == pytest.approx(p95, rel=0.02) and total["p99"] == pytest.approx(p99, rel=0.02)


def test_taking_it_out_gives_back_exactly_what_was_there():
    svc, unit, risk, c = world()
    other = svc.create_control(unit.id, "Playbook", risk_ids=[risk.id], impact_reduction=0.5, failure_rate=0.1)
    svc.implement_control(c.id)
    only_first = svc.get_risk(risk.id).residual_impact
    svc.implement_control(other.id)
    both = svc.get_risk(risk.id).residual_impact
    assert len(both["parts"]) == 4 and sum(p["weight"] for p in both["parts"]) == pytest.approx(1)
    svc.update_control(c.id, implementation_status="RETIRED")            # the first one out, not the last
    left = svc.get_risk(risk.id).residual_impact
    assert left == dec.change_loss(LOSS, 0.45, failure=0.1, control=other.id)
    svc.update_control(other.id, implementation_status="RETIRED")
    assert svc.get_risk(risk.id).residual_impact == LOSS
    assert len(only_first["parts"]) == 2 and svc.verify_audit()["ok"]


def test_a_control_that_never_fails_scales_the_loss_as_before():
    svc, _, risk, c = world(q=None)
    svc.implement_control(c.id)
    assert svc.get_risk(risk.id).residual_impact == {**LOSS, "p10": 1e5, "p90": 2e6}


def test_an_estimate_made_by_hand_is_undone_by_the_average():
    assert dec.change_loss({"dist": "fixed", "value": 60}, 0.4, remove=True, control="x")["value"] == pytest.approx(100)


def test_the_events_of_a_risk_and_a_risk_assessed_with_a_method():
    svc, unit, risk, c = world()
    svc.update_risk(risk.id, events=[
        {"name": "Encrypted", "frequency": {"type": "poisson", "rate": 0.2}, "impact": LOSS},
        {"name": "Leaked", "frequency": {"type": "poisson", "rate": 0.1}, "impact": {"dist": "fixed", "value": 1e6}}])
    before = svc.get_risk(risk.id)
    svc.update_control(c.id, event_ids=[before.events[0]["id"]])
    svc.implement_control(c.id)
    after = svc.get_risk(risk.id)
    assert [round(p["weight"], 6) for p in after.residual_impact["parts"]] == [0.16, 0.04, 0.1]
    assert after.events[1].get("residual_impact") in (None, {"dist": "fixed", "value": 1e6})
    svc.update_control(c.id, implementation_status="RETIRED")
    assert svc.get_risk(risk.id).events[0]["residual_impact"] == LOSS
    assert svc.simulation_report()["total"]["mean"] == pytest.approx(svc.simulation_report(residual=False)["total"]["mean"])
