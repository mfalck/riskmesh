"""What the independent reviews found significant: one test for each change of behaviour. Invented data only."""

from datetime import date, timedelta

import numpy as np
import pytest

from riskmesh.domain import backtest, calibration, decisions, kri, methods, risk_model
from riskmesh.domain.errors import ValidationError
from riskmesh.domain.models import AssuranceReport, Finding
from riskmesh.services import RiskService
from riskmesh.services import management_report as mr
from riskmesh.services.integration import owned_elsewhere, sync
from riskmesh.storage import MemoryRepository
from tests.test_integration import CTL, FND, RPT, SUP, assurancemesh, contractmesh

TODAY = date.today()
LOSS = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 400_000}
ONCE = {"type": "poisson", "rate": 1.0}


def ago(days):
    return (TODAY - timedelta(days=days)).isoformat()


@pytest.fixture
def world():
    svc = RiskService(MemoryRepository())
    return svc, svc.create_business_unit("Group")


# -- controls and decisions --------------------------------------------------------------------------

def test_a_test_with_a_sample_counts_by_its_items():
    assert kri.test_counts("PARTIAL", 40, 2, "OPERATING_EFFECTIVENESS") == (2, 40)
    assert kri.test_counts("PARTIAL", 40, 2, "DESIGN") == (0.5, 1)       # a design is one thing, not 40
    assert kri.test_counts("FAILED", None, None, None) == (1, 1)
    assert kri.test_counts("FAILED", 40, 0, None) == (1, 1)              # failed, whatever the count says


def test_a_finding_from_a_counted_test_is_not_a_second_failure(world):
    svc, unit = world
    c = svc.create_control(unit.id, "Backup", implementation_status="IMPLEMENTED")
    t = svc.create_control_event(c.id, ago(10), event_type="TEST", status="FAILED")
    before = svc.control_failure_rates()[0]
    svc.create_finding("Restore failed", ago(10), control_id=c.id, test_id=t.id)
    after = svc.control_failure_rates()[0]
    assert after["failure_rate"] == before["failure_rate"] and after["findings_from_tests"] == 1
    svc.create_finding("Another one", ago(9), control_id=c.id)
    assert svc.control_failure_rates()[0]["failure_rate"] > before["failure_rate"]


def test_a_control_works_on_any_named_distribution():
    gamma = {"dist": "gamma", "params": {"a": 2.0, "loc": 100.0, "scale": 1_000.0}}
    half = risk_model.build_impact_distribution(decisions.scale_impact(gamma, 0.5))
    assert half.mean() == pytest.approx(risk_model.build_impact_distribution(gamma).mean() / 2)


def test_the_plan_shows_the_tail_with_the_dependence_between_risks(world):
    svc, unit = world
    a, b = (svc.create_risk(unit.id, n, frequency=ONCE, impact=LOSS) for n in ("A", "B"))
    svc.create_control(unit.id, "MFA", risk_ids=[a.id], implementation_status="PLANNED", frequency_reduction=0.5,
                       annual_cost=1_000)
    p = svc.investment_plan(10_000)
    assert p["before"]["p99_dependent"] is None                          # independent: the exact figure is right
    svc.create_correlation(a.id, b.id, 0.9)
    p = svc.investment_plan(10_000)
    assert p["before"]["p99_dependent"] > p["before"]["p99"] and p["after"]["p99_dependent"] < p["before"]["p99_dependent"]


# -- the management report ---------------------------------------------------------------------------

def test_the_report_lists_what_needs_a_decision(world):
    svc, unit = world
    ann = svc.create_person("Ann Example")
    svc.create_risk(unit.id, "Fraud", frequency=ONCE, impact=LOSS)
    svc.create_appetite("Never", [{"loss": 1_000, "probability": 0.01}], owner_id=ann.id)
    svc.create_finding("Old finding", ago(90), due_at=ago(5), owner_id=ann.id)
    svc.create_finding("Not due", ago(90), due_at=ago(-5))
    d = svc.management_report()
    rows = {(x["kind"], x["name"]): x for x in d["decisions"]}
    assert set(rows) == {("d_appetite_outside", "Never"), ("d_finding", "Old finding"), ("d_owner", "Fraud")}
    assert rows["d_appetite_outside", "Never"]["owner"] == "Ann Example"
    assert rows["d_finding", "Old finding"]["due"] == ago(5)
    danish = svc.management_report_docx(language="da")
    assert danish[:2] == b"PK" and svc.management_report_pptx()[:2] == b"PK"


