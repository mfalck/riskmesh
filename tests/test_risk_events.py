"""Events under a risk: one risk, several kinds of events, each with its own frequency and loss."""
import json

import numpy as np
import pytest

from riskmesh.domain import analytic, risk_model
from riskmesh.domain import events as risk_events
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

PHISHING = {"name": "Phishing", "frequency": {"type": "poisson", "rate": 2},
            "impact": {"dist": "lognorm_p10_p90", "p10": 5_000, "p90": 50_000}}
LAPTOP = {"name": "Stolen laptop", "frequency": {"type": "poisson", "rate": 0.5},
          "impact": {"dist": "pert", "min": 1_000, "mode": 10_000, "max": 200_000}}
INSIDER = {"name": "Insider", "frequency": {"type": "poisson", "rate": 0.05},
           "impact": {"dist": "fixed", "value": 1_000_000}}


def service():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    return svc, unit


def test_the_events_add_up_to_the_risk():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Compromised access", events=[PHISHING, LAPTOP, INSIDER])
    assert [e["name"] for e in risk.events] == ["Phishing", "Stolen laptop", "Insider"]
    assert all(e["id"] for e in risk.events)
    assert risk.frequency == {"type": "poisson", "rate": 2.55}
    assert risk.impact["dist"] == "mixture" and [p["weight"] for p in risk.impact["parts"]] == [2, 0.5, 0.05]
    assert risk.residual_frequency is None and risk.residual_impact is None
    # the expected loss is the sum of the events' expected losses
    own = sum(risk_model.expected_annual_loss(e["frequency"], e["impact"]) for e in (PHISHING, LAPTOP, INSIDER))
    assert risk_model.expected_annual_loss(risk.frequency, risk.impact) == pytest.approx(own)
    # Monte Carlo of the risk is the same distribution as the events simulated on their own
    sim = svc.simulate(200_000, 1).risk_losses[risk.id]
    rng = np.random.default_rng(7)
    apart = sum(risk_model.simulate_annual_loss(e["frequency"], e["impact"], 200_000, rng)
                for e in (PHISHING, LAPTOP, INSIDER))
    assert sim.mean() == pytest.approx(own, rel=0.02)
    for q in (50, 90, 99):
        assert np.percentile(sim, q) == pytest.approx(np.percentile(apart, q), rel=0.05)
    # and the analytic engine agrees
    dist = analytic.aggregate([(risk.frequency, risk.impact)])
    assert dist.statistics()["mean"] == pytest.approx(own, rel=1e-3)
    assert dist.statistics()["p99"] == pytest.approx(np.percentile(apart, 99), rel=0.05)


def test_uncertain_rates_keep_mean_and_variance():
    a = {"name": "A", "frequency": {"type": "negbin", "rate": 1, "shape": 2}, "impact": {"dist": "fixed", "value": 1}}
    b = {"name": "B", "frequency": {"type": "poisson", "rate": 3}, "impact": {"dist": "fixed", "value": 1}}
    freq = risk_events.combine(risk_events.check([a, b]))["frequency"]
    assert freq["type"] == "negbin" and freq["rate"] == pytest.approx(4)
    assert freq["rate"] + freq["rate"] ** 2 / freq["shape"] == pytest.approx(1 + 1 / 2 + 3)


def test_figures_after_controls_and_a_control_on_the_risk():
    svc, unit = service()
    after = {**PHISHING, "residual_frequency": {"type": "poisson", "rate": 0.5}}
    risk = svc.create_risk(unit.id, "Compromised access", events=[after, LAPTOP])
    assert risk.residual_frequency == {"type": "poisson", "rate": 1.0}
    assert risk.residual_impact["parts"][0]["weight"] == 0.5
    control = svc.create_control(unit.id, "MFA", risk_ids=[risk.id], frequency_reduction=0.5, impact_reduction=0.2)
    svc.implement_control(control.id)
    risk = svc.get_risk(risk.id)
    assert [e["residual_frequency"]["rate"] for e in risk.events] == [0.25, 0.25]
    assert risk.residual_frequency["rate"] == pytest.approx(0.5)
    assert risk.events[1]["residual_impact"]["max"] == pytest.approx(160_000)
    assert risk.events[0]["impact"] == PHISHING["impact"]  # the figures before controls stay


def test_what_is_refused():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING, LAPTOP])
    with pytest.raises(ValidationError, match="change the frequency and loss of its events"):
        svc.update_risk(risk.id, frequency={"type": "poisson", "rate": 9})
    # a form that sends the derived estimates back unchanged is fine
    same = svc.update_risk(risk.id, frequency=risk.frequency, impact=risk.impact, description="x")
    assert same.description == "x" and same.frequency == risk.frequency
    for bad, message in (
        ([PHISHING, PHISHING], "two events are called"),
        ([{**PHISHING, "frequency": {"type": "bernoulli", "p": 0.1}}], "Poisson rate"),
        ([{"frequency": PHISHING["frequency"], "impact": PHISHING["impact"]}], "needs a name"),
        ([{**PHISHING, "impact": None}], "loss per event"),
        ([{**PHISHING, "colour": "red"}], "unknown field"),
        ([{**PHISHING, "impact": {"dist": "pert", "min": 3, "mode": 2, "max": 1}}], "pert"),
    ):
        with pytest.raises(ValidationError, match=message):
            svc.create_risk(unit.id, "Bad", events=bad)
    with pytest.raises(ValidationError, match="not for one assessed with a method"):
        svc.create_risk(unit.id, "FAIR", events=[PHISHING], method="fair", method_inputs={
            "tef": {"min": 1, "mode": 2, "max": 3}, "vulnerability": {"min": 1, "mode": 1, "max": 1},
            "primary_loss": {"min": 1, "mode": 2, "max": 3}})


