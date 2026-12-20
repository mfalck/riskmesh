"""Decision insight: what controls are worth and what to fund (all backends for the service parts)."""

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import decisions as dec
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

FIXED = {"dist": "fixed", "value": 100_000}


def build(svc):
    it = svc.create_business_unit("IT")
    a = svc.create_risk(it.id, "A", {"type": "poisson", "rate": 1.0}, FIXED)          # EAL 100k
    b = svc.create_risk(it.id, "B", {"type": "poisson", "rate": 1.0}, FIXED,
                        residual_frequency={"type": "poisson", "rate": 0.5})          # EAL 50k with controls
    have = svc.create_control(it.id, "Have", implementation_status="IMPLEMENTED", risk_ids=[b.id],
                              annual_cost=10_000, frequency_reduction=0.5)
    cheap = svc.create_control(it.id, "Cheap", risk_ids=[a.id], implementation_cost=30_000, annual_cost=10_000,
                               frequency_reduction=0.5)                              # removes 50k, costs 20k/yr
    dear = svc.create_control(it.id, "Dear", risk_ids=[a.id], implementation_cost=300_000, impact_reduction=0.5)
    vague = svc.create_control(it.id, "Vague", risk_ids=[a.id])
    return dict(it=it, a=a, b=b, have=have, cheap=cheap, dear=dear, vague=vague)


def test_effects_scale_specs():
    assert dec.scale_frequency({"type": "bernoulli", "p": 0.6}, 2) == {"type": "bernoulli", "p": 1.0}
    assert dec.scale_impact({"dist": "pert", "min": 10, "mode": 20, "max": 40}, 0.5)["max"] == 20
    assert dec.scale_impact({"dist": "expon", "params": {}}, 0.5) is None
    r = {"frequency": {"type": "poisson", "rate": 2}, "impact": FIXED, "outage_hours": {"dist": "fixed", "value": 10}}
    after = dec.apply_effect(r, 0.5, 0.2)
    assert after["residual_frequency"]["rate"] == 1 and after["residual_impact"]["value"] == 80_000
    assert after["residual_outage_hours"]["value"] == 8
    back = dec.apply_effect(after, 0.5, 0.2, remove=True)
    assert back["residual_frequency"]["rate"] == pytest.approx(2)
    assert dec.annualised_cost(300, 10, 3) == 110


def test_control_values(svc):
    build(svc)
    v = {c["name"]: c for c in svc.control_values()["controls"]}
    assert v["Cheap"]["benefit"] == pytest.approx(50_000) and v["Cheap"]["annualised_cost"] == pytest.approx(20_000)
    assert v["Cheap"]["net_benefit"] == pytest.approx(30_000) and v["Cheap"]["rosi"] == pytest.approx(1.5)
    assert v["Cheap"]["payback_years"] == pytest.approx(30_000 / 40_000)
    # implemented: what we would lose without it (B back to 100k)
    assert v["Have"]["benefit"] == pytest.approx(50_000) and v["Have"]["p99_without"] > v["Have"]["p99_with"]
    assert v["Dear"]["net_benefit"] == pytest.approx(50_000 - 100_000)
    missing = {m["name"]: m["missing"] for m in svc.control_values()["not_quantified"]}
    assert missing == {"Vague": ["effect", "cost"]}


def test_plan_respects_budget_and_does_not_double_count(svc):
    build(svc)
    p = svc.investment_plan(50_000)
    assert [c["name"] for c in p["chosen"]] == ["Cheap"] and p["spent"] == 40_000
    assert p["after"]["mean"] == pytest.approx(p["before"]["mean"] - 50_000, rel=1e-3)
    # Dear saves less than it costs a year, so it is left out, and says why
    rich = svc.investment_plan(1_000_000)
    assert [c["name"] for c in rich["chosen"]] == ["Cheap"]
    assert [(x["name"], x["reason"]) for x in rich["left_out"]] == [("Dear", "costs more a year than it saves")]
    both = svc.investment_plan(1_000_000, allow_net_loss=True)
    assert [c["name"] for c in both["chosen"]] == ["Cheap", "Dear"]
    # Dear on top of Cheap: halves the loss of the remaining 50k -> 25k, not 50k
    assert both["chosen"][1]["benefit"] == pytest.approx(25_000)
    assert svc.investment_plan(0)["chosen"] == []
    with pytest.raises(ValidationError):
        svc.investment_plan(-1)


