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
    assert sim.mean() == pytest.approx(own, rel=0.03)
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


BREACH = {"name": "Data breach", "frequency": {"type": "poisson", "rate": 0.5}, "consequences": [
    {"name": "Recovery", "impact": {"dist": "lognorm_p10_p90", "p10": 20_000, "p90": 200_000}},
    {"name": "Lost revenue", "impact": {"dist": "pert", "min": 0, "mode": 50_000, "max": 500_000}},
    {"name": "Fine", "impact": {"dist": "fixed", "value": 100_000}}]}


def test_consequences_are_added_per_event():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Breach", events=[BREACH, LAPTOP])
    event = risk.events[0]
    assert [c["name"] for c in event["consequences"]] == ["Recovery", "Lost revenue", "Fine"]
    assert event["impact"]["dist"] == "sum" and len(event["impact"]["parts"]) == 3
    per_event = sum(risk_model.expected_annual_loss({"type": "poisson", "rate": 1}, c["impact"])
                    for c in BREACH["consequences"])
    assert risk_model.expected_annual_loss(event["frequency"], event["impact"]) == pytest.approx(0.5 * per_event)
    # a sum of losses that happen together has a heavier tail than the parts as separate events would
    rng = np.random.default_rng(3)
    together = risk_model.simulate_annual_loss(event["frequency"], event["impact"], 200_000, rng)
    apart = sum(risk_model.simulate_annual_loss(event["frequency"], c["impact"], 200_000, rng)
                for c in BREACH["consequences"])
    assert together.mean() == pytest.approx(apart.mean(), rel=0.03)
    assert np.percentile(together, 99) > 1.2 * np.percentile(apart, 99)
    # the analytic engine and Monte Carlo agree on the risk with a sum inside a mixture
    exact = analytic.aggregate([(risk.frequency, risk.impact)]).statistics()
    mc = svc.simulate(200_000, 4).risk_losses[risk.id]
    assert exact["mean"] == pytest.approx(mc.mean(), rel=0.03)
    assert exact["p99"] == pytest.approx(np.percentile(mc, 99), rel=0.05)
    with pytest.raises(ValidationError, match="its own name"):
        svc.create_risk(unit.id, "Bad", events=[{**BREACH, "consequences": BREACH["consequences"][:1] * 2}])
    with pytest.raises(ValidationError, match="ordinary loss"):
        svc.create_risk(unit.id, "Bad", events=[{**BREACH, "consequences": [{"name": "x", "impact": event["impact"]}]}])
    with pytest.raises(ValidationError, match="as consequences"):
        svc.create_risk(unit.id, "Bad", events=[{**LAPTOP, "impact": event["impact"]}])


def test_a_control_on_some_events_only():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING, LAPTOP])
    phishing = risk.events[0]["id"]
    mfa = svc.create_control(unit.id, "MFA", risk_ids=[risk.id], event_ids=["Phishing"], frequency_reduction=0.6)
    assert mfa.event_ids == [phishing]  # a name is turned into the event's id
    with pytest.raises(ValidationError, match="not an event of its risks"):
        svc.create_control(unit.id, "X", risk_ids=[risk.id], event_ids=["Nothing"], frequency_reduction=0.1)
    value = next(v for v in svc.control_values(tail=False)["controls"] if v["id"] == mfa.id)
    own = risk_model.expected_annual_loss(PHISHING["frequency"], PHISHING["impact"])
    assert value["benefit"] == pytest.approx(0.6 * own, rel=1e-6)  # only phishing gets less frequent
    svc.implement_control(mfa.id)
    events = {e["name"]: e for e in svc.get_risk(risk.id).events}
    assert events["Phishing"]["residual_frequency"]["rate"] == pytest.approx(0.8)
    assert "residual_frequency" not in events["Stolen laptop"]
    # two controls on the same events combine as 1 - (1 - a)(1 - b), never above all of them
    second = svc.create_control(unit.id, "Training", risk_ids=[risk.id], event_ids=[phishing],
                                frequency_reduction=0.5)
    svc.implement_control(second.id)
    assert {e["name"]: e for e in svc.get_risk(risk.id).events}["Phishing"]["residual_frequency"]["rate"] == \
        pytest.approx(2 * 0.4 * 0.5)


def test_a_control_partly_in_place_counts_only_the_rest():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING])
    half = svc.create_control(unit.id, "MFA rollout", risk_ids=[risk.id], frequency_reduction=0.6, in_place=0.5,
                              implementation_status="IN_PROGRESS")
    # today's estimate includes 0.6 x 0.5 = 30% fewer events; the full effect is 60%: the rest is 1 - 0.4/0.7
    svc.implement_control(half.id)
    assert svc.get_risk(risk.id).residual_frequency["rate"] == pytest.approx(2 * 0.4 / 0.7)
    with pytest.raises(ValidationError, match="in_place"):
        svc.create_control(unit.id, "Bad", in_place=1.5)


