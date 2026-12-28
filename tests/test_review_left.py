"""Figures and reports that could be misread: each case here once gave a wrong or a too certain answer."""
from datetime import date, timedelta

import numpy as np
import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain import forecast as fc
from riskmesh.domain import kri, sharing
from riskmesh.domain.errors import PermissionDenied, ValidationError
from riskmesh.domain.models import AssuranceReport, Control, Customer, Supplier
from riskmesh.presentation.cli import seed_dataset
from riskmesh.services.integration import owned_elsewhere, sync
from tests.test_integration import assurancemesh, contractmesh


@pytest.fixture
def svc():
    return make_service(Settings(backend="memory", user_name="tester"))


@pytest.fixture(scope="module")
def demo():
    s = make_service(Settings(backend="memory", user_name="tester"))
    seed_dataset(s, "demo")
    return s


def test_months_filled_in_are_no_measurements():
    points = {0: 10.0, 1: 12.0, 2: 11.0, 26: 14.0}
    used, before = fc.since_gap(points)
    assert used == {26: 14.0} and before == 3
    used = {m: float(m % 5) for m in range(0, 22, 2) if m != 4} | {1: 3.0}
    months, values, step, _ = fc.even_series(used)
    real = fc.measured(used, months, step)
    assert sum(real) <= len(used) and not fc.forecast(values, step, real=real)["enough"]


def test_one_that_never_varied_gets_no_forecast():
    f = fc.forecast([5.0] * 14, red=6.0)
    assert not f["enough"] and not f["varies"] and f["points"] == []


def test_a_shared_season_is_not_one_following_the_other():
    rng = np.random.default_rng(5)
    said = 0
    for _ in range(30):
        t = np.arange(48)
        k = 10 + 3 * np.sin(2 * np.pi * t / 12) + rng.normal(size=48)
        n = rng.poisson(1.2 * np.exp(0.8 * np.sin(2 * np.pi * (t - 1) / 12)))
        r = fc.follows({int(i): float(x) for i, x in enumerate(k)}, {int(i): int(x) for i, x in enumerate(n) if x}, 0, 47)
        said += bool(r.get("follows"))
    assert said <= 4


def test_skewed_amounts_are_not_unusual_by_themselves():
    rng = np.random.default_rng(6)
    assert sum(bool(fc.unusual_values(list(rng.lognormal(0, 1, 36)))) for _ in range(60)) <= 6
    assert sum(bool(fc.unusual_values(list(rng.poisson(0.1, 36)))) for _ in range(60)) <= 8
    y = rng.normal(50, 5, 36)
    y[20] = 95
    assert fc.unusual_values(list(y)) == [20]


def test_cases_that_come_together_do_not_make_the_groups_differ():
    rng = np.random.default_rng(7)

    def chance(rates):
        records = [rng.integers(1, 6, size=rng.poisson(r)) for r in rates]
        lump = sharing.lump([int(x) for r in records for x in r])
        return sharing.shared_rates([(str(i), int(r.sum()), 3.0) for i, r in enumerate(records)], lump)["chance"]
    assert sum(chance([6] * 8) < 0.05 for _ in range(40)) <= 7
    assert sum(chance([25] + [5] * 7) < 0.05 for _ in range(20)) >= 16
    assert sharing.lump([1, 1, 1]) == 1.0 == sharing.lump([])


def test_the_dates_of_a_file_are_read_one_way():
    assert kri.day_comes_first(["03/04/2026", "13/04/2026"]) is True
    assert kri.day_comes_first(["04/13/2026", None]) is False and kri.day_comes_first(["03/04/2026", "2026-04-01"]) is None
    assert kri.parse_date("03/04/2026", True) == "2026-04-03" and kri.parse_date("03/04/2026") == "2026-03-04"
    with pytest.raises(ValueError, match="two ways"):
        kri.day_comes_first(["13/04/2026", "04/13/2026"])


def test_the_plan_is_the_best_set_within_the_budget(svc):
    """The best one per krone (A) leaves no room for the two that save more together."""
    bu = svc.create_business_unit("IT")
    for name, loss, cost in (("A", 200_000, 60_000), ("B", 160_000, 50_000), ("C", 160_000, 50_000)):
        r = svc.create_risk(bu.id, name, {"type": "poisson", "rate": 1.0}, {"dist": "fixed", "value": loss})
        svc.create_control(bu.id, name, risk_ids=[r.id], frequency_reduction=0.5, implementation_status="PLANNED",
                           annual_cost=cost)
    plan = svc.investment_plan(100_000)
    assert sorted(c["name"] for c in plan["chosen"]) == ["B", "C"] and plan["spent"] == 100_000
    assert plan["every_set_tried"] and [x["name"] for x in plan["left_out"]] == ["A"]
    assert plan["after"]["mean"] == pytest.approx(360_000, rel=1e-3)
    assert len(svc.investment_plan(200_000)["chosen"]) == 3