def test_plan_shows_objectives_and_appetite(svc):
    x = build(svc)
    svc.create_objective("Keep A low", tolerance_loss=150_000, tolerance_probability=0.2)
    svc.update_risk(x["a"].id, objective_ids=[svc.list_objectives()[0].id])
    svc.create_appetite("Group", [{"loss": 250_000, "probability": 0.2}])
    p = svc.investment_plan(1_000_000)
    assert p["before"]["objectives"][0]["breached"] and not p["after"]["objectives"][0]["breached"]
    assert len(p["after"]["appetite"]) == 1


def test_implement_builds_the_effect_into_the_residual(svc):
    x = build(svc)
    with svc.context(reason="board decision"):
        c = svc.implement_control(x["cheap"].id)
    assert c.implementation_status == "IMPLEMENTED"
    assert svc.get_risk(x["a"].id).residual_frequency == {"type": "poisson", "rate": 0.5}
    # now valued as implemented: the same 50k, not counted again on top
    v = {c["name"]: c for c in svc.control_values()["controls"]}
    assert v["Cheap"]["benefit"] == pytest.approx(50_000)
    assert "board decision" in svc.list_audit(entity_type="risk")[0].reason
    with pytest.raises(ValidationError):
        svc.implement_control(x["cheap"].id)
    with pytest.raises(ValidationError):
        svc.implement_control(x["vague"].id)


def test_validation(svc):
    it = svc.create_business_unit("IT")
    for bad in ({"frequency_reduction": 1.0}, {"impact_reduction": -0.1}, {"annual_cost": -5}, {"lifetime_years": 0}):
        with pytest.raises(ValidationError):
            svc.create_control(it.id, "X", **bad)


def test_excel_round_trip(svc):
    build(svc)
    preview = svc.import_excel(svc.export_excel(), dry_run=True)
    assert preview["changes"]["control"]["unchanged"] == 4
    empty = RiskService(MemoryRepository())
    empty.import_excel(svc.export_excel())
    c = next(c for c in empty.list_controls() if c.name == "Cheap")
    assert (c.frequency_reduction, c.implementation_cost, c.lifetime_years) == (0.5, 30_000, 3.0)


def test_api():
    svc = RiskService(MemoryRepository())
    x = build(svc)
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    v = client.get("/api/decisions/controls").json()
    assert {c["name"] for c in v["controls"]} == {"Have", "Cheap", "Dear"}
    p = client.get("/api/decisions/plan", params={"budget": 50_000}).json()
    assert [c["name"] for c in p["chosen"]] == ["Cheap"]
    assert client.patch(f"/api/controls/{x['vague'].id}", json={"frequency_reduction": 1.5}).status_code == 422
    r = client.post(f"/api/controls/{x['cheap'].id}/implement")
    assert r.status_code == 200 and r.json()["implementation_status"] == "IMPLEMENTED"


def build_with_driver(svc):
    x = build(svc)
    d = svc.create_driver("Hygiene")
    svc.create_driver_effect(d.id, x["a"].id, frequency_sensitivity=1.0)
    svc.create_driver_effect(d.id, x["b"].id, frequency_sensitivity=1.0)
    auto = svc.create_control(x["it"].id, "Automation", implementation_cost=30_000, annual_cost=10_000,
                              driver_id=d.id, driver_reduction=0.5)
    return {**x, "driver": d, "auto": auto}