def test_the_report_says_what_a_failed_control_leaves_out(world):
    svc, unit = world
    r = svc.create_risk(unit.id, "Fraud", frequency=ONCE, impact=LOSS, residual_frequency={"type": "poisson", "rate": 0.5})
    c = svc.create_control(unit.id, "Two signatures", risk_ids=[r.id], implementation_status="IMPLEMENTED",
                           frequency_reduction=0.5, effectiveness_rating=4)
    svc.create_control_event(c.id, ago(20), event_type="TEST", status="PASSED")
    assert svc.management_report()["failed_controls"] == []
    svc.create_control_event(c.id, ago(5), event_type="TEST", status="FAILED")
    row, = svc.management_report()["failed_controls"]
    assert row["name"] == "Two signatures" and row["suggested"] > row["used"] and row["missing"] > 0


def test_head_offices_own_risks_have_a_row_so_the_units_add_up(world):
    svc, top = world
    north = svc.create_business_unit("North", parent_id=top.id)
    svc.create_risk(top.id, "Own", frequency=ONCE, impact={"dist": "fixed", "value": 100.0})
    svc.create_risk(north.id, "Theirs", frequency=ONCE, impact={"dist": "fixed", "value": 200.0})
    d = svc.management_report()
    assert [(u["name"], round(u["mean"])) for u in d["units"]] == [("North", 200), ("Group (own risks)", 100)]


def test_a_changed_limit_is_shown_with_who_moved_it(world):
    svc, unit = world
    r = svc.create_risk(unit.id, "Fraud", frequency=ONCE, impact=LOSS)
    a = svc.create_appetite("Board", [{"loss": 1_000_000, "probability": 0.01}])
    assert svc.management_report()["limits_changed"] == []
    svc.update_appetite(a.id, points=[{"loss": 1_000_000, "probability": 0.5}])
    svc.update_risk(r.id, frequency={"type": "poisson", "rate": 0.9})
    d = svc.management_report()
    row, = d["limits_changed"]
    assert row["name"] == "Board" and "1.0%" in row["was"] and "50.0%" in row["now"] and row["by"]
    assert d["estimates_changed"] == 1


def test_an_appetite_breached_more_often_than_not_is_not_merely_uncertain(world):
    svc, unit = world
    svc.create_risk(unit.id, "Fraud", frequency=ONCE, impact=LOSS)
    p99 = svc.simulation_report()["total"]["p99"]
    svc.create_appetite("Tight", [{"loss": p99 * 1.02, "probability": 0.01}])
    a, = svc.management_report()["appetite"]
    point, = a["points"]
    assert not a["breached"] and a["status"] == ("likely" if a["share_breached"] > 0.5 else "uncertain")
    assert point["with_uncertainty"] > point["actual"]      # what the estimates allow is worse than the estimates


def test_a_closing_on_old_data_needs_a_reason(world):
    svc, _ = world
    assert svc._check_sources("2026", None) == []           # nothing is kept elsewhere
    svc.owned = owned_elsewhere("https://contractmesh.test", None)
    with pytest.raises(ValidationError, match="Not fetched for more than"):
        svc._check_sources("2026", None)
    assert "ContractMesh" in svc._check_sources("2026", "The application is being moved")[0]
    sync(svc, "https://contractmesh.test", None, {"ContractMesh": contractmesh()}, unit_id=svc.list_business_units()[0].id)
    assert mr.stale_sources(svc) == [] and svc._check_sources("2026", None) == []


# -- suppliers and their reports -----------------------------------------------------------------------

