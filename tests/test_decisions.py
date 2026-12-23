"""Decision insight: what controls are worth and what to fund (all backends for the service parts)."""

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import decisions as dec
from riskmesh.domain.errors import ConflictError, ValidationError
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
    # a named distribution scales by its location and scale; one that is not known does not
    assert dec.scale_impact({"dist": "gamma", "params": {"a": 2, "scale": 1000, "loc": 10}}, 0.5) == \
        {"dist": "gamma", "params": {"a": 2, "scale": 500, "loc": 5}}
    assert dec.scale_impact({"dist": "expon", "params": {}}, 0.5)["params"] == {"loc": 0, "scale": 0.5}
    assert dec.scale_impact({"dist": "unknown"}, 0.5) is None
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


def _contradicted():
    """A risk whose estimate after controls is far below what its one control explains, and a planned control on it."""
    svc = RiskService(MemoryRepository(), actor="anna")
    bu = svc.create_business_unit("IT")
    r = svc.create_risk(bu.id, "Too low", {"type": "poisson", "rate": 1.0}, {"dist": "uniform", "min": 1e5, "max": 2e5},
                        residual_frequency={"type": "poisson", "rate": 0.1})
    svc.create_control(bu.id, "Half", risk_ids=[r.id], frequency_reduction=0.5, implementation_status="IMPLEMENTED")
    svc.create_control(bu.id, "Next", risk_ids=[r.id], frequency_reduction=0.5, implementation_status="PLANNED",
                       annual_cost=100)
    return svc, r


def test_the_figures_say_that_they_rest_on_an_estimate_the_controls_contradict():
    svc, r = _contradicted()
    v = svc.control_values()
    assert [x["risk"] for x in v["contradicted_residuals"]] == ["Too low"]
    assert all(c["rests_on_contradicted"] == ["Too low"] for c in v["controls"])
    plan = svc.investment_plan(1000)
    assert plan["contradicted_residuals"] and plan["chosen"][0]["rests_on_contradicted"] == ["Too low"]
    data = svc.management_report()
    assert data["contradicted"][0]["reason"] is None
    assert any("nobody has explained" in x for x in data["summary"])


def test_an_explained_estimate_is_no_longer_a_contradiction_until_it_moves():
    svc, r = _contradicted()
    with pytest.raises(ValidationError, match="Say why"):
        svc.explain_residual(r.id, "  ")
    before = _eal(svc, r.id)
    svc.explain_residual(r.id, "The network was split, which is not a control here")
    assert _eal(svc, r.id) == before
    row = svc.residual_consistency()[0]
    assert row["explained"]["by"] == "anna" and not svc.contradicted_residuals()
    assert svc.control_values()["contradicted_residuals"] == []
    assert not any("contradict" in x for x in svc.management_report()["summary"])
    assert svc.management_report()["contradicted"][0]["reason"].startswith("The network")
    svc.update_risk(r.id, residual_frequency={"type": "poisson", "rate": 0.05})   # an explanation is of its figures
    assert list(svc.contradicted_residuals()) == [r.id]
    half = next(c for c in svc.list_controls() if c.name == "Half")
    svc.update_control(half.id, frequency_reduction=0.95)                         # nothing to explain now
    with pytest.raises(ValidationError, match="nothing to explain"):
        svc.explain_residual(r.id, "Because")


def test_a_period_is_not_closed_on_a_contradicted_estimate_when_that_is_required():
    svc, r = _contradicted()
    svc.residual_check = "require"
    with pytest.raises(ConflictError, match="contradict the estimate after controls of 'Too low'"):
        svc.close_period("2025")
    svc.explain_residual(r.id, "The network was split")
    assert svc.close_period("2025").status == "closed"
    svc.reopen_period("2025", "test")
    svc.update_risk(r.id, residual_frequency={"type": "poisson", "rate": 0.01})
    svc.residual_check = "warn"                                                   # the default: it is only shown
    assert svc.close_period("2025").status == "closed"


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


# -- insurance in the plan, and controls that do less than was thought ------------------------------------------