def test_control_through_a_driver_helps_every_driven_risk(svc):
    build_with_driver(svc)
    v = {c["name"]: c for c in svc.control_values()["controls"]}
    auto = v["Automation"]
    # A 100k -> 50k, B 50k -> 25k: no direct link to either risk
    assert auto["benefit"] == pytest.approx(75_000) and auto["risk_count"] == 2
    assert auto["driver"]["name"] == "Hygiene" and auto["p99_without"] > auto["p99_with"]


def test_plan_and_implement_through_a_driver(svc):
    x = build_with_driver(svc)
    p = svc.investment_plan(1_000_000)
    names = [c["name"] for c in p["chosen"]]
    assert names[0] == "Automation" and p["chosen"][0]["via_driver"] == "Hygiene"
    # Cheap on top of the halved driver: A 50k -> 25k
    assert next(c for c in p["chosen"] if c["name"] == "Cheap")["benefit"] == pytest.approx(25_000)
    svc.implement_control(x["auto"].id)
    assert svc.get_driver(x["driver"].id).level == pytest.approx(0.5)
    v = {c["name"]: c for c in svc.control_values()["controls"]}
    assert v["Automation"]["status"] == "IMPLEMENTED" and v["Automation"]["benefit"] == pytest.approx(75_000)


def test_driver_reduction_validation(svc):
    it = svc.create_business_unit("IT")
    d = svc.create_driver("D")
    with pytest.raises(ValidationError):
        svc.create_control(it.id, "X", driver_reduction=0.3)
    with pytest.raises(ValidationError):
        svc.create_control(it.id, "Y", driver_id=d.id, driver_reduction=0.95)


def _eal(svc, risk_id):
    from riskmesh.domain import risk_model as rm
    r = svc.get_risk(risk_id)
    return rm.expected_annual_loss(r.residual_frequency or r.frequency, r.residual_impact or r.impact)


def test_the_risk_follows_a_control_whose_effect_was_built_in():
    """A failed test (a failure rate), a retired control and a deleted one move the residual."""
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    r = svc.create_risk(bu.id, "Q", {"type": "poisson", "rate": 1.0},
                        {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6})
    start = _eal(svc, r.id)
    c = svc.create_control(bu.id, "MFA", risk_ids=[r.id], frequency_reduction=0.6, impact_reduction=0.2)
    svc.implement_control(c.id)
    assert _eal(svc, r.id) == pytest.approx(start * 0.4 * 0.8, rel=1e-6)
    assert svc.get_control(c.id).built_in["risk_ids"] == [r.id]
    svc.update_control(c.id, failure_rate=0.5)                     # works half the time: half the effect
    assert _eal(svc, r.id) == pytest.approx(start * 0.7 * 0.9, rel=1e-6)
    svc.update_control(c.id, description="no change to the effect")
    assert _eal(svc, r.id) == pytest.approx(start * 0.7 * 0.9, rel=1e-6)
    svc.update_control(c.id, implementation_status="RETIRED")
    assert _eal(svc, r.id) == pytest.approx(start, rel=1e-6) and svc.get_control(c.id).built_in == {}
    svc.update_control(c.id, implementation_status="IMPLEMENTED")   # by hand: the estimate is the expert's
    assert _eal(svc, r.id) == pytest.approx(start, rel=1e-6)
    edr = svc.create_control(bu.id, "EDR", risk_ids=[r.id], frequency_reduction=0.5)
    svc.implement_control(edr.id)
    svc.delete_control(edr.id)
    assert _eal(svc, r.id) == pytest.approx(start, rel=1e-6)
    reasons = [e.reason or "" for e in svc.list_audit(entity_type="risk")]
    assert any("is no longer implemented: its effect is taken out" in x for x in reasons)
    assert svc.verify_audit()["ok"]