def test_a_report_keeps_its_exceptions_and_its_finding_its_supplier(world):
    svc, unit = world
    app = assurancemesh()
    app.routes["/api/v1/reports"][0].update(exceptions=[{"control": "CC6.1", "text": "2 of 25 leavers kept access"}],
                                            user_entity_controls=["Review your users"])
    app.routes["/api/v1/findings"] = [{"id": FND, "key": "F-1", "title": "Leavers", "source": "ASSURANCE_REPORT",
                                       "severity": "HIGH", "state": "OPEN", "found_on": ago(3), "report_id": RPT}]

    def fetch():
        sync(svc, "https://contractmesh.test", "https://assurancemesh.test",
             {"ContractMesh": contractmesh(), "AssuranceMesh": app}, unit_id=unit.id)
    fetch()
    r = svc.repo.get(AssuranceReport, RPT)
    assert [(c["reference"], c["deviations"]) for c in r.controls] == [("CC6.1", 1)]
    assert svc.repo.get(Finding, FND).supplier_id == SUP
    # which control of ours does a CUEC is RiskMesh's own, and the next sync keeps it
    svc.owned = owned_elsewhere("https://contractmesh.test", "https://assurancemesh.test")
    svc.update_assurance_report(RPT, cuecs=[{"text": "Review your users", "control_ids": [CTL]}])
    fetch()
    assert svc.repo.get(AssuranceReport, RPT).cuecs[0]["control_ids"] == [CTL]


@pytest.mark.parametrize("fields, current", [
    ({"opinion": "unqualified", "report_type": "2"}, True), ({"opinion": "qualified", "report_type": "2"}, True),
    ({"opinion": "adverse", "report_type": "2"}, False), ({"opinion": None, "report_type": "2"}, False),
    ({"opinion": "unqualified", "report_type": "1"}, False)])
def test_only_a_report_that_gives_assurance_is_current(world, fields, current):
    svc, _ = world
    s = svc.create_supplier("Cloud One", tier="CRITICAL")
    svc._create(AssuranceReport, name="Report", supplier_id=s.id, period_end=ago(30), status="final", **fields)
    assert (svc.assurance_overview()["suppliers_without_current_report"] == []) is current
    assert not any("No certification" in f["finding"] for f in svc.third_party_findings())


def test_a_report_says_which_services_it_leaves_out(world):
    svc, unit = world
    s = svc.create_supplier("Cloud One")
    a, _ = (svc.create_service(unit.id, n, supplier_ids=[s.id]) for n in ("Portal", "Payroll"))
    svc._create(AssuranceReport, name="Report", supplier_id=s.id, period_end=ago(30), opinion="unqualified",
                service_ids=[a.id])
    assert "does not cover: Payroll" in svc.assurance_overview()["reports"][0]["issues"]


def test_a_backup_that_runs_on_the_other_one_or_shares_its_owner_is_named(world):
    svc, unit = world
    b = svc.create_supplier("B", parent_company="Example Group", country="DK")
    a = svc.create_supplier("A", subcontractor_ids=[b.id], parent_company="example group", country="DK")
    svc.create_service(unit.id, "Portal", supplier_ids=[a.id, b.id], redundant_supplier_ids=[a.id, b.id])
    c = svc.supplier_concentration()
    assert [x["subcontractor"] for x in c["shared_subcontractors"]] == ["B"]
    assert [x["service"] for x in c["same_group_backups"]] == ["Portal"]
    assert c["by_parent_company"][0]["suppliers"] == ["A", "B"] == c["by_country"][0]["suppliers"]
    assert any("immediate for Portal" in n for n in c["notes"])
    assert any("Backed up, but not how long" in f["finding"] for f in svc.third_party_findings())


def test_a_suppliers_risks_are_found_through_what_it_takes_down(world):
    svc, unit = world
    dc = svc.create_supplier("Datacentre")
    cloud = svc.create_supplier("Cloud", tier="CRITICAL", subcontractor_ids=[dc.id], exit_weeks=2, exit_cost=1_000.0)
    svc.create_service(unit.id, "Portal", supplier_ids=[cloud.id], outage_cost_per_hour=10)
    assert any("Critical supplier without a risk" in f["finding"] for f in svc.third_party_findings())
    svc.create_risk(unit.id, "Cloud down", frequency=ONCE, impact={"dist": "fixed", "value": 500.0},
                    supplier_ids=[cloud.id])
    rows = {x["name"]: x for x in svc.supplier_concentration()["suppliers"]}
    assert rows["Datacentre"]["risks"] == ["Cloud down"] == rows["Cloud"]["risks"]
    assert rows["Cloud"]["p99_of_its_risks"] == pytest.approx(2_000)      # 4 events: the P99 of a Poisson(1)
    assert rows["Cloud"]["exit_scenario"]["total"] == pytest.approx(2 * 168 * 10 + 1_000)
    found = [f["finding"] for f in svc.third_party_findings()]
    assert not any("Critical supplier without a risk" in f for f in found)
    assert any("no outage hours" in f for f in found)


