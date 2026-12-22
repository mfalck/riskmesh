"""A failover that fails, and one event on both of two suppliers that back each other up (invented data)."""

import json
import math

import numpy as np
import pytest

from riskmesh.domain import closing
from riskmesh.domain.consequences import Severity
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.services.significance import DoraThresholds, sampled_events
from riskmesh.storage import MemoryRepository

HOURS, FAILOVER, COST = 10.0, 2.0, 1_000.0


def world(q=0.3, both=False, rate=1.0, frequency=None, **service):
    """Portal on two clouds, and a risk on one of them (or both): `rate` events a year of 10 hours, no other loss."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    one, two = svc.create_supplier("Cloud One"), svc.create_supplier("Cloud Two")
    portal = svc.create_service(unit.id, "Portal", criticality="CRITICAL", supplier_ids=[one.id, two.id],
                                redundant_supplier_ids=[one.id, two.id],
                                **{"failover_hours": FAILOVER, "failover_failure": q,
                                   "outage_cost_per_hour": COST, **service})
    town = svc.create_customer("Town", service_ids=[portal.id], regulations=["DORA"], critical_function=True,
                               penalty_per_hour=100, penalty_grace_hours=4, own_loss_per_outage_hour=50)
    risk = svc.create_risk(unit.id, "Cloud outage", frequency=frequency or {"type": "poisson", "rate": rate},
                           impact={"dist": "fixed", "value": 0}, outage_hours={"dist": "fixed", "value": HOURS},
                           supplier_ids=[one.id, two.id] if both else [one.id])
    return svc, portal, town, risk


FULL = HOURS * COST + 6 * 100       # the whole outage: 10 hours, 6 of them beyond the customer's grace
BRIEF = FAILOVER * COST             # the failover: 2 hours, within the grace


def test_the_expected_loss_is_the_mixture_in_every_engine():
    svc, _, _, risk = world(q=0.3)
    expected = 0.3 * FULL + 0.7 * BRIEF
    exact = svc.simulation_report(engine="analytic")
    assert exact["total"]["mean"] == pytest.approx(expected, rel=1e-6)
    services, customers = exact["consequences"]["services"], exact["consequences"]["customers"]
    assert services[0]["mean"] == pytest.approx(0.3 * 10_000 + 0.7 * 2_000, rel=1e-6)
    assert customers[0]["mean"] == pytest.approx(0.3 * 600, rel=1e-6)
    assert services[0]["risk_count"] == 1       # two terms, one risk
    mc = svc.simulation_report(200_000, 3, engine="monte_carlo")
    sd = math.sqrt(0.3 * FULL ** 2 + 0.7 * BRIEF ** 2)      # of a year: sqrt(rate * E[X^2])
    assert mc["total"]["mean"] == pytest.approx(expected, abs=5 * sd / math.sqrt(200_000))
    sim = closing.Simulation(svc.engine_risks([svc.get_risk(risk.id)]), {}, True, [])
    sim.add_block(lambda: None)
    years = closing.BLOCK_YEARS     # read here: the tests use smaller blocks
    assert sim.report()["total"]["mean"] == pytest.approx(expected, abs=5 * sd / math.sqrt(years))
    assert sim.report()["consequences"]["customers"][0]["mean"] == \
        pytest.approx(180, abs=5 * math.sqrt(0.3) * 600 / math.sqrt(years))


def test_the_tail_has_the_failover_that_fails():
    # at most one event a year, with certainty: the year is the event, 5% of them the whole outage
    svc, *_ = world(q=0.05, frequency={"type": "bernoulli", "p": 1.0})
    total = svc.simulation_report(engine="analytic")["total"]
    assert total["p50"] == pytest.approx(BRIEF, rel=1e-3) and total["p99"] == pytest.approx(FULL, rel=1e-3)


@pytest.mark.parametrize("q,loss", [(None, BRIEF), (0.0, BRIEF), (1.0, FULL)])
def test_never_and_always(q, loss):
    svc, _, _, risk = world(q=q)
    terms = svc.consequence_terms(svc.get_risk(risk.id))
    assert all("when" not in t for t in terms)      # as before the field existed
    assert svc.simulation_report(engine="analytic")["total"]["mean"] == pytest.approx(loss, rel=1e-6)


def test_a_failover_that_takes_no_time_still_costs_when_it_fails():
    svc, *_ = world(q=0.3, failover_hours=None)
    assert svc.simulation_report(engine="analytic")["total"]["mean"] == pytest.approx(0.3 * FULL, rel=1e-6)


def test_a_risk_on_both_backups_takes_the_service_down():
    for q in (None, 0.3):
        svc, _, _, risk = world(q=q, both=True)
        assert svc.simulation_report(engine="analytic")["total"]["mean"] == pytest.approx(FULL, rel=1e-6)
        assert [t["cap"] for t in svc.consequence_terms(svc.get_risk(risk.id))] == [None, None]
    svc, _, _, risk = world(q=None, both=True, tolerance_hours=8)
    assert svc.impact_tolerance()["services"][0]["probability"] == pytest.approx(1 - math.exp(-1), rel=1e-9)
    svc.create_objective("Serve the citizens", service_ids=[svc.list_services()[0].id])
    assert next(iter(svc._threats().values())) == {risk.id: "suppliers that fail together"}


def test_two_failovers_in_one_event_share_the_draw():
    svc, portal, _, risk = world(q=0.3)
    s = svc.get_service(portal.id)
    svc.create_service(s.business_unit_id, "Archive", supplier_ids=s.supplier_ids,
                       redundant_supplier_ids=s.redundant_supplier_ids, failover_hours=1, failover_failure=0.1,
                       outage_cost_per_hour=500)
    sev = Severity.from_risk(svc.engine_risk(svc.get_risk(risk.id)), True)
    values, prob = sev.consequence_points()
    got = {round(v): p for v, p in zip(values, prob)}
    # both fail (0.1), only the portal's (0.2), neither (0.7)
    assert got == pytest.approx({round(FULL + 5_000): 0.1, round(FULL + 500): 0.2, round(BRIEF + 500): 0.7})
    losses, parts = sev.sample(200_000, np.random.default_rng(1))
    assert losses.mean() == pytest.approx(sev.consequence_mean(), rel=0.02)
    assert np.allclose(sum(parts.values()), losses)
    assert Severity(*json.loads(json.dumps([None, sev.duration, sev.terms, sev.share]))).mean() == \
        pytest.approx(sev.mean())


@pytest.mark.parametrize("frequency,none", [
    ({"type": "poisson", "rate": 2.0}, math.exp(-2 * 0.3)),
    ({"type": "bernoulli", "p": 0.4}, 1 - 0.4 * 0.3),
])
def test_the_impact_tolerance_counts_the_failover_that_fails(frequency, none):
    svc, *_ = world(q=0.3, frequency=frequency, tolerance_hours=8, rto_hours=1)
    row = svc.impact_tolerance()["services"][0]
    assert row["probability"] == pytest.approx(1 - none, rel=1e-9)
    assert row["risks"][0]["share_beyond"] == pytest.approx(0.3) and row["risks"][0]["failover_failure"] == 0.3
    events = frequency.get("rate") or frequency["p"]
    assert row["excess_hours_a_year"] == pytest.approx(events * 0.3 * (HOURS - 8))
    assert row["risks"][0]["share_beyond_rto"] == pytest.approx(1.0)       # the failover alone is beyond 1 hour


def test_the_stress_test_and_the_concentration_show_what_a_failed_failover_costs():
    svc, *_ = world(q=0.3)
    one = next(s for s in svc.list_suppliers() if s.name == "Cloud One")
    st = svc.stress_test(HOURS, supplier_id=one.id)
    assert (st["total"], st["total_if_failover_fails"]) == (pytest.approx(BRIEF), pytest.approx(FULL))
    c = svc.supplier_concentration(hours=HOURS)
    assert c["suppliers"][0]["outage_cost_if_failover_fails"] == pytest.approx(FULL)
    assert not any("always work" in n for n in c["notes"])
    svc.update_service(svc.list_services()[0].id, failover_failure=None)
    assert any("always work for Portal" in n for n in svc.supplier_concentration()["notes"])


def test_major_incidents_come_from_the_events_where_the_failover_fails():
    svc, _, town, risk = world(q=0.3)
    total, hours, u = sampled_events(svc.engine_risk(svc.get_risk(risk.id)), True)
    assert np.allclose(total, np.where(u < 0.3, FULL, BRIEF)) and (hours == HOURS).all()
    # only an outage longer than the failover counts here: it is the whole one, when the failover fails
    t = DoraThresholds(critical_downtime_hours=FAILOVER, hours=FAILOVER)
    row = svc.dora_major_incidents(thresholds=t)["risks"][0]
    assert row["share_of_events"] == pytest.approx(0.3, abs=0.02)
    provider = svc.dora_major_incidents(perspective="provider", thresholds=t)["customers"][0]
    assert provider["long_per_year"] == pytest.approx(0.3, abs=0.02)
    # the customer is down in every incident, if only for the failover
    assert provider["incidents_per_year"] == pytest.approx(1.0)


def test_the_time_a_failover_takes_is_downtime_in_every_classification():
    svc, portal, town, risk = world(q=None)              # a failover that always works
    major = svc.dora_major_incidents(thresholds=DoraThresholds(critical_downtime_hours=FAILOVER / 2))
    assert major["risks"][0]["share_of_events"] == 1.0   # it was not even listed
    assert svc.significance_report(hours=FAILOVER / 2)["total"]["expected_per_year"] == pytest.approx(1.0)
    assert svc.significance_report(hours=FAILOVER)["total"]["expected_per_year"] == 0   # it was the whole outage
    assert any("malicious" in x for x in major["not_modelled"])


def test_the_customers_own_loss_follows_the_failover():
    svc, _, town, _ = world(q=0.3)
    r = svc.simulation_report(unit_id=f"customer-own:{town.id}", engine="analytic")
    assert r["total"]["mean"] == pytest.approx(50 * (0.3 * HOURS + 0.7 * FAILOVER), rel=1e-6)


def test_the_outage_backtest_expects_the_mixture():
    svc, _, _, risk = world(q=0.3)
    sev = Severity.from_risk(svc.engine_risk(svc.get_risk(risk.id)), True)
    assert sev.expected_at(HOURS) == pytest.approx(0.3 * FULL + 0.7 * BRIEF)
    assert sev.expected_at(HOURS, "customer") == pytest.approx(0.3 * 600)


def test_an_incident_at_both_suppliers_hits_the_service():
    svc, portal, *_ = world()
    ids = [s.id for s in svc.list_suppliers()]
    inc = svc.create_incident("Both clouds down", detected_at="2026-05-01 08:00", supplier_ids=ids)
    assert portal.id in svc._affected(svc.get_incident(inc.id), svc._graph())["services"]


@pytest.mark.parametrize("bad", [-0.1, 1.5, True, "often"])
def test_the_chance_is_checked(bad):
    svc, portal, *_ = world()
    with pytest.raises(ValidationError, match="failover_failure"):
        svc.update_service(portal.id, failover_failure=bad)


def test_the_api_and_the_command_line_show_it(capsys):
    svc, portal, *_ = world(q=0.25, tolerance_hours=8)
    from riskmesh.presentation.cli import print_impact_tolerance
    print_impact_tolerance(svc.impact_tolerance())
    assert "the failover fails in 25%" in capsys.readouterr().out
    pytest.importorskip("fastapi")
    from riskmesh.presentation.schemas import ServiceCreate, ServiceOut, ServiceUpdate
    assert ServiceOut(**svc.get_service(portal.id).to_dict()).failover_failure == 0.25
    assert ServiceUpdate(failover_failure=0.5).failover_failure == 0.5
    with pytest.raises(ValueError):
        ServiceCreate(name="x", business_unit_id="y", failover_failure=2)


def test_excel_keeps_it():
    pytest.importorskip("openpyxl")
    from riskmesh.domain.models import Service
    from riskmesh.services import excel
    columns = next(c for _, model, c in ((x[0], x[1], x[2]) for x in excel.SHEETS) if model is Service)
    assert next(c for c in columns if c.field == "failover_failure").kind == "percent"


def test_the_service_dialog_keeps_it():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from riskmesh.gui.dialogs import ServiceDialog
    for q in (None, 0.0, 0.25):
        svc, portal, *_ = world(q=q)
        assert ServiceDialog(svc, svc.get_service(portal.id)).values()["failover_failure"] == q
