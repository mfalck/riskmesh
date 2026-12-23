"""What the independent reviews called minor: one test for each change of behaviour. Invented data only."""

import numpy as np
import pytest

from riskmesh.domain import insurance, kri, modelcard, risk_model
from riskmesh.gui import i18n
from riskmesh.services import RiskService
from riskmesh.services.integration import sync
from riskmesh.storage import MemoryRepository
from tests.test_integration import SUP, contractmesh

ONCE = {"type": "poisson", "rate": 1.0}


def fixed(value):
    return {"dist": "fixed", "value": value}


@pytest.fixture
def world():
    svc = RiskService(MemoryRepository())
    return svc, svc.create_business_unit("Group")


def scan(heading, *severities):
    rows = "\n".join(f"srv{i},Flaw {i},{s}" for i, s in enumerate(severities))
    return [v["severity"] for v in kri.parse_scan(f"Host,Title,{heading}\n{rows}\n".encode(), "scan.csv")]


def test_a_whole_cvss_score_is_not_a_qualys_level():
    assert scan("Severity", 5, 4, 1) == ["CRITICAL", "HIGH", "INFO"]                # Qualys levels
    assert scan("CVSS", 5, 4, 1) == ["MEDIUM", "MEDIUM", "LOW"]                     # the heading says it
    assert scan("Severity", 5, 9.8, 7, 10) == ["MEDIUM", "CRITICAL", "HIGH", "CRITICAL"]   # its neighbours do
    assert kri.severity("7") == "HIGH"
    for wrong in ("11", "-1"):
        with pytest.raises(ValueError, match="0-10"):
            kri.severity(wrong)


def test_a_control_on_a_likely_event_says_its_value_is_a_lower_bound(world):
    svc, unit = world
    risks = [svc.create_risk(unit.id, n, frequency={"type": "bernoulli", "p": p}, impact=fixed(100.0))
             for n, p in (("Likely", 0.6), ("Seldom", 0.1))]
    svc.create_control(unit.id, "Half", risk_ids=[r.id for r in risks], implementation_status="IMPLEMENTED",
                       frequency_reduction=0.5)
    c, = svc.control_values()["controls"]
    assert "Likely would happen more than once a year" in c["probability_note"] and "Seldom" not in c["probability_note"]


def test_the_p99_without_a_control_is_no_worse_than_before_all_controls(world):
    svc, unit = world
    r = svc.create_risk(unit.id, "Fraud", frequency=ONCE, impact=fixed(100.0), residual_frequency=ONCE,
                        residual_impact=fixed(90.0))
    for name in ("One", "Two"):
        svc.create_control(unit.id, name, risk_ids=[r.id], implementation_status="IMPLEMENTED", impact_reduction=0.5)
    for c in svc.control_values()["controls"]:
        assert c["benefit"] == pytest.approx(5.0)
        assert c["p99_without_unlimited"] == pytest.approx(720) and c["p99_without"] == pytest.approx(400)
        assert c["p99_with"] == pytest.approx(360) and "So is what it takes off the P99" in c["limit_note"]


def test_the_plan_for_the_appetite_also_pays_for_an_objective(world):
    svc, unit = world
    r = svc.create_risk(unit.id, "Outage", frequency={"type": "bernoulli", "p": 0.5}, impact=fixed(1_000.0))
    svc.create_appetite("Group", [{"loss": 1e6, "probability": 0.01}])
    goal = svc.create_objective("Open every day", tolerance_loss=500, tolerance_probability=0.1)
    svc.update_risk(r.id, objective_ids=[goal.id])
    svc.create_control(unit.id, "Second line", risk_ids=[r.id], implementation_status="PLANNED",
                       frequency_reduction=0.9, annual_cost=2_000)      # costs more than it saves
    assert svc.investment_plan(1e6)["chosen"] == []
    plan = svc.investment_plan(1e6, for_appetite=True)
    assert [(s["name"], s["reason"]) for s in plan["chosen"]] == [("Second line", "appetite")]
    assert plan["within_appetite_after"]


def test_who_must_be_told_does_not_depend_on_how_long_it_lasts(world):
    svc, unit = world
    s = svc.create_service(unit.id, "Portal", outage_cost_per_hour=1)
    svc.create_customer("Slow", service_ids=[s.id], notification_hours=24)
    svc.create_customer("Fast", service_ids=[s.id], notification_hours=4)
    svc.create_customer("None", service_ids=[s.id])
    for hours in (1, 30):
        assert svc.stress_test(hours, service_id=s.id)["notify_within"] == [
            {"customer": "Fast", "hours": 4}, {"customer": "Slow", "hours": 24}]


def test_a_driver_of_the_loss_lengthens_the_outage_as_a_control_shortens_it(world):
    svc, unit = world
    s = svc.create_service(unit.id, "Portal", outage_cost_per_hour=100)
    r = svc.create_risk(unit.id, "Outage", frequency=ONCE, impact=fixed(1_000.0), service_ids=[s.id],
                        outage_hours=fixed(10.0))
    d = svc.create_driver("Load")
    svc.create_driver_effect(d.id, r.id, frequency_sensitivity=0, impact_sensitivity=1)
    before = svc.simulation_report()["total"]["mean"]
    svc.update_driver(d.id, level=0.5)
    assert before == pytest.approx(2_000) and svc.simulation_report()["total"]["mean"] == pytest.approx(1_000)


