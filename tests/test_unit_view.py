"""The risks level by level through the organisation: what adds up, what does not, and how the controls stand."""

from datetime import date

import pytest

from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

POISSON = {"type": "poisson", "rate": 0.5}
LOSS = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000}


@pytest.fixture(scope="module")
def demo():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    return svc


@pytest.fixture
def small():
    """Top > (A > A1, B), a risk in each but the top."""
    svc = RiskService(MemoryRepository())
    top = svc.create_business_unit("Top")
    a = svc.create_business_unit("A", parent_id=top.id)
    a1 = svc.create_business_unit("A1", parent_id=a.id)
    b = svc.create_business_unit("B", parent_id=top.id)
    risks = {n: svc.create_risk(u.id, f"Risk {n}", POISSON, LOSS) for n, u in (("a", a), ("a1", a1), ("b", b))}
    return svc, {"top": top.id, "a": a.id, "a1": a1.id, "b": b.id}, risks


def test_a_unit_has_its_own_risks_and_those_below(small):
    svc, unit, risks = small
    rows = svc.risks_by_unit()["units"]
    assert [rows[unit[k]]["risks"] for k in ("top", "a", "a1", "b")] == [3, 2, 1, 1] and rows[None]["risks"] == 3
    assert [rows[unit[k]]["own_risks"] for k in ("top", "a", "a1", "b")] == [0, 1, 1, 1]
    assert set(rows[unit["a"]]["risk_ids"]) == {risks["a"].id, risks["a1"].id}
    assert rows[None]["children"] == [unit["top"]] and rows[unit["top"]]["children"] == [unit["a"], unit["b"]]


def test_expected_losses_add_up_and_are_those_of_the_analysis(demo):
    rows = demo.risks_by_unit()["units"]
    for uid, row in rows.items():
        assert row["loss_after"] == pytest.approx(row["own_loss"] + sum(rows[c]["loss_after"] for c in row["children"]))
        for key, residual in (("loss_before", False), ("loss_after", True)):
            if row["risks"]:
                assert row[key] == pytest.approx(demo.simulation_report(unit_id=uid, residual=residual)["total"]["mean"],
                                                 rel=1e-3)


def test_the_bad_year_is_that_of_the_risks_together(small):
    svc, unit, _ = small
    a, b, top = (svc.unit_bad_year(unit[k])["after"] for k in ("a", "b", "top"))
    assert top["mean"] == pytest.approx(a["mean"] + b["mean"], rel=1e-3)
    assert max(a["p99"], b["p99"]) < top["p99"] < a["p99"] + b["p99"]


def test_a_unit_without_risks_has_no_bad_year(small):
    svc, unit, _ = small
    empty = svc.create_business_unit("Empty", parent_id=unit["b"])
    assert svc.unit_bad_year(empty.id)["after"] is None
    row = svc.risks_by_unit()["units"][empty.id]
    assert row["risks"] == 0 and row["loss_after"] == 0


def test_only_the_limits_of_the_very_unit(demo):
    units = {u.name: u.id for u in demo.list_business_units()}
    assert [(x["name"], x["breached"]) for x in demo.unit_bad_year(units["IT"])["limits"]] == [("IT risk tolerance", True)]
    assert demo.unit_bad_year(units["Headquarters"])["limits"] == []         # IT's limit is not Headquarters'
    assert [x["name"] for x in demo.unit_bad_year()["limits"]] == ["Group risk appetite"]


def test_controls_are_counted_by_how_they_stand(small):
    svc, unit, risks = small
    ok, bad, new = (svc.create_control(unit["a"], n, risk_ids=[risks[r].id], implementation_status="IMPLEMENTED")
                    for n, r in (("Ok", "a"), ("Bad", "a1"), ("New", "a")))
    svc.create_control(unit["a"], "Planned", risk_ids=[risks["b"].id])
    for c, status in ((ok, "PASSED"), (bad, "FAILED")):
        svc.create_control_event(c.id, date.today().isoformat(), status=status)
    d = svc.risks_by_unit()
    rows = d["units"]
    assert rows[unit["a"]]["controls"] == {"works": 1, "fails": 1, "not_shown": 1, "partly": 0}
    assert rows[unit["a1"]]["controls"] == {"works": 0, "fails": 1, "not_shown": 0, "partly": 0}
    assert rows[unit["b"]]["controls"]["works"] == 0 and rows[unit["b"]]["without_controls"] == 1   # a plan is not a control
    assert d["controls"][new.id]["basis"] == "NOT_TESTED"


def test_a_control_on_two_risks_counts_once_above_them(small):
    svc, unit, risks = small
    svc.create_control(unit["a"], "Shared", risk_ids=[risks["a"].id, risks["b"].id], implementation_status="IMPLEMENTED")
    rows = svc.risks_by_unit()["units"]
    assert [sum(rows[unit[k]]["controls"].values()) for k in ("a", "b", "top")] == [1, 1, 1]


def test_a_control_that_moves_a_driver_acts_on_its_risks(small):
    svc, unit, risks = small
    driver = svc.create_driver("Patch hygiene")
    svc.create_driver_effect(driver.id, risks["b"].id, frequency_sensitivity=1.0)
    svc.create_control(unit["a"], "Patching", driver_id=driver.id, driver_reduction=0.2, implementation_status="IMPLEMENTED")
    rows = svc.risks_by_unit()["units"]
    assert sum(rows[unit["b"]]["controls"].values()) == 1 and sum(rows[unit["a"]]["controls"].values()) == 0


@pytest.mark.parametrize("state, expected", [("effective", "works"), ("partly_effective", "partly"),
                                             ("ineffective", "fails"), ("unassessed", "not_shown"), ("stale", "not_shown")])
def test_a_conclusion_goes_before_a_test(state, expected):
    from types import SimpleNamespace as Some

    from riskmesh.services.unit_view import standing
    passed = Some(status="PASSED", date="2026-12-01")
    control = Some(assurance={"state": state, "why": [], "as_of": "2026-12-02"})
    assert standing(control, passed) == {"standing": expected, "basis": state, "why": [], "date": "2026-12-02"}


def test_a_yearly_penalty_cap_is_taken_off_where_the_risks_reach_it(small, monkeypatch):
    """The cap joins risks, so it can bite on a level above without biting below."""
    from riskmesh.domain import analytic
    svc, unit, _ = small
    monkeypatch.setattr(analytic, "term_index", lambda risks, residual: ({}, {"c": {"annual_cap": 1.0}}))
    monkeypatch.setattr(analytic, "annual_caps", lambda risks, residual=True: [{"reduction": 100.0 * (len(risks) > 1)}])
    rows = svc.risks_by_unit()["units"]
    parts = rows[unit["a"]]["own_loss"] + rows[unit["a1"]]["loss_after"]
    assert rows[unit["a"]]["loss_after"] == pytest.approx(parts - 100.0)