def _insured():
    """One loss of 1m a year, one planned control, and proposals to insure it."""
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    a = svc.create_risk(bu.id, "A", {"type": "bernoulli", "p": 0.2}, {"dist": "fixed", "value": 1_000_000})
    svc.create_control(bu.id, "Half", risk_ids=[a.id], annual_cost=30_000, frequency_reduction=0.5)   # saves 100k
    return svc, bu, a


def test_a_proposed_policy_is_chosen_only_when_asked_for():
    svc, bu, a = _insured()
    svc.create_policy("Cheap", [a.id], deductible=200_000, premium=50_000, status="PROPOSED")   # recovers 160k
    svc.create_policy("Dear", [a.id], premium=190_000, status="PROPOSED")                        # recovers 200k
    plain = svc.investment_plan(500_000)
    assert [x["name"] for x in plain["chosen"]] == ["Half"]
    p = svc.investment_plan(500_000, include_insurance=True)
    first = p["chosen"][0]
    # Half: (100k - 30k) / 30k = 2.33 per krone; Cheap: (160k - 50k) / 50k = 2.2
    assert (first["name"], first["kind"]) == ("Half", "control")
    second = p["chosen"][1]
    assert (second["name"], second["kind"]) == ("Cheap", "insurance")
    assert second["benefit"] == pytest.approx(80_000, rel=1e-6) and second["net_benefit"] == pytest.approx(30_000, rel=1e-5)
    left = {x["name"]: x["reason"] for x in p["left_out"]}
    assert left["Dear"] == "covers the same risks as 'Cheap'"
    assert p["insurance"]["premium"] == 50_000 and p["spent"] == 80_000
    assert p["insurance"]["after"]["net"]["mean"] == pytest.approx(20_000, rel=1e-6)             # 0.1 * 200k
    assert "Cheap" not in [x["name"] for x in p["insurance"]["alternatives"]]


def test_a_control_does_not_save_what_the_insurer_would_have_paid():
    svc, bu, a = _insured()
    svc.create_policy("In force", [a.id], deductible=200_000, premium=50_000)
    assert svc.investment_plan(500_000)["chosen"][0]["benefit"] == pytest.approx(100_000)
    p = svc.investment_plan(500_000, include_insurance=True)       # of 100k, the insurer would have paid 80k
    assert p["chosen"] == [] and p["left_out"][0]["net_benefit"] == pytest.approx(-10_000, rel=1e-5)


def test_a_policy_that_takes_the_place_of_the_cover_in_force_costs_the_difference():
    svc, bu, a = _insured()
    svc.create_policy("Old", [a.id], deductible=500_000, premium=60_000)                         # recovers 100k
    svc.create_policy("New", [a.id], deductible=100_000, premium=90_000, status="PROPOSED")     # recovers 180k
    p = svc.investment_plan(35_000, include_insurance=True)
    new = p["chosen"][0]
    assert new["name"] == "New" and new["replaces"] == ["Old"]
    assert new["first_year_cost"] == 30_000 and new["net_benefit"] == pytest.approx(50_000, rel=1e-5)
    assert p["insurance"]["premium"] == 90_000


def test_insurance_can_be_what_keeps_the_appetite():
    svc, bu, a = _insured()
    svc.create_policy("Tail", [a.id], deductible=200_000, premium=170_000, status="PROPOSED")   # recovers 160k
    svc.create_appetite("At most 5% chance of losing 500k", [{"loss": 500_000, "probability": 0.05}])
    svc.create_appetite("The unit's", [{"loss": 500_000, "probability": 0.05}], business_unit_id=bu.id)
    assert not svc.investment_plan(500_000, for_appetite=True)["within_appetite_after"]
    assert not svc.investment_plan(500_000, include_insurance=True)["within_appetite_after"]
    p = svc.investment_plan(500_000, for_appetite=True, include_insurance=True)
    tail = next(x for x in p["chosen"] if x["name"] == "Tail")
    assert tail["reason"] == "appetite" and tail["net_benefit"] < 0
    assert p["within_appetite_after"] and len(p["after"]["appetite"]) == 2


