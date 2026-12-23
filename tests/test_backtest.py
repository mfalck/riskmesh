"""Backtesting a closed period's forecast against the incidents of the year after it."""

from datetime import date
from math import comb

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import backtest
from riskmesh.domain.errors import ConflictError
from riskmesh.domain.models import AnalysisRun, ReportingPeriod
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import _period_backtest
from riskmesh.services.demo import seed_demo

# -- the statistics ---------------------------------------------------------------------------------


def test_poisson_binomial_is_the_binomial_when_the_probabilities_are_equal():
    pmf = backtest.poisson_binomial([0.3] * 6)
    assert pmf == pytest.approx([comb(6, k) * 0.3 ** k * 0.7 ** (6 - k) for k in range(7)])
    assert sum(backtest.poisson_binomial([0.1, 0.5, 0.99, 0.0, 1.0])) == pytest.approx(1.0)
    assert backtest.poisson_binomial([]) == [1.0]


def test_a_count_near_the_expected_is_as_expected_and_far_from_it_is_not():
    probs = [0.1] * 100
    assert backtest.count_test(probs, 10)["verdict"] == "as_expected"
    high = backtest.count_test(probs, 22)
    assert high["verdict"] == "more_than_expected" and high["p_value"] < 0.05 and high["expected"] == pytest.approx(10)
    assert backtest.count_test(probs, 2)["verdict"] == "fewer_than_expected"
    assert not high["power_note"]
    assert backtest.count_test([0.1] * 8, 1)["power_note"]  # 0.8 expected: only large errors show


def test_the_90_percent_interval_holds_at_least_90_percent():
    pmf = backtest.poisson_binomial([0.2] * 50)
    low, high = backtest.interval(pmf, 0.90)
    assert sum(pmf[low:high + 1]) >= 0.90
    assert sum(pmf[:low]) <= 0.05 + 1e-12 and sum(pmf[high + 1:]) <= 0.05 + 1e-12
    assert backtest.interval([1.0], 0.90) == [0, 0]


def test_a_zero_percentile_is_exceeded_by_any_loss():
    rare = {"prob_any_loss": 0.02, "p90": 0.0, "p99": 50_000.0}
    assert backtest.exceedance_probability(rare, "p90", 0.90) == 0.02
    assert backtest.exceedance_probability(rare, "p99", 0.99) == pytest.approx(0.01)


def test_evaluate_counts_incidents_and_exceedances():
    forecasts = [{"id": "a", "name": "A", "prob_any_loss": 0.9, "mean": 10.0, "p90": 20.0, "p99": 40.0},
                 {"id": "b", "name": "B", "prob_any_loss": 0.05, "mean": 1.0, "p90": 0.0, "p99": 30.0}]
    out = backtest.evaluate(forecasts, {"a": {"events": 2, "loss": 25.0}, "b": {"events": 1, "loss": 35.0}})
    a, b = sorted(out["risks"], key=lambda r: r["id"])
    assert (a["over_p90"], a["over_p99"], b["over_p90"], b["over_p99"]) == (True, False, True, True)
    assert out["frequency"]["observed"] == 2 and out["frequency"]["expected"] == pytest.approx(0.95)
    assert out["exceedance"]["p90"]["observed"] == 2
    assert out["exceedance"]["p90"]["expected"] == pytest.approx(0.1 + 0.05)
    assert out["brier"] == pytest.approx(((0.9 - 1) ** 2 + (0.05 - 1) ** 2) / 2)
    assert [c["risks"] for c in out["calibration"]] == [1, 0, 0, 1]
    hidden = backtest.evaluate(forecasts, {"a": {"events": 1, "loss": 25.0}}, losses_comparable=False)
    assert hidden["exceedance"] == {"p90": None, "p99": None} and hidden["risks"][0]["loss"] is None
    assert hidden["frequency"]["observed"] == 1


def test_position_of_the_total():
    figures = {"p50": 10.0, "p90": 20.0, "p99": 30.0}
    assert [backtest.position(x, figures) for x in (0, 10, 15, 25, 31)] == \
        ["below_p50", "below_p50", "p50_p90", "p90_p99", "above_p99"]


# -- the service ------------------------------------------------------------------------------------

@pytest.fixture
def closed(svc):
    """The demo, with 2026-11 closed: the test year is 2026-12-01 to 2027-11-30."""
    seed_demo(svc)
    svc.close_period("2026-11")
    return svc


AFTER = date(2027, 12, 1)


def test_only_incidents_in_the_test_year_count(closed):
    risks = closed.repo.get(AnalysisRun, closed.get_period("2026-11").run_id).report["residual"]["risks"]
    rid = risks[0]["id"]
    closed.create_risk_event(rid, "Before", "2026-11-30", financial_impact=1e12)
    closed.create_risk_event(rid, "In", "2026-12-01", financial_impact=1_000.0)
    closed.create_risk_event(rid, "Also in", "2027-11-30")
    closed.create_risk_event(rid, "Near miss", "2027-01-15", event_type="NEAR_MISS", financial_impact=5e11)
    closed.create_risk_event(rid, "After", "2027-12-01", financial_impact=1e12)
    b = closed.backtest("2026-11", today=AFTER)
    assert b["test_year"] == {"start": "2026-12-01", "end": "2027-11-30"} and b["complete"]
    row = next(r for r in b["risks"] if r["id"] == rid)
    assert (row["events"], row["loss"], row["unknown_loss"]) == (2, 1_000.0, 1)
    assert b["frequency"]["risks"] == len(risks)
    assert b["frequency"]["expected"] == pytest.approx(sum(r["prob_any_loss"] for r in risks))
    assert b["total"]["actual_loss"] == 1_000.0 and b["total"]["position"] == "below_p50"
    assert any("no amount" in n for n in b["notes"])