def test_estimates_of_today_derive_the_figures_before_controls():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING, BREACH])
    mfa = svc.create_control(unit.id, "MFA", risk_ids=[risk.id], event_ids=["Phishing"], frequency_reduction=0.5,
                             impact_reduction=0.2, failure_rate=0.2, implementation_status="IMPLEMENTED")
    risk = svc.update_risk(risk.id, estimates_after_controls=True)
    events = {e["name"]: e for e in risk.events}
    # today's figures are the estimates; before controls: divided by the effect when it works (80%)
    assert events["Phishing"]["residual_frequency"] == PHISHING["frequency"]
    assert events["Phishing"]["frequency"]["rate"] == pytest.approx(2 / (1 - 0.5 * 0.8))
    assert events["Phishing"]["impact"]["p90"] == pytest.approx(50_000 / (1 - 0.2 * 0.8), rel=1e-4)
    assert events["Data breach"]["frequency"] == events["Data breach"]["residual_frequency"]
    # saving again changes nothing (the figures before are derived from today's every time)
    again = svc.update_risk(risk.id, description="x")
    assert again.events == risk.events
    # implementing another control lowers today's figures; those before controls stay
    patch = svc.create_control(unit.id, "Patching", risk_ids=[risk.id], event_ids=["Data breach"],
                               frequency_reduction=0.5)
    svc.implement_control(patch.id)
    after = {e["name"]: e for e in svc.get_risk(risk.id).events}
    assert after["Data breach"]["residual_frequency"]["rate"] == pytest.approx(0.25)
    assert after["Data breach"]["frequency"]["rate"] == pytest.approx(0.5)
    assert after["Phishing"]["frequency"]["rate"] == pytest.approx(events["Phishing"]["frequency"]["rate"])
    assert mfa.id
    with pytest.raises(ValidationError, match="for risks with events"):
        svc.create_risk(unit.id, "Plain", frequency=PHISHING["frequency"], impact=PHISHING["impact"],
                        estimates_after_controls=True)


def test_scenarios_and_drivers_keep_working_on_events():
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Access", events=[PHISHING, LAPTOP])
    from riskmesh.domain import decisions as dec
    from riskmesh.domain import events as ev
    d = risk.to_dict()
    scaled = ev.with_derived(d, ev.scale(d["events"], 2.0, 1.0, inherent=True))
    assert scaled["frequency"]["rate"] == pytest.approx(5.0)
    controlled = dec.apply_effect(scaled, 0.5, 0.0, event_ids=[risk.events[1]["id"]])
    assert controlled["residual_frequency"]["rate"] == pytest.approx(4 + 0.5)


RANSOMWARE = {"name": "Ransomware", "frequency": {"type": "poisson", "rate": 0.4}, "consequences": [
    {"name": "Recovery", "impact": {"dist": "lognorm_p10_p90", "p10": 50_000, "p90": 800_000}},
    {"name": "Data leak", "impact": {"dist": "lognorm_p10_p90", "p10": 200_000, "p90": 5_000_000},
     "probability": 0.3}]}


def test_a_consequence_in_a_share_of_the_events_only():
    """Double extortion: every attack costs recovery, 30% also leak data. One frequency, both outcomes."""
    svc, unit = service()
    risk = svc.create_risk(unit.id, "Ransomware", events=[RANSOMWARE], category="cyber")
    event = risk.events[0]
    assert [c.get("probability") for c in event["consequences"]] == [None, 0.3]   # 100% is not stored
    assert event["impact"]["parts"][1]["probability"] == 0.3
    recovery, leak = (risk_model.build_impact_distribution(c["impact"]).mean() for c in RANSOMWARE["consequences"])
    assert risk_model.expected_annual_loss(risk.frequency, risk.impact) == pytest.approx(0.4 * (recovery + 0.3 * leak))
    exact = analytic.aggregate([(risk.frequency, risk.impact)]).statistics()
    mc = svc.simulate(200_000, 5).risk_losses[risk.id]
    assert exact["mean"] == pytest.approx(mc.mean(), rel=0.03)
    assert exact["p99"] == pytest.approx(np.percentile(mc, 99), rel=0.05)
    # a consequence alone, in a share of the events: still a sum, so the share is kept
    only = svc.create_risk(unit.id, "Leak only", events=[{**RANSOMWARE, "consequences": RANSOMWARE["consequences"][1:]}])
    assert risk_model.expected_annual_loss(only.frequency, only.impact) == pytest.approx(0.4 * 0.3 * leak)
    for bad in (0, 1.5, True, "half"):
        cons = [RANSOMWARE["consequences"][0], {**RANSOMWARE["consequences"][1], "probability": bad}]
        with pytest.raises(ValidationError, match="chance of consequence"):
            svc.create_risk(unit.id, "Bad", events=[{**RANSOMWARE, "consequences": cons}])
    with pytest.raises(ValueError, match="probability of a part"):
        risk_model.build_impact_distribution({"dist": "sum", "parts": [
            {"name": "x", "impact": {"dist": "fixed", "value": 1}, "probability": 2}]})
    # controls that reduce the loss keep the share
    scaled = risk_events.check([{**RANSOMWARE, "residual_impact": None}])[0]
    assert scaled["consequences"][1]["probability"] == 0.3