def test_a_control_partly_in_place_keeps_its_share_when_it_moves():
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    r = svc.create_risk(bu.id, "Q", {"type": "poisson", "rate": 1.0},
                        {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6})
    start = _eal(svc, r.id)        # with half of the control in place already
    c = svc.create_control(bu.id, "Patching", risk_ids=[r.id], frequency_reduction=0.6,
                           implementation_status="IN_PROGRESS", in_place=0.5)
    svc.implement_control(c.id)
    assert _eal(svc, r.id) == pytest.approx(start * 0.4 / 0.7, rel=1e-6)      # only the rest
    svc.update_control(c.id, implementation_status="RETIRED")
    assert _eal(svc, r.id) == pytest.approx(start, rel=1e-6)


def test_a_method_risk_loses_the_adjustment_of_a_retired_control():
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    r = svc.create_risk(bu.id, "FAIR", method="fair", method_inputs={
        "tef": {"min": 2, "mode": 6, "max": 20}, "vulnerability": {"min": 0.01, "mode": 0.03, "max": 0.1},
        "primary_loss": {"min": 3e5, "mode": 1.5e6, "max": 8e6}})
    before = _eal(svc, r.id)
    c = svc.create_control(bu.id, "MFA on VPN", risk_ids=[r.id], frequency_reduction=0.7)
    svc.implement_control(c.id)
    assert _eal(svc, r.id) == pytest.approx(before * 0.3, rel=1e-3)
    svc.update_control(c.id, implementation_status="RETIRED")
    assert c.id not in svc.get_risk(r.id).method_adjustments
    assert _eal(svc, r.id) == pytest.approx(before, rel=1e-3)


def test_estimates_after_controls_that_the_controls_do_not_explain_are_listed():
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    spec = {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e6}
    fits = svc.create_risk(bu.id, "Fits", {"type": "poisson", "rate": 1.0}, spec,
                           residual_frequency={"type": "poisson", "rate": 0.5})
    too_low = svc.create_risk(bu.id, "Too low", {"type": "poisson", "rate": 1.0}, spec,
                              residual_frequency={"type": "poisson", "rate": 0.1})
    nothing = svc.create_risk(bu.id, "No control", {"type": "poisson", "rate": 1.0}, spec,
                              residual_frequency={"type": "poisson", "rate": 0.5})
    svc.create_control(bu.id, "Half", risk_ids=[fits.id, too_low.id], frequency_reduction=0.5,
                       implementation_status="IMPLEMENTED")
    rows = {r["risk"]: r for r in svc.residual_consistency()}
    assert set(rows) == {"Too low", "No control"}
    assert rows["Too low"]["verdict"] == "lower" and rows["Too low"]["ratio"] == pytest.approx(0.2)
    assert rows["No control"]["verdict"] == "no_control"
    half = svc.list_controls()[0]
    svc.update_control(half.id, failure_rate=0.5)        # a failed test: "Fits" is now too low as well
    assert {r["risk"] for r in svc.residual_consistency()} == {"Too low", "No control", "Fits"}
    todo = svc.role_dashboard("risk_manager")["tables"][0]["rows"]
    assert ["Lower after controls than its controls explain", "Too low", "IT"] in todo
    assert nothing.id



def test_the_plan_ranks_by_net_saving_per_krone_and_says_what_a_larger_budget_buys():
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    a = svc.create_risk(bu.id, "A", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 100_000})
    # Small saves a little more per krone of its own cost than Big's net, but Big is the better buy overall
    svc.create_control(bu.id, "Poor", risk_ids=[a.id], annual_cost=40_000, frequency_reduction=0.3)  # 30k vs 40k
    svc.create_control(bu.id, "Big", risk_ids=[a.id], implementation_cost=300_000, lifetime_years=3,
                       frequency_reduction=0.9)                                                        # 90k vs 100k
    svc.create_control(bu.id, "Small", risk_ids=[a.id], annual_cost=10_000, frequency_reduction=0.2)  # 20k vs 10k
    p = svc.investment_plan(100_000)
    assert [c["name"] for c in p["chosen"]] == ["Small"]
    reasons = {x["name"]: x["reason"] for x in p["left_out"]}
    assert reasons == {"Big": "costs more a year than it saves", "Poor": "costs more a year than it saves"}
    big = next(c for c in svc.list_controls() if c.name == "Big")
    svc.update_control(big.id, implementation_cost=150_000)                                     # Big: 90k vs 50k
    p = svc.investment_plan(100_000)
    assert [c["name"] for c in p["chosen"]] == ["Small"]
    assert "Big saves" in p["over_budget_but_worth_it"] and "160,000" in p["over_budget_but_worth_it"]


