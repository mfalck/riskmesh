"""The annual cap on a customer's penalties, in reports, decisions and insurance."""

import numpy as np
import pytest

from riskmesh.domain import analytic, risk_model
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def world(rate=4.0, cap=100_000.0, per_hour=10_000.0):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    service = svc.create_service(unit.id, "Hosting")
    svc.create_customer("Town", service_ids=[service.id], penalty_per_hour=per_hour, penalty_annual_cap=cap)
    risk = svc.create_risk(unit.id, "Outage", frequency={"type": "poisson", "rate": rate},
                           impact={"dist": "fixed", "value": 0.0}, service_ids=[service.id],
                           outage_hours={"dist": "fixed", "value": 10.0})
    return svc, unit, service, risk


def paid(rate, cap=100_000.0):
    """Each outage costs the whole cap: a year with any costs exactly it."""
    return cap * (1 - np.exp(-rate))


def test_reports_simulate_when_the_cap_can_be_reached():
    svc, *_ = world()
    engine, why, _ = svc.engine_for("reports", full=True)
    assert engine == "monte_carlo" and "annual cap on the penalties to Town" in why
    assert "left out" in svc.engine_for("reports", full=False)[1]
    assert svc.simulation_report(100_000, 1, engine=engine)["total"]["mean"] == pytest.approx(paid(4.0), rel=0.01)
    rare, *_ = world(rate=0.01)      # two outages in a year are too rare to matter
    assert rare.engine_for("reports", full=True)[0] == "analytic"


def test_a_control_is_not_worth_what_the_cap_would_have_taken_off():
    svc, unit, _, risk = world()
    svc.create_control(unit.id, "Second line", risk_ids=[risk.id], frequency_reduction=0.5, annual_cost=150_000)
    value, = svc.control_values()["controls"]
    assert value["benefit"] == pytest.approx(paid(4.0) - paid(2.0), rel=1e-3)      # it was 200,000
    assert value["p99_with"] == pytest.approx(100_000)
    svc.create_appetite("At most 5% above 150k", [{"loss": 150_000, "probability": 0.05}])
    plan = svc.investment_plan(500_000)
    assert plan["chosen"] == [] and plan["within_appetite_after"]
    assert plan["before"]["mean"] == pytest.approx(paid(4.0), rel=0.01)


def test_one_event_never_costs_more_than_the_cap_of_the_year():
    svc, _, service, _ = world()
    assert svc.stress_test(48, service_id=service.id)["penalties"] == 100_000


def test_the_insurer_never_pays_a_penalty_that_was_not_owed():
    svc, unit, _, risk = world(rate=2.0, cap=500_000.0, per_hour=50_000.0)
    svc.create_policy("Cover", [risk.id], deductible=200_000, premium=1)
    engine = svc.engine_risks(svc.list_risks())
    policies = svc.policy_specs([risk.id])
    result = risk_model.run_simulation(engine, {unit.id: unit.to_dict()}, 50_000, 5, True, policies=policies)
    gross, back = result.risk_losses[risk.id], result.recovered[risk.id]
    assert (back >= 0).all() and (back <= gross + 1e-6).all() and back.any()
    block = svc.simulation_report(50_000, 5, engine="monte_carlo")["insurance"]["total"]
    assert 0 <= block["net"]["mean"] <= block["gross"]["mean"]
    values = svc.insurance_values()
    assert values["net"]["mean"] >= 0 and values["policies"][0]["engine"] == "monte_carlo"
    svc.close_period("2026-11")
    fact = svc.period_facts("2026-11", "total")[0]
    assert 0 <= fact.eal_net <= fact.eal_residual


def test_what_the_cap_takes_off_is_exact():
    svc, _, _, risk = world()
    cap, = analytic.annual_caps(svc.engine_risks(svc.list_risks()))
    assert cap["reduction"] == pytest.approx(400_000 - paid(4.0), rel=1e-4)
    assert cap["chance"] == pytest.approx(1 - np.exp(-4) * 5, abs=1e-4)
