"""Controls that share a weakness (domain/shared.py, services/shared_weakness.py). Invented data only."""

import pytest

from riskmesh.domain import shared
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.presentation import cli
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

LOSS = {"dist": "fixed", "value": 100.0}
YEARLY = {"type": "poisson", "rate": 1.0}


def setup(*effects, implement=True, **risk):
    """A risk of 100 a year, and a control per (frequency, loss) effect, built into it."""
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    r = svc.create_risk(unit.id, "Ransomware", YEARLY, LOSS, **risk)
    controls = [svc.create_control(unit.id, f"Control {i}", risk_ids=[r.id], frequency_reduction=f or None,
                                   impact_reduction=x or None, annual_cost=1) for i, (f, x) in enumerate(effects)]
    if implement:
        for c in controls:
            svc.implement_control(c.id)
    return svc, r, controls


def state(svc, degree, controls, **more):
    return svc.create_shared_weakness("Same operator", [c.id for c in controls], degree, "One team runs them", **more)


def loss(svc, r):
    e = svc.engine_risk(svc.get_risk(r.id))
    return e["residual_frequency"]["rate"] * e["residual_impact"]["value"]


@pytest.mark.parametrize("degree, left", [(0.0, 0.06), (0.5, 0.13), (1.0, 0.20)])
def test_combined_lies_between_independent_and_the_best_one(degree, left):
    assert 1 - shared.combined([0.8, 0.7], degree) == pytest.approx(left)


def test_one_control_or_none_is_not_changed():
    assert shared.combined([], 1.0) == 0 and shared.combined([0.4], 0.7) == pytest.approx(0.4)
    assert shared.factor([0.4], 1.0) == shared.factor([0.4, 0.0], 1.0) == shared.factor([0.4, 0.5], 0.0) == 1


@pytest.mark.parametrize("effects", [((0.8, 0), (0.7, 0)), ((0, 0.8), (0, 0.7))])
@pytest.mark.parametrize("degree, left", [(0.5, 13), (1.0, 20)])
def test_the_loss_a_year_follows_the_degree_and_the_estimate_is_not_touched(effects, degree, left):
    svc, r, controls = setup(*effects)
    before = svc.get_risk(r.id).to_dict()
    assert loss(svc, r) == pytest.approx(6)
    w = state(svc, degree, controls)
    assert loss(svc, r) == pytest.approx(left) and svc.get_risk(r.id).to_dict() == before
    assert svc.risk_scores(svc.get_risk(r.id))["residual"]["expected_annual_loss"] == pytest.approx(left)
    svc.delete_shared_weakness(w.id)
    assert loss(svc, r) == pytest.approx(6)


def test_each_control_is_worth_what_is_lost_without_it():
    svc, r, (a, b) = setup((0.8, 0), (0.7, 0))
    state(svc, 1.0, [a, b])
    worth = {c["id"]: c["benefit"] for c in svc.control_values()["controls"]}
    # always together: without the weaker one nothing changes; without the stronger one 30 is left instead of 20
    assert worth[b.id] == pytest.approx(0, abs=1e-6) and worth[a.id] == pytest.approx(10)


def test_a_planned_control_is_worth_less_when_it_shares_a_weakness():
    svc, r, (a, b) = setup((0.8, 0), (0.7, 0), implement=False)
    svc.implement_control(a.id)
    alone = next(c for c in svc.control_values()["controls"] if c["id"] == b.id)["benefit"]
    state(svc, 0.5, [a, b])
    assert loss(svc, r) == pytest.approx(20)            # only one of them works today
    valued = next(c for c in svc.control_values()["controls"] if c["id"] == b.id)["benefit"]
    assert (alone, valued) == (pytest.approx(14), pytest.approx(7))
    svc.implement_control(b.id)
    assert loss(svc, r) == pytest.approx(13)            # what its value promised