def test_a_supplier_that_is_backed_up_everywhere_is_linked(world):
    svc, unit = world
    a, b, loose = (svc.create_supplier(n) for n in ("A", "B", "Loose"))
    svc.create_service(unit.id, "Portal", supplier_ids=[a.id, b.id], redundant_supplier_ids=[a.id, b.id])
    assert [f["name"] for f in svc.third_party_findings() if f["finding"] == "Not linked to any service"] == ["Loose"]
    assert loose.name == "Loose"


def test_a_synced_change_says_which_entry_of_the_other_log_it_is_from(world):
    svc, unit = world
    app = contractmesh()
    app.routes["/api/v1/audit-log/verify"] = {"ok": True, "entries": 41, "head_seq": 41, "head_hash": "ab"}
    sync(svc, "https://contractmesh.test", None, {"ContractMesh": app}, unit_id=unit.id)
    entry = next(e for e in svc.list_audit() if e.entity_id == SUP)
    assert entry.reason == "From ContractMesh, as of entry 41 of its audit log"


def test_the_tail_average_is_of_the_worst_years_only(world):
    svc, unit = world
    svc.create_risk(unit.id, "Seldom", frequency={"type": "bernoulli", "p": 0.005}, impact=fixed(1_000.0))
    a = svc.approximate_total(n_trials=20_000)["monte_carlo"]
    total = svc.simulate(20_000, 42).total_losses()
    assert a["p99"] == 0 and a["tvar99"] == pytest.approx(risk_model.loss_statistics(total)["tvar99"])
    assert a["tvar99"] > 5 * float(total.mean())        # it was the average of all years, as the P99 is 0


def test_a_simulation_gives_the_same_figures_twice(world):
    svc, unit = world
    svc.create_risk(unit.id, "Fraud", frequency=ONCE, impact=fixed(1.0))
    one, two = svc.simulate(), svc.simulate()
    assert len(one.total_losses()) == 50_000 and np.array_equal(one.total_losses(), two.total_losses())


def test_a_low_score_that_hides_a_disaster_says_so(world):
    svc, unit = world
    seldom, often = {"type": "poisson", "rate": 0.01}, {"type": "poisson", "rate": 3.0}
    for name, f, loss in (("Fire", seldom, 5e6), ("Bulb", seldom, 100.0), ("Often", often, 5e6)):
        svc.create_risk(unit.id, name, frequency=f, impact=fixed(loss))
    assert {r["name"]: r["scores"]["residual"]["rare_severe"] for r in svc.list_risk_views()} == \
        {"Fire": True, "Bulb": False, "Often": False}


def test_the_premium_is_a_cost_that_can_break_the_appetite():
    risks = {"a": (ONCE, fixed(100.0))}
    policy = {"id": "p", "name": "Cover", "risk_ids": ["a"], "deductible": 10.0, "limit": None,
              "aggregate_deductible": None, "aggregate_limit": None, "premium": 80.0}
    from riskmesh.domain import analytic
    a = {"id": "x", "name": "Group", "points": [{"loss": 75.0, "probability": 0.05}]}
    row, = insurance.analytic_block(risks, [policy], analytic.annual_loss, appetites=[a])["appetite"]
    assert not row["breached"] and row["breached_with_premium"]


def test_the_report_explains_a_p90_of_0_and_has_one_expected_loss_per_risk(world):
    svc, unit = world
    svc.create_risk(unit.id, "Fire", frequency={"type": "poisson", "rate": 0.02}, impact=fixed(5e6))
    svc.create_risk(unit.id, "Fraud", frequency=ONCE, impact=fixed(1_000.0))
    d = svc.management_report(language="da")
    fire = next(r for r in d["top_risks"] if r["name"] == "Fire")
    assert fire["p90"] == 0 and fire["chance"] == pytest.approx(0.0198, abs=1e-3)
    assert {r["name"]: r["mean"] for r in d["tail"]}["Fire"] == fire["mean"]
    assert any(line.startswith("Én risiko står for halvdelen") for line in d["summary"])
    assert svc.management_report_docx(language="da")[:2] == b"PK"


def test_every_condition_of_the_model_card_has_a_danish_text():
    facts = {
        "inputs": {"share_of_expected_loss": {"judgement": 0.9}, "old": 1, "risks": 7, "without_owner": 2,
                   "implausible": ["'X': 9,999 events a year."]},
        "governance": {}, "non_monetary": 2, "run": {"stale": True, "number": 4},
        "method": {"dependence": "3 pairs", "dependence_included": False},
        "outcomes": {"last_check": {"period": "2025", "summary": "s", "frequency": "more_than_expected", "weak": True}},
        "checks": {"bounds": {"position": 0.5, "steady": False},
                   "uncertainty": {"figures": {"p99": {"p5": 1e6, "p95": 2e6}},
                                   "appetite": [{"name": "Group", "share_breached": 0.5}]}}}
    calm = {**facts, "inputs": {**facts["inputs"], "share_of_expected_loss": {}}, "checks": {},
            "method": {"dependence": "3 pairs", "dependence_included": True,
                       "copula": {"applies": True, "copula": "t", "name": "t-copula",
                                  "reach": {"risks": 2, "of": 7, "share_of_expected_loss": 0.4}}},
            "outcomes": {"last_check": {"period": "2025", "summary": "s", "frequency": "as_expected"}}}
    texts = [x for f in (facts, calm, {**facts, "outcomes": {}}) for part in modelcard.conditions(f).values() for x in part]
    assert len(set(texts)) > 18
    assert [x for x in texts if i18n.translated(x, "da") == x] == []


def test_a_text_without_a_translation_stays():
    assert i18n.translated("Not a text of the application", "da") == "Not a text of the application"
    assert i18n.translated("Design", "xx") == "Design"