def test_the_plan_says_what_is_left_if_the_controls_do_half_of_what_is_stated():
    svc, bu, a = _insured()
    svc.create_control(bu.id, "Thin", risk_ids=[a.id], annual_cost=40_000, frequency_reduction=0.5)   # 50k left to save
    p = svc.investment_plan(500_000)
    steps = {x["name"]: x for x in p["chosen"]}
    assert steps["Half"]["break_even"] == pytest.approx(0.3) and steps["Thin"]["break_even"] == pytest.approx(0.8)
    h = p["half_effect"]
    assert h["benefit"] == pytest.approx(200_000 * (1 - 0.75 ** 2))
    assert h["net_benefit"] == pytest.approx(h["benefit"] - 70_000)
    assert h["no_longer_pays"] == ["Thin"]


def test_the_plan_finds_the_set_that_keeps_the_appetite_and_says_what_it_takes():
    """What pays best per krone uses the budget up and does not keep the appetite; another set does both."""
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    a = svc.create_risk(bu.id, "A", {"type": "bernoulli", "p": 0.1}, {"dist": "fixed", "value": 1_000_000})
    b = svc.create_risk(bu.id, "B", {"type": "bernoulli", "p": 0.5}, {"dist": "fixed", "value": 100_000})
    svc.create_appetite("At most 5% above 500k", [{"loss": 500_000, "probability": 0.05}])
    svc.create_control(bu.id, "Quick win", risk_ids=[b.id], annual_cost=10_000, frequency_reduction=0.8)   # +30k
    svc.create_control(bu.id, "Cluster", risk_ids=[a.id], annual_cost=60_000, frequency_reduction=0.7)     # +10k
    p = svc.investment_plan(65_000, for_appetite=True)
    assert [c["name"] for c in p["chosen"]] == ["Cluster"] and p["within_appetite_after"]
    assert p["spent"] == 60_000 and "Quick win" in [x["name"] for x in p["left_out"]]
    p = svc.investment_plan(20_000, for_appetite=True)
    assert not p["within_appetite_after"] and [c["name"] for c in p["chosen"]] == ["Quick win"]
    assert p["appetite_budget"]["budget"] == 60_000 and p["appetite_budget"]["names"] == ["Cluster"]


def test_a_control_is_also_valued_after_the_insurance_in_force():
    svc, bu, a = _insured()
    svc.create_policy("In force", [a.id], deductible=200_000, premium=50_000)
    v, = svc.control_values()["controls"]
    assert v["net_benefit"] == pytest.approx(70_000) and v["net_after_insurance"] == pytest.approx(-10_000, rel=1e-5)
    assert svc.management_report()["controls"] == []


def test_the_check_of_estimates_covers_outages_events_and_methods():
    svc = RiskService(MemoryRepository())
    bu = svc.create_business_unit("IT")
    service = svc.create_service(bu.id, "Portal", outage_cost_per_hour=10_000)
    loss = {"dist": "fixed", "value": 1_000.0}
    svc.create_risk(bu.id, "Outage", {"type": "poisson", "rate": 1.0}, loss, service_ids=[service.id],
                    outage_hours={"dist": "fixed", "value": 20.0}, residual_outage_hours={"dist": "fixed", "value": 5.0})
    svc.create_risk(bu.id, "Events", events=[{"name": "E", "frequency": {"type": "poisson", "rate": 1.0},
                                              "impact": loss, "residual_impact": {"dist": "fixed", "value": 100.0}}])
    svc.create_risk(bu.id, "Worse", {"type": "poisson", "rate": 1.0}, loss,
                    residual_frequency={"type": "poisson", "rate": 2.0})
    found = {r["risk"]: r for r in svc.residual_consistency()}
    assert found["Outage"]["verdict"] == "no_control" and found["Outage"]["before_controls"] == pytest.approx(201_000)
    assert found["Events"]["verdict"] == "no_control" and found["Worse"]["verdict"] == "above_before"