def test_the_plan_counts_two_planned_controls_together():
    svc, r, controls = setup((0.8, 0), (0.7, 0), implement=False)
    state(svc, 1.0, controls)
    plan = svc.investment_plan(10)
    assert sum(s["benefit"] for s in plan["chosen"]) == pytest.approx(80)


def test_retired_and_changed_controls_follow():
    svc, r, (a, b) = setup((0.8, 0), (0.7, 0))
    state(svc, 1.0, [a, b])
    svc.update_control(a.id, frequency_reduction=0.9)
    assert loss(svc, r) == pytest.approx(10)
    svc.update_control(a.id, implementation_status="RETIRED")
    assert loss(svc, r) == pytest.approx(30)


def test_a_failure_rate_is_part_of_the_effect():
    svc, r, controls = setup((0, 0.8), (0, 0.7), implement=False)
    svc.update_control(controls[0].id, failure_rate=0.5)
    for c in controls:
        svc.implement_control(c.id)
    state(svc, 1.0, controls)
    assert svc.risk_scores(svc.get_risk(r.id))["residual"]["expected_annual_loss"] == pytest.approx(30)   # max(0.4, 0.7)


def test_an_estimate_made_by_hand_is_left_as_it_is_but_a_control_still_adds_less():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    r = svc.create_risk(unit.id, "Outage", YEARLY, LOSS, residual_frequency={"type": "poisson", "rate": 0.05})
    controls = [svc.create_control(unit.id, n, risk_ids=[r.id], frequency_reduction=f,
                                   implementation_status="IMPLEMENTED") for n, f in (("A", 0.8), ("B", 0.7))]
    state(svc, 1.0, controls)
    assert svc.engine_risk(svc.get_risk(r.id))["residual_frequency"]["rate"] == pytest.approx(0.05)
    row = svc.shared_weakness_report()["weaknesses"][0]["risks"][0]
    assert "by hand" in row["note"] and row["loss"] == row["loss_independent"]


def test_different_effects_are_combined_as_before():
    svc, r, controls = setup((0.8, 0), (0, 0.7))
    state(svc, 1.0, controls)
    assert loss(svc, r) == pytest.approx(6)
    assert "another the loss" in svc.shared_weakness_report()["weaknesses"][0]["risks"][0]["note"]


def test_events_only_where_both_controls_act():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    r = svc.create_risk(unit.id, "Breach", events=[{"id": "x", "name": "X", "frequency": YEARLY, "impact": LOSS},
                                                   {"id": "y", "name": "Y", "frequency": YEARLY, "impact": LOSS}])
    a = svc.create_control(unit.id, "A", risk_ids=[r.id], frequency_reduction=0.8)
    b = svc.create_control(unit.id, "B", risk_ids=[r.id], frequency_reduction=0.7, event_ids=["x"])
    svc.implement_control(a.id)
    svc.implement_control(b.id)
    state(svc, 1.0, [a, b])
    e = svc.engine_risk(svc.get_risk(r.id))
    assert [x["residual_frequency"]["rate"] for x in e["events"]] == [pytest.approx(0.2), pytest.approx(0.2)]
    assert e["residual_frequency"]["rate"] == pytest.approx(0.4)


def test_outages_last_longer_too():
    svc, r, controls = setup((0, 0.8), (0, 0.7), outage_hours={"dist": "fixed", "value": 10.0})
    state(svc, 1.0, controls)
    assert svc.engine_risk(svc.get_risk(r.id))["residual_outage_hours"]["value"] == pytest.approx(2)


def test_the_report_has_the_three_ways_to_count():
    svc, r, controls = setup((0.8, 0), (0.7, 0))
    assert svc.shared_weakness_report()["weaknesses"] == []
    supplier = svc.create_supplier("Hoster")
    state(svc, 0.5, controls, supplier_id=supplier.id)
    d = svc.shared_weakness_report()
    w = d["weaknesses"][0]
    assert w["supplier"] == "Hoster" and w["added_loss"] == pytest.approx(7)
    x = w["risks"][0]
    assert [x[k] for k in ("loss_independent", "loss", "loss_together")] == [pytest.approx(v) for v in (6, 13, 20)]
    assert [d["total"][k]["mean"] for k in ("independent", "stated", "together")] == [
        pytest.approx(v) for v in (6, 13, 20)]


