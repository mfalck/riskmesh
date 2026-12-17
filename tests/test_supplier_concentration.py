"""Redundancy between suppliers, and what each supplier puts at stake (invented data)."""

import pytest

from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


@pytest.fixture
def world():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    dc = svc.create_supplier("Datacentre North")
    one = svc.create_supplier("Cloud One", tier="CRITICAL")
    two = svc.create_supplier("Cloud Two")
    portal = svc.create_service(unit.id, "Portal", supplier_ids=[one.id, two.id], redundant_supplier_ids=[one.id, two.id],
                                failover_hours=2, outage_cost_per_hour=1_000)
    payroll = svc.create_service(unit.id, "Payroll", criticality="CRITICAL", supplier_ids=[one.id],
                                 outage_cost_per_hour=5_000)
    svc.create_customer("Town A", service_ids=[payroll.id], contract_value=600_000)
    svc.create_customer("Town B", service_ids=[portal.id], contract_value=400_000, penalty_per_hour=100)
    return svc, {"dc": dc, "one": one, "two": two, "portal": portal, "payroll": payroll}


def test_a_backed_up_service_survives_its_supplier_but_is_down_while_it_fails_over(world):
    svc, x = world
    st = svc.stress_test(24, supplier_id=x["one"].id)
    assert [s["name"] for s in st["services"]] == ["Payroll"]
    assert [s["name"] for s in st["failing_over"]] == ["Portal"]
    costs = {r["name"]: r["loss"] for r in st["costs"]}
    assert costs == {"Payroll": 24 * 5_000, "Portal": 2 * 1_000, "Town B": 2 * 100}


def test_a_subcontractor_the_backups_share_takes_them_all_down(world):
    svc, x = world
    assert svc.stress_test(24, supplier_id=x["dc"].id)["services"] == []    # nobody depends on it yet
    for s in ("one", "two"):
        svc.update_supplier(x[s].id, subcontractor_ids=[x["dc"].id])
    st = svc.stress_test(24, supplier_id=x["dc"].id)
    assert sorted(s["name"] for s in st["services"]) == ["Payroll", "Portal"] and st["failing_over"] == []
    c = svc.supplier_concentration()
    assert c["shared_subcontractors"] == [{"service": "Portal", "subcontractor": "Datacentre North",
                                           "backups": ["Cloud One", "Cloud Two"]}]
    assert any("redundancy does not hold" in n for n in c["notes"])


def test_what_each_supplier_puts_at_stake(world):
    svc, x = world
    unit = svc.list_business_units()[0]
    svc.create_risk(unit.id, "Cloud One breach", frequency={"type": "poisson", "rate": 0.5},
                    impact={"dist": "fixed", "value": 100_000}, supplier_ids=[x["one"].id])
    c = svc.supplier_concentration(hours=10)
    one = next(s for s in c["suppliers"] if s["name"] == "Cloud One")
    assert (one["services_hit"], one["critical_services_hit"], one["saved_by_redundancy"]) == \
        (["Payroll"], ["Payroll"], ["Portal"])
    assert one["share_of_contract_value"] == pytest.approx(0.6) and one["customer_count"] == 1
    assert one["own_expected_loss"] == pytest.approx(50_000)
    assert one["outage_cost"] == pytest.approx(10 * 5_000 + 2 * 1_000 + 2 * 100)
    assert one["of_which_failover"] == pytest.approx(2 * 1_000)
    two = next(s for s in c["suppliers"] if s["name"] == "Cloud Two")
    assert two["services_hit"] == [] and two["saved_by_redundancy"] == ["Portal"]
    assert [p["name"] for p in c["single_points_of_failure"]] == ["Cloud One"]
    assert c["largest_share_of_contract_value"] == pytest.approx(0.6)


def test_an_outage_of_a_backed_up_service_costs_at_most_its_failover(world):
    svc, x = world
    unit = svc.list_business_units()[0]
    r = svc.create_risk(unit.id, "Cloud One down", frequency={"type": "poisson", "rate": 1},
                        impact={"dist": "fixed", "value": 0}, outage_hours={"dist": "fixed", "value": 10},
                        supplier_ids=[x["one"].id])
    terms = {t["name"]: t for t in svc.consequence_terms(svc.get_risk(r.id))}
    assert terms["Payroll"]["cap"] is None and terms["Portal"]["cap"] == pytest.approx(2_000)
    assert terms["Town B"]["cap"] == pytest.approx(200)


@pytest.mark.parametrize("fields,message", [
    ({"redundant_supplier_ids": ["x"]}, "among its suppliers"),
    ({"redundant_supplier_ids": "one"}, "at least two"),
    ({"failover_hours": -1}, "failover_hours"),
])
def test_the_service_fields_are_checked(world, fields, message):
    svc, x = world
    if fields.get("redundant_supplier_ids") == "one":
        fields = {"redundant_supplier_ids": [x["one"].id]}
    with pytest.raises(ValidationError, match=message):
        svc.update_service(x["payroll"].id, **fields)


def test_the_command_line_and_the_api(world, capsys):
    svc, _ = world
    from riskmesh.presentation.cli import print_supplier_concentration
    print_supplier_concentration(svc.supplier_concentration())
    out = capsys.readouterr().out
    assert "Cloud One" in out and "Single point of failure: Cloud One" in out and "saved by backup: Portal" in out
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    with TestClient(create_app(svc, Settings(backend="memory"))) as client:
        r = client.get("/api/third-parties/concentration", params={"hours": 8})
        assert r.status_code == 200 and r.json()["hours"] == 8