def test_removing_the_events_keeps_the_figures_and_one_event_is_the_risk_itself():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING, LAPTOP])
    kept = svc.update_risk(risk.id, events=[])
    assert kept.events == [] and kept.frequency == risk.frequency and kept.impact == risk.impact
    kept = svc.update_risk(risk.id, frequency=PHISHING["frequency"], impact=PHISHING["impact"])
    assert kept.impact == PHISHING["impact"]
    one = svc.update_risk(risk.id, events=[LAPTOP])
    assert one.frequency == LAPTOP["frequency"] and one.impact == LAPTOP["impact"]


def test_export_import_keeps_the_events():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING, LAPTOP])
    again = RiskService(MemoryRepository())
    again.import_data(json.loads(json.dumps(svc.export_data())), replace=True)
    assert again.get_risk(risk.id).events == risk.events
    assert again.get_risk(risk.id).impact == risk.impact


def test_the_api():
    pytest.importorskip("httpx")
    from test_security import Api
    api = Api()
    unit = api.svc.create_business_unit("IT")
    made = api.call("editor", "POST", "/api/risks", json={"name": "Access", "business_unit_id": unit.id,
                                                          "events": [PHISHING, LAPTOP]})
    assert made.status_code in (200, 201), made.text
    body = made.json()
    assert [e["name"] for e in body["events"]] == ["Phishing", "Stolen laptop"]
    assert body["frequency"]["rate"] == 2.5 and body["impact"]["dist"] == "mixture"
    bad = api.call("editor", "PATCH", f"/api/risks/{body['id']}", json={"impact": {"dist": "fixed", "value": 1}})
    assert bad.status_code == 422


def test_excel_round_trip():
    openpyxl = pytest.importorskip("openpyxl")
    import io
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING, LAPTOP])
    plain = svc.create_risk(unit.id, "Plain", frequency=PHISHING["frequency"], impact=PHISHING["impact"])
    content = svc.export_excel()
    again = RiskService(MemoryRepository())
    again.import_excel(content, replace=True)
    assert again.get_risk(risk.id).events == risk.events and again.get_risk(plain.id).events == []
    # an event changed in the workbook changes the risk
    wb = openpyxl.load_workbook(io.BytesIO(content))
    ws = wb["Risks"]
    col = next(c.column for c in ws[1] if c.value == "Events (JSON)")
    row = next(r for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value == risk.id)
    changed = json.loads(ws.cell(row, col).value)
    changed[0]["frequency"]["rate"] = 4
    ws.cell(row, col).value = json.dumps(changed)
    out = io.BytesIO()
    wb.save(out)
    again.import_excel(out.getvalue(), replace=False)
    assert again.get_risk(risk.id).frequency["rate"] == 4.5


def test_the_command_line(tmp_path, capsys):
    from riskmesh.bootstrap import make_service
    from riskmesh.config import load_settings
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "d.json").as_posix()}"\n', encoding="utf-8")
    svc = make_service(load_settings(str(cfg)))
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "Access", events=[PHISHING, INSIDER])
    svc.repo.close()
    assert main(["--config", str(cfg), "risks"]) == 0
    out = capsys.readouterr().out
    assert "  - Phishing" in out and "50,000" in out  # the insider: 0.05 a year x 1,000,000


def test_the_approximation_has_the_exact_mean_and_variance():
    from riskmesh.domain import approximation
    svc, unit = service()
    svc.create_risk(unit.id, "Access", events=[PHISHING, LAPTOP], category="cyber")
    svc.create_risk(unit.id, "Fraud", frequency={"type": "negbin", "rate": 3, "shape": 2},
                    impact={"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 100_000}, category="fraud")
    svc.create_risk(unit.id, "Fire", frequency={"type": "bernoulli", "p": 0.02},
                    impact={"dist": "fixed", "value": 2_000_000}, category="property")
    result = svc.approximate_total(n_trials=200_000, seed=5)
    mc = result["monte_carlo"]
    total = result["total"]
    assert total["mean"] == pytest.approx(mc["mean"], rel=0.02)
    assert total["std"] == pytest.approx(mc["std"], rel=0.05)
    exact = analytic.aggregate([(r.frequency, r.impact) for r in svc.list_risks()])
    assert total["mean"] == pytest.approx(exact.mean, rel=1e-6)
    assert total["std"] ** 2 == pytest.approx(exact.var, rel=1e-3)
    # the two fits differ in the tail (the assumed shape is what the comparison with Monte Carlo is for)
    assert total["lognormal"]["p99"] > total["gamma"]["p99"]
    assert total["lognormal"]["tvar99"] > total["lognormal"]["p99"]
    assert set(result["groups"]) == {"cyber", "fraud", "property"} and result["groups"]["property"]["risk_count"] == 1
    assert sum(g["mean"] for g in result["groups"].values()) == pytest.approx(total["mean"])
    assert approximation.fit(0, 0)["gamma"]["p99"] == 0
    assert "monte_carlo" not in svc.approximate_total(compare=False)


def test_the_approximation_on_the_command_line(tmp_path, capsys):
    from riskmesh.bootstrap import make_service
    from riskmesh.config import load_settings
    from riskmesh.presentation.cli import main
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text(f'[storage]\nbackend = "json"\njson_path = "{(tmp_path / "d.json").as_posix()}"\n', encoding="utf-8")
    svc = make_service(load_settings(str(cfg)))
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "Access", events=[PHISHING, INSIDER], category="cyber")
    svc.repo.close()
    assert main(["--config", str(cfg), "approx", "--trials", "2000"]) == 0
    out = capsys.readouterr().out
    assert "Lognormal" in out and "Gamma" in out and "Monte Carlo" in out and "cyber" in out