def test_an_analysis_knows_that_it_has_changed():
    svc, r, controls = setup((0.8, 0), (0.7, 0))
    params = svc._run_params("single", "analytic", 1000, 1, True, None)
    before = svc.analysis_fingerprint(params)
    w = state(svc, 0.5, controls)
    assert svc.analysis_fingerprint(params) != before
    assert svc.simulation_report(1000, 1, engine="analytic")["total"]["mean"] == pytest.approx(13, rel=0.01)
    assert any("shared weakness" in c for c in svc.model_card()["conditions"]["cautions"])
    svc.delete_shared_weakness(w.id)
    assert svc.analysis_fingerprint(params) == before


def test_what_is_refused():
    svc, r, (a, b, c) = setup((0.8, 0), (0.7, 0), (0.1, 0))
    for degree in (0, 1.1, True, "x"):
        with pytest.raises(ValidationError):
            state(svc, degree, [a, b])
    with pytest.raises(ValidationError, match="at least two"):
        state(svc, 0.5, [a, a])
    with pytest.raises(ValidationError, match="why"):
        svc.create_shared_weakness("X", [a.id, b.id], 0.5, " ")
    state(svc, 0.5, [a, b])
    with pytest.raises(ConflictError, match="already in"):
        state(svc, 0.5, [b, c])


def test_a_deleted_control_and_an_export():
    svc, r, (a, b) = setup((0.8, 0), (0.7, 0))
    state(svc, 1.0, [a, b])
    copy = RiskService(MemoryRepository())
    copy.import_data(svc.export_data(), replace=True)
    assert loss(copy, r) == pytest.approx(20)
    svc.delete_control(a.id)
    assert loss(svc, r) == pytest.approx(30) and svc.list_shared_weaknesses()[0].control_ids == [b.id]
    copy.import_data(svc.export_data(), replace=True)
    assert loss(copy, r) == pytest.approx(30)


def test_api_and_workbook():
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    svc, r, controls = setup((0.8, 0), (0.7, 0))
    client = TestClient(create_app(svc, Settings(backend="memory")))
    body = {"name": "Same operator", "control_ids": [c.id for c in controls], "degree": 0.5, "reason": "One team"}
    made = client.post("/api/shared-weaknesses", json=body)
    assert made.status_code == 201
    assert client.post("/api/shared-weaknesses", json={**body, "degree": 0}).status_code == 422
    url = f"/api/shared-weaknesses/{made.json()['id']}"
    assert client.patch(url, json={"degree": 1}).json()["degree"] == 1
    assert client.get("/api/shared-weaknesses/report").json()["total"]["stated"]["mean"] == pytest.approx(20)
    empty = RiskService(MemoryRepository())
    empty.import_excel(svc.export_excel())
    w = empty.list_shared_weaknesses()[0]
    assert (w.degree, w.reason, len(w.control_ids)) == (1, "One team", 2)
    assert client.delete(url).status_code == 204 and svc.list_shared_weaknesses() == []


def test_command_line(tmp_path, monkeypatch, capsys):
    svc, r, controls = setup((0.8, 0), (0.7, 0))
    monkeypatch.setattr(cli, "make_service", lambda *a, **k: svc)
    assert cli.main(["shared-weaknesses"]) == 0 and "fail independently" in capsys.readouterr().out
    assert cli.main(["shared-weaknesses", "--add", "Same operator", "--control", "Control 0", "--control", "Control 1",
                     "--degree", "0.5", "--because", "One team"]) == 0
    out = capsys.readouterr().out
    assert "13" in out and "independent 6" in out and "always together 20" in out
    assert cli.main(["shared-weaknesses", "--delete", "Same operator"]) == 0