# -- DORA and NIS2 -----------------------------------------------------------------------------------

def test_an_outage_affects_all_the_clients_of_its_service(world):
    svc, unit = world
    s = svc.create_service(unit.id, "Portal", criticality="CRITICAL")
    svc.create_customer("One", service_ids=[s.id], regulations=["DORA"])
    for i in range(19):
        svc.create_customer(f"Other {i}")
    svc.create_risk(unit.id, "Outage", frequency=ONCE, impact={"dist": "fixed", "value": 1.0}, service_ids=[s.id],
                    outage_hours={"dist": "fixed", "value": 3})
    d = svc.dora_major_incidents()
    row, = d["risks"]
    # 5% of all customers, but every one of the service's: with 3 hours down, two criteria
    assert row["client_share"] == pytest.approx(0.05) and row["share_of_events"] == 1.0
    assert "provider's perspective" in d["note"] and any("recurring" in x for x in d["not_modelled"])


def test_nis2_names_what_is_only_judged_by_its_amount(world):
    svc, unit = world
    svc.create_risk(unit.id, "Ransomware", frequency=ONCE, impact=LOSS, category="cyber")
    r = svc.significance_report(loss=1_000_000, hours=24)
    assert r["assessed_on_amount_only"] == ["Ransomware"] and "whichever is lower" in r["note"]


# -- the estimates ------------------------------------------------------------------------------------

def test_the_tail_check_rarely_cries_wolf_and_still_finds_a_heavier_tail():
    dist, rng = risk_model.build_impact_distribution(LOSS), np.random.default_rng(1)
    right = [calibration.fit_tail(LOSS, dist.rvs(size=50, random_state=rng))["verdict"] for _ in range(60)]
    assert sum(v in ("heavier", "lighter") for v in right) <= 12           # 5% each way; it was half of them
    low = {**LOSS, "p90": 130_000}
    wrong = [calibration.fit_tail(low, dist.rvs(size=100, random_state=rng))["verdict"] for _ in range(20)]
    assert wrong.count("heavier") >= 17


def test_a_kept_estimate_comes_back_when_the_years_pass_without_events(world):
    svc, unit = world
    r = svc.create_risk(unit.id, "Fraud", frequency={"type": "poisson", "rate": 2.0}, impact=LOSS, category="fraud")
    svc.create_observation(ago(1_500), "fraud", source="log")
    assert svc.calibration_check(r.id)["needs_review"]
    svc.keep_estimate(r.id, "We expect more")
    assert svc.calibration_check(r.id)["status"] == "kept"
    later = svc.calibration_check(r.id, today=TODAY + timedelta(days=400))
    assert later["needs_review"] and "more than a year ago" in later["reopened"]


def test_estimates_that_look_like_a_slip_are_named(world):
    svc, unit = world
    svc.create_risk(unit.id, "Wide", frequency=ONCE, impact={"dist": "lognorm_p10_p90", "p10": 1, "p90": 1e9})
    svc.create_risk(unit.id, "Gain", frequency=ONCE, impact={"dist": "norm", "params": {"loc": 10, "scale": 100}})
    said = " ".join(svc.model_card()["inputs"]["implausible"])
    assert "a few extreme losses decide it" in said and "'Gain': the loss per event before controls can be negative" in said


def test_an_unknown_amount_is_left_out_of_the_loss_test():
    f = [{"id": i, "name": i, "prob_any_loss": 0.5, "p90": 100.0, "p99": 1_000.0} for i in "abc"]
    r = backtest.evaluate(f, {"a": {"events": 1, "loss": 0.0, "unknown_loss": 1}, "b": {"events": 1, "loss": 500.0}})
    assert r["exceedance"]["p90"]["risks"] == 2 and r["exceedance"]["p90"]["left_out"] == 1
    assert r["exceedance"]["p90"]["observed"] == 1 and r["frequency"]["risks"] == 3
    both = backtest.pooled([r, r])
    assert both["years"] == 2 and both["p90"]["risks"] == 4 and both["frequency"]["observed"] == 4