def test_implemented_controls_are_worth_no_more_than_the_estimate_after_controls_removes(svc):
    """Two controls of 50% each on a risk whose estimate after controls is only 20% lower: together they are
    worth the 20%, shared in proportion; a planned control and a risk without such an estimate are not limited."""
    it = svc.create_business_unit("IT")
    r = svc.create_risk(it.id, "R", {"type": "poisson", "rate": 1.0}, FIXED,
                        residual_frequency={"type": "poisson", "rate": 0.8})           # 100k -> 80k
    one = svc.create_control(it.id, "One", implementation_status="IMPLEMENTED", risk_ids=[r.id],
                             annual_cost=1_000, frequency_reduction=0.5)
    two = svc.create_control(it.id, "Two", implementation_status="IMPLEMENTED", risk_ids=[r.id],
                             annual_cost=1_000, frequency_reduction=0.25)
    plain = svc.create_risk(it.id, "Plain", {"type": "poisson", "rate": 1.0}, FIXED)
    three = svc.create_control(it.id, "Three", implementation_status="IMPLEMENTED", risk_ids=[plain.id],
                               frequency_reduction=0.5)
    planned = svc.create_control(it.id, "Planned", risk_ids=[r.id], annual_cost=1_000, frequency_reduction=0.5)
    v = {c["id"]: c for c in svc.control_values(tail=False)["controls"]}
    assert v[one.id]["benefit"] + v[two.id]["benefit"] == pytest.approx(20_000)
    assert v[one.id]["benefit"] / v[two.id]["benefit"] == pytest.approx(
        v[one.id]["benefit_unlimited"] / v[two.id]["benefit_unlimited"])
    assert v[one.id]["limited_by_residual"] == ["R"] and "residual check" in v[one.id]["limit_note"]
    assert v[one.id]["net_benefit"] == pytest.approx(v[one.id]["benefit"] - v[one.id]["annualised_cost"])
    assert "limited_by_residual" not in v[three.id] and "limited_by_residual" not in v[planned.id]


def test_the_plan_can_spend_the_rest_of_the_budget_on_the_appetite():
    """A control that costs more than it saves but keeps the appetite: chosen only when asked, and says why."""
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    a = svc.create_risk(bu.id, "A", {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": 100_000})
    svc.create_appetite("No more than 30% chance of a loss above 50k", [{"loss": 50_000, "probability": 0.3}])
    svc.create_control(bu.id, "Costly", risk_ids=[a.id], annual_cost=90_000, frequency_reduction=0.8)  # 80k vs 90k
    svc.create_control(bu.id, "Useless", risk_ids=[a.id], annual_cost=1_000, frequency_reduction=0.01)
    p = svc.investment_plan(200_000)
    assert "Costly" not in [c["name"] for c in p["chosen"]] and p["within_appetite_after"] is False
    p = svc.investment_plan(200_000, for_appetite=True)
    costly = next(c for c in p["chosen"] if c["name"] == "Costly")
    assert costly["reason"] == "appetite" and costly["net_benefit"] < 0
    assert p["within_appetite_after"] is True and "closest to it per krone" in p["note"]
    # Costly is not within the budget: what is, brings it a little closer, and the appetite is still breached
    p = svc.investment_plan(50_000, for_appetite=True)
    assert [c["name"] for c in p["chosen"]] == ["Useless"] and p["chosen"][0]["reason"] == "appetite"
    assert p["within_appetite_after"] is False