def test_before_the_test_year_is_over_there_are_no_tests(closed):
    rid = closed.list_risks()[0].id
    closed.create_risk_event(rid, "In", "2027-02-01", financial_impact=500.0)
    b = closed.backtest("2026-11", today=date(2027, 3, 1))
    assert not b["complete"] and b["frequency"] is None and b["exceedance"] == {"p90": None, "p99": None}
    assert b["total"]["actual_loss"] == 500.0 and b["total"]["position"] is None
    assert "2027-11-30" in b["notes"][0]


def test_losses_in_another_currency_are_not_tested(closed):
    period = closed.get_period("2026-11")
    period.currency = "EUR" if closed.currency_code != "EUR" else "USD"
    closed.repo.save(period)
    b = closed.backtest("2026-11", today=AFTER)
    assert b["frequency"] is not None and b["exceedance"]["p90"] is None and b["total"]["actual_loss"] is None
    assert any("not tested" in n for n in b["notes"])


def test_incidents_of_risks_outside_the_forecast_are_listed(closed):
    rid = closed.list_risks()[0].id
    unit = closed.list_risks()[0].business_unit_id
    new = closed.create_risk(unit, "New since the closing",
                             frequency={"type": "poisson", "rate": 1.0},
                             impact={"dist": "lognorm_p10_p90", "p10": 100, "p90": 1000})
    closed.create_risk_event(new.id, "Happened", "2027-05-01", financial_impact=10.0)
    closed.create_risk_event(rid, "Happened", "2027-05-01", financial_impact=10.0)
    b = closed.backtest("2026-11", today=AFTER)
    assert [r["id"] for r in b["not_forecast"]] == [new.id] and new.id not in {r["id"] for r in b["risks"]}


def test_an_open_or_unknown_period_cannot_be_backtested(closed):
    closed.reopen_period("2026-11", "Corrected estimates")
    with pytest.raises(ConflictError):
        closed.backtest("2026-11")
    closed.close_period("2026-11")
    period = closed.get_period("2026-11")
    closed.repo.delete(ReportingPeriod, period.id)
    period.run_id = None
    closed.repo.save(period)
    with pytest.raises(ConflictError, match="not stored"):
        closed.backtest("2026-11")


def test_cli_and_api(closed, capsys):
    closed.create_risk_event(closed.list_risks()[0].id, "In", "2027-02-01", financial_impact=500.0)
    _period_backtest(closed.backtest("2026-11", today=AFTER), closed.backtest_all(today=AFTER))
    out = capsys.readouterr().out
    assert "Risks with an incident" in out and "over their P99" in out and "independent" in out
    with TestClient(create_app(closed, Settings(backend="memory"))) as client:
        response = client.get("/api/reports/backtest", params={"period": "2026-11"})
    assert response.status_code == 200 and response.json()["period"] == "2026-11"


def test_the_incident_register_counts_and_the_same_incident_counts_once(closed):
    risks = closed.repo.get(AnalysisRun, closed.get_period("2026-11").run_id).report["residual"]["risks"]
    a, b = risks[0]["id"], risks[1]["id"]
    # in the register only
    closed.create_incident("Outage", "2027-02-01T09:00", risk_id=a, financial_impact=7_000.0)
    # in both, same risk and day: once, with the register's amount
    closed.create_incident("Breach", "2027-03-05T14:30", risk_id=b, financial_impact=50_000.0)
    closed.create_risk_event(b, "Breach", "2027-03-05", financial_impact=45_000.0)
    # the register has no amount: the risk event's
    closed.create_incident("Fraud", "2027-04-02T08:00", risk_id=a)
    closed.create_risk_event(a, "Fraud", "2027-04-02", financial_impact=3_000.0)
    # names no risk (the demo has one already in the test year), and one before the test year
    closed.create_incident("Unknown cause", "2027-05-01T10:00")
    closed.create_incident("Old", "2026-11-30T10:00", risk_id=a, financial_impact=1e9)
    out = closed.backtest("2026-11", today=AFTER)
    rows = {r["id"]: r for r in out["risks"]}
    assert (rows[a]["events"], rows[a]["loss"], rows[a]["from_register"], rows[a]["from_risk_events"]) == \
        (2, 10_000.0, 2, 0)
    assert (rows[b]["events"], rows[b]["loss"], rows[b]["from_register"], rows[b]["from_risk_events"]) == \
        (1, 50_000.0, 1, 0)
    assert out["total"]["actual_loss"] == 60_000.0
    assert any("count once" in n and n.startswith("2 incidents") for n in out["notes"])
    assert any("name no risk" in n and n.startswith("2 incidents") for n in out["notes"])


def test_two_risk_events_and_one_register_incident_on_a_day(closed):
    rid = closed.repo.get(AnalysisRun, closed.get_period("2026-11").run_id).report["residual"]["risks"][0]["id"]
    closed.create_incident("First", "2027-06-01T09:00", risk_id=rid, financial_impact=100.0)
    closed.create_risk_event(rid, "First", "2027-06-01", financial_impact=90.0)
    closed.create_risk_event(rid, "Second", "2027-06-01", financial_impact=10.0)
    row = next(r for r in closed.backtest("2026-11", today=AFTER)["risks"] if r["id"] == rid)
    assert (row["events"], row["loss"], row["from_register"], row["from_risk_events"]) == (2, 110.0, 1, 1)