def test_a_stress_says_how_much_it_reaches(world):
    svc, unit = world
    a, b, _ = (svc.create_risk(unit.id, n, frequency=ONCE, impact=LOSS) for n in "ABC")
    svc.create_correlation(a.id, b.id, 0.3)
    reach = svc.set_copula("t", 4)["reach"]
    assert (reach["risks"], reach["of"]) == (2, 3) and reach["share_of_expected_loss"] == pytest.approx(2 / 3)
    assert any("reaches only the 2 of 3" in c for c in svc.model_card()["conditions"]["cautions"])


def test_outages_are_calibrated_from_single_events_and_the_share_is_compared(world):
    svc, unit = world
    s = svc.create_service(unit.id, "Portal", outage_cost_per_hour=1)
    r = svc.create_risk(unit.id, "Outage", frequency=ONCE, impact=LOSS, category="outage", service_ids=[s.id],
                        outage_hours={"dist": "lognorm_p10_p90", "p10": 1, "p90": 10})
    for i, hours in enumerate((1, 2, 9, 0, 0, 0)):
        svc.create_observation(ago(100 - i), "outage", outage_hours=hours, loss=50_000)
    svc.create_observation(ago(50), "outage", count=40, outage_hours=3)
    svc.create_observation(ago(40), "outage", loss=70_000)
    c = svc.calibrate_risk(r.id)
    o = c["outage"]
    assert o["duration"]["observed"]["count"] <= 3 and "1 row(s) with several outages" in o["pooled_note"]
    assert "1 loss(es) without outage hours" in c["left_out_note"] and o["share"]["with_outage"] < o["share"]["events"]


def test_fair_controls_can_act_on_the_secondary_loss_and_the_shape_is_said():
    fair = methods.get("fair")
    r = {"min": 10_000, "mode": 50_000, "max": 500_000}
    given = {"tef": 1, "vulnerability": 0.5, "primary_loss": r, "secondary_probability": 0.4, "secondary_loss": r}
    x = fair.validate({**given, "residual_secondary_probability": 0.1})
    specs = fair.to_specs(x, None)
    assert specs["residual_impact"]["probability"] == 0.1 and specs["residual_impact"]["primary"] == specs["impact"]["primary"]
    assert "(lognormal tail)" in fair.summary(x)
    flat = fair.validate({**given, "primary_loss": {"min": 0, "mode": 0, "max": 500_000}})
    assert "bounded PERT, as the most likely value is at an end" in fair.summary(flat)
    with pytest.raises(ValueError, match="before controls too"):
        fair.validate({"tef": 1, "vulnerability": 0.5, "primary_loss": r, "residual_secondary_probability": 0.1})


def test_epss_counts_a_cve_once_however_many_hosts_have_it():
    hosts = [{"id": str(i), "cve": "CVE-2001-0001", "epss": 0.05} for i in range(100)]
    assert kri.expected_exploited(hosts) == pytest.approx(0.05)


def test_a_kri_that_replaces_a_controls_effect_says_so(world):
    svc, unit = world
    r = svc.create_risk(unit.id, "Breach", frequency=ONCE, impact=LOSS)
    d = svc.create_driver("Patching")
    svc.create_driver_effect(d.id, r.id)
    k = svc.create_kri("Patch age", "manual", green=10, red=50, driver_id=d.id, driver_at_green=0.5, driver_at_red=2.0)
    svc.create_kri_reading(k.id, ago(1), 30)
    assert svc.kri_overview(months=0)["driver_suggestions"][0]["note"] is None
    c = svc.create_control(unit.id, "Patch faster", implementation_status="PLANNED", driver_id=d.id,
                           driver_reduction=0.3)
    svc.implement_control(c.id)
    s, = svc.kri_overview(months=0)["driver_suggestions"]
    assert s["controls"] == ["Patch faster"] and "does not come on top" in s["note"]
