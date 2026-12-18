"""Calibration in the workflow: a risk whose observed events disagree with its estimate, and the decision on it."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import calibration as cal
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

LOGNORM = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 1_000_000}


def ago(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def build(svc, rate=0.2, events_per_year=6):
    """An incident log kept for five years, and a risk estimated at `rate` events a year."""
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Phishing", {"type": "poisson", "rate": rate}, LOGNORM, category="phishing")
    other = svc.create_risk(unit.id, "Quiet", {"type": "poisson", "rate": 0.1}, LOGNORM, category="flood")
    svc.create_observation(ago(5 * 365), "phishing", count=0, source="log")   # when the log began
    for year in range(5):
        if events_per_year:
            svc.create_observation(ago(year * 365 + 100), "phishing", count=events_per_year, loss=60_000,
                                   source="log")
    return unit, risk, other


def test_the_rule():
    under = cal.calibrate_frequency({"type": "poisson", "rate": 0.2}, events=30, years=5, benchmarks=[])
    assert [r["kind"] for r in cal.disagreement(under)] == ["frequency_below"]   # the estimate is below the data
    over = cal.calibrate_frequency({"type": "poisson", "rate": 5.0}, events=0, years=5, benchmarks=[])
    assert [r["kind"] for r in cal.disagreement(over)] == ["frequency_above"]
    fits = cal.calibrate_frequency({"type": "poisson", "rate": 1.0}, events=5, years=5, benchmarks=[])
    assert cal.disagreement(fits) == []
    # a few years of data never flag it: the estimate is part of the calibration
    few = cal.calibrate_frequency({"type": "poisson", "rate": 0.2}, events=1, years=1, benchmarks=[])
    assert cal.disagreement(few) == []
    # benchmarks alone are no incidents of ours
    bench = cal.calibrate_frequency({"type": "poisson", "rate": 0.2}, events=0, years=0, benchmarks=[(9.0, 50)])
    assert cal.disagreement(bench) == []
    assert cal.disagreement(fits, {"verdict": "heavier", "ratio_p99": 2.0})[0]["kind"] == "tail_heavier"


def test_a_risk_says_its_events_disagree(svc):
    _, risk, other = build(svc)
    c = svc.calibration_check(risk.id)
    assert c["status"] == "disagrees" and c["needs_review"]
    assert c["reasons"][0]["kind"] == "frequency_below" and "below the calibrated 90% interval" in c["reasons"][0]["text"]
    low, high = c["interval"]
    assert c["current_rate"] < low < c["calibrated_rate"] < high
    assert c["suggested_frequency"]["type"] == "poisson" and c["suggested_frequency"]["rate"] > 0.2
    assert svc.calibration_check(other.id)["status"] == "no_data"
    assert [r["risk"] for r in svc.calibration_reviews()] == ["Phishing"]
    todo = svc.role_dashboard("risk_manager")
    assert ["Observed events disagree with the estimate", "Phishing", "IT"] in todo["tables"][0]["rows"]
    assert next(x for x in todo["cards"] if x["key"] == "calibration")["value"] == 1


def test_seen_kept_until_new_events(svc):
    _, risk, _ = build(svc)
    with pytest.raises(ValidationError):
        svc.keep_estimate(risk.id, "  ")
    svc.keep_estimate(risk.id, "Most were caught by the filter; the estimate is of the ones that get through")
    stored = svc.get_risk(risk.id)
    assert stored.frequency == {"type": "poisson", "rate": 0.2}            # nothing changed but the decision
    assert stored.calibration_review["decision"] == "kept" and stored.calibration_review["events"] == 30
    check = svc.calibration_check(risk.id)
    assert check["status"] == "kept" and not check["needs_review"]
    assert svc.calibration_reviews() == []
    assert [r["risk"] for r in svc.calibration_reviews(include_kept=True)] == ["Phishing"]
    entry = svc.list_audit(entity_type="risk")[0]
    assert "Estimate kept against the calibration: Most were caught" in entry.reason
    # a new event puts it back on the list
    svc.create_observation(ago(1), "phishing", source="log")
    check = svc.calibration_check(risk.id)
    assert check["status"] == "disagrees" and check["new_events_since_review"]


def test_applying_the_calibrated_value_is_a_decision_with_a_reason(svc):
    _, risk, _ = build(svc)
    calibrated = svc.calibration_check(risk.id)["calibrated_rate"]
    svc.apply_calibration(risk.id, impact=False, reason="Five years of the incident log")
    stored = svc.get_risk(risk.id)
    assert stored.frequency["rate"] == pytest.approx(calibrated, rel=1e-5)
    assert stored.impact == LOGNORM
    assert stored.calibration_review["decision"] == "applied"
    entry = svc.list_audit(entity_type="risk")[0]
    assert entry.reason.startswith("Five years of the incident log - calibrated from 30 observed events")
    assert svc.calibration_check(risk.id)["status"] in ("fits", "kept")
    assert svc.calibration_reviews() == []


def test_an_estimate_too_high_for_no_events(svc):
    _, risk, _ = build(svc, rate=5.0, events_per_year=0)
    c = svc.calibration_check(risk.id)
    assert c["status"] == "disagrees" and c["reasons"][0]["kind"] == "frequency_above" and c["events"] == 0


def test_incidents_outside_the_observations_are_named(svc):
    _, risk, _ = build(svc)
    svc.create_risk_event(risk.id, "Phish", ago(10), event_type="INCIDENT")
    svc.create_risk_event(risk.id, "Near phish", ago(10), event_type="NEAR_MISS")
    note = svc.calibration_check(risk.id)["incidents_note"]
    assert "the risk events 1 incident(s)" in note and "counts only the observations (30)" in note


def test_a_risk_with_events_can_be_kept_but_not_applied(svc):
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Outage", {"type": "poisson", "rate": 0.2}, LOGNORM, category="outage",
                           events=[{"name": "Power", "frequency": {"type": "poisson", "rate": 0.2},
                                    "impact": LOGNORM}])
    svc.create_observation(ago(5 * 365), "outage", count=0, source="log")
    svc.create_observation(ago(100), "outage", count=30, source="log")
    c = svc.calibration_check(risk.id)
    assert c["needs_review"] and c["apply_blocked"]
    with pytest.raises(ValidationError):
        svc.apply_calibration(risk.id, reason="no")
    svc.keep_estimate(risk.id, "The events are estimated one by one")
    assert svc.calibration_check(risk.id)["status"] == "kept"


def test_api():
    svc = RiskService(MemoryRepository())
    _, risk, _ = build(svc)
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    rows = client.get("/api/calibration/review").json()
    assert [r["risk"] for r in rows] == ["Phishing"]
    c = client.get(f"/api/risks/{risk.id}/calibration/check").json()
    assert c["status"] == "disagrees" and len(c["interval"]) == 2
    assert client.post(f"/api/risks/{risk.id}/calibration/keep", json={"reason": ""}).status_code == 422
    r = client.post(f"/api/risks/{risk.id}/calibration/keep", json={"reason": "Filtered at the gateway"})
    assert r.status_code == 200 and r.json()["calibration_review"]["decision"] == "kept"
    assert client.get("/api/calibration/review").json() == []
    assert len(client.get("/api/calibration/review?include_kept=true").json()) == 1
    r = client.post(f"/api/risks/{risk.id}/calibration/apply", json={"impact": False, "reason": "The log is right"})
    assert r.status_code == 200 and r.json()["calibration_review"]["decision"] == "applied"
    assert svc.list_audit(entity_type="risk")[0].reason.startswith("The log is right - calibrated")


def test_command_line(capsys, monkeypatch):
    # one service for several commands: in memory (a database backend's connection closes after each command)
    from riskmesh.presentation import cli
    svc = RiskService(MemoryRepository())
    monkeypatch.setattr(cli, "make_service", lambda *a, **k: svc, raising=False)
    _, risk, _ = build(svc)
    assert cli.main(["calibrate", "--review"]) == 0
    out = capsys.readouterr().out
    assert "Phishing" in out and "to review" in out and "below the calibrated 90% interval" in out
    assert cli.main(["calibrate", "Phishing"]) == 0
    assert "Disagrees: The estimate" in capsys.readouterr().out
    assert cli.main(["calibrate", "Phishing", "--keep", "Filtered at the gateway"]) == 0
    assert "Kept" in capsys.readouterr().out
    assert cli.main(["calibrate", "--review"]) == 0
    assert "No estimate waits for review" in capsys.readouterr().out
    assert cli.main(["calibrate", "--review", "--all"]) == 0
    assert "kept " in capsys.readouterr().out
    assert cli.main(["calibrate", "Phishing", "--apply", "--reason", "Log", "--keep", "x"]) == 1
    assert cli.main(["calibrate", "Phishing", "--apply", "--reason", "The log is right"]) == 0
    assert svc.get_risk(risk.id).calibration_review["decision"] == "applied"