def test_a_restored_report_is_released_again(svc):
    seed_dataset(svc, "demo")
    customer = svc.list_customers()[0]
    svc.release_customer_report(svc.prepare_customer_release(customer.id).id)
    assert svc.current_customer_release(customer.id)
    other = make_service(Settings(backend="memory", user_name="restorer"))
    out = other.restore_data(svc.backup_data())
    assert out["releases_held_back"] == 1 and other.current_customer_release(customer.id) is None
    assert other.verify_audit()["ok"]


def test_sections_can_be_left_out_and_the_report_says_so(demo):
    customer = demo.list_customers()[0]
    full, short = demo.customer_report(customer.id), demo.customer_report(customer.id, ["penalties", "open_points"])
    assert "sections_left_out" not in full
    assert short["penalty_exposure"] is None and short["open_points"] == []
    text = demo.customer_report_html(customer.id, "da", report=short)
    assert "Vi har valgt at udelade det" in text and "Bod til jer ved nedbrud" not in text
    with pytest.raises(ValidationError):
        demo.customer_report(customer.id, ["incidents"])


def test_the_register_shows_chance_and_cost(demo):
    d = demo.risk_register()
    assert all(0 <= r["chance_a_year"] <= 1 and r["cost_when_it_happens"] >= 0 for r in d["risks"])


def test_the_overview_counts_tests(demo):
    d = demo.dashboard_summary()
    assert sum(d["control_tests"].values()) == d["counts"]["controls_implemented"]


def test_deciding_and_looking_back_take_two(svc):
    svc.segregation_of_duties = True
    later = (date.today() + timedelta(days=90)).isoformat()
    d = svc.create_decision("Which one?", options=[{"name": "A"}, {"name": "B"}])
    with pytest.raises(PermissionDenied):
        svc.decide_decision(d.id, "A", "cheaper", later, decided_by="Anna")
    with svc.context(actor="second"):
        svc.decide_decision(d.id, "A", "cheaper", later, decided_by="Anna")
        with pytest.raises(PermissionDenied):
            svc.review_decision(d.id, "STANDS", "held", later)
    assert svc.review_decision(d.id, "STANDS", "held", later).reviews


def test_the_sync_keeps_a_link_when_the_words_change_and_reads_the_date_in_the_contract(svc_with_others):
    svc, sync_all, cm, am = svc_with_others
    supplier = cm.routes["/api/v1/suppliers"][0]
    supplier.update(contract_end="2027-06-30", contracts_until="2027-12-31")
    cm.routes["/api/v1/agreements"][0]["contract"] = {"start": "2026-01-01", "end": "2028-12-31"}
    report = am.routes["/api/v1/reports"][0]
    report.update(user_entity_refs=[{"id": "u-1", "text": "Reviews acces."}], carve_outs=f"{supplier['name']}; Other ApS")
    said = sync_all()["ContractMesh"]["notes"]
    assert any("two end dates" in x for x in said)
    assert svc.repo.get(Supplier, supplier["id"]).contract_end == "2027-12-31"
    customer = svc.repo.list(Customer)[0]
    assert (customer.contract_start, customer.contract_end) == ("2026-01-01", "2028-12-31")
    r = svc.repo.list(AssuranceReport)[0]
    assert r.subservice_supplier_ids == [supplier["id"]] and r.subservice_organisations == ["Other ApS"]
    control = svc.repo.list(Control)[0]
    r.cuecs[0]["control_ids"] = [control.id]
    svc.repo.save(r)
    report["user_entity_refs"][0]["text"] = "Reviews access."
    sync_all()
    assert svc.repo.list(AssuranceReport)[0].cuecs == [
        {"id": "u-1", "text": "Reviews access.", "control_ids": [control.id]}]


@pytest.fixture
def svc_with_others():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    unit = svc.create_business_unit("IT operations")
    svc.owned = owned_elsewhere("https://contractmesh.example.test", "https://assurancemesh.example.test")
    cm, am = contractmesh(), assurancemesh()
    return svc, lambda: sync(svc, "https://contractmesh.example.test", "https://assurancemesh.example.test",
                             clients={"ContractMesh": cm, "AssuranceMesh": am}, unit_id=unit.id), cm, am
