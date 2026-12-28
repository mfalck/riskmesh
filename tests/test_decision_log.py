"""The decision log: what was decided and why, that it is locked, and when it is to be looked at again.
Invented data only."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain.errors import NotFoundError, PermissionDenied, ValidationError
from riskmesh.domain.models import Decision
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.services.anonymize import anonymise_export
from riskmesh.storage import JsonRepository, MemoryRepository

TODAY = date.today()
OPTIONS = [{"name": "Offline copy", "cost": 200_000}, {"name": "Do nothing", "cost": 0}]


def day(n):
    return (TODAY + timedelta(days=n)).isoformat()


@pytest.fixture
def world():
    svc = RiskService(MemoryRepository(), actor="Bo")
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Ransomware", {"type": "poisson", "rate": 0.2}, {"dist": "fixed", "value": 100_000})
    return svc, risk, svc.create_person("Ann"), svc.create_control(unit.id, "Backup", risk_ids=[risk.id])


def opened(svc, risk, **fields):
    return svc.create_decision("How do we protect the backups?", **{
        "options": OPTIONS, "risk_ids": [risk.id], "assumptions": ["Restoring takes a day", " "], **fields})


def decided(svc, risk, when=None, **fields):
    d = opened(svc, risk, **fields)
    return svc.decide_decision(d.id, "offline copy", "It is worth it", day(180), decided_by="Ann",
                               **({"decided_on": when, "reference": "minutes"} if when else {}))


def state(svc, today=None):
    return svc.list_decisions(today=today)[0]["status"]


def test_a_decision_keeps_what_was_chosen_by_whom_why_and_the_figures(world):
    svc, risk, ann, control = world
    d = opened(svc, risk, due_on=day(10), owner_id=ann.id, control_ids=[control.id])
    assert state(svc) == "OPEN" and state(svc, TODAY + timedelta(days=11)) == "OVERDUE"
    d = svc.decide_decision(d.id, " offline COPY ", "It is worth it", day(180), decided_by_id=ann.id)
    assert (d.chosen, d.decided_by, d.decided_on, d.assumptions) == ("Offline copy", "Ann", day(0),
                                                                      ["Restoring takes a day"])
    assert d.figures[0]["loss"] == pytest.approx(20_000) and d.figures[0]["tail_loss"] > 100_000
    row = svc.list_decisions()[0]
    assert (row["status"], row["owner"], row["about"]["risk_ids"]) == ("STANDS", "Ann", ["Ransomware"])
    assert row["controls"] == [{"name": "Backup", "status": "PLANNED"}]
    assert svc.verify_audit()["ok"]


@pytest.mark.parametrize("change, message", [
    ({"options": OPTIONS[:1]}, "at least two options"), ({"chosen": "Something else"}, "one of the decision's own"),
    ({"reason": " "}, "why it was chosen"), ({"review_on": None}, "looked at again"),
    ({"decided_by": ""}, "who decided"), ({"decided_on": day(1)}, "in the future"),
    ({"review_on": day(-1)}, "before it was decided"), ({"figures": []}, "Not part of deciding"),
    ({"decided_on": day(-3)}, "written down")])
def test_a_decision_without_what_it_needs_is_refused(world, change, message):
    svc, risk, _, _ = world
    d = opened(svc, risk, options=change.pop("options", OPTIONS))
    given = {"chosen": "Do nothing", "reason": "Cheap", "review_on": day(30), "decided_by": "Ann", **change}
    with pytest.raises(ValidationError, match=message):
        svc.decide_decision(d.id, **given)
    assert not svc.get_decision(d.id).decided_on


@pytest.mark.parametrize("fields", [
    {"options": [{"name": "A"}, {"name": "a"}]}, {"options": [{"name": "A", "cost": -1}]}, {"options": [{"cost": 1}]},
    {"options": [{"name": "A", "cost": float("nan")}]}, {"options": "A"}, {"options": [{"name": "A", "price": 1}]},
    {"due_on": "soon"}, {"chosen": "A"}, {"figures": [{"risk_id": "x"}]}, {"assumptions": ["x"] * 51}])
def test_a_malformed_question_is_refused(world, fields):
    with pytest.raises(ValidationError):
        opened(world[0], world[1], **fields)
    assert world[0].repo.list(Decision) == []


def test_what_was_decided_is_locked(world):
    svc, risk, ann, control = world
    d = decided(svc, risk)
    for changes in ({"options": OPTIONS + [{"name": "Third"}]}, {"assumptions": []}, {"name": "Other"},
                    {"risk_ids": []}, {"reason": "Other"}, {"decided_on": None}, {"figures": []}, {"reviews": []}):
        with pytest.raises(ValidationError):
            svc.update_decision(d.id, **changes)
    with pytest.raises(ValidationError, match="already"):
        svc.decide_decision(d.id, "Do nothing", "x", day(9), decided_by="Ann")
    svc.update_decision(d.id, owner_id=ann.id, reference="Minutes 4", control_ids=[control.id])
    with pytest.raises(ValidationError, match="reason"):
        svc.update_decision(d.id, reference="Minutes 5")
    with pytest.raises(ValidationError, match="cannot be changed"):
        svc.update_decision(d.id, control_ids=[])
    with pytest.raises(ValidationError, match="cannot be changed"):     # nor by a file
        svc.import_data({"decisions": [{**svc.get_decision(d.id).to_dict(), "reason": "Other"}]}, replace=False)


def test_a_loss_that_rises_and_a_signal_that_turns_red_are_reasons_to_look(world):
    svc, risk, _, _ = world
    kri = svc.create_kri("Days to patch", green=10, red=30)
    svc.create_kri_reading(kri.id, day(-1), 5)
    d = decided(svc, risk, kri_ids=[kri.id])
    assert state(svc) == "STANDS"
    svc.update_risk(risk.id, frequency={"type": "poisson", "rate": 0.208})      # 4% more is not worth a look
    assert state(svc) == "STANDS"
    svc.update_risk(risk.id, frequency={"type": "poisson", "rate": 0.4})
    assert state(svc) == "LOSS_HIGHER"
    svc.create_kri_reading(kri.id, day(0), 40)
    row = svc.decision_reviews()[0]
    assert [x["code"] for x in row["look"]][:2] == ["SIGNAL_RED", "LOSS_HIGHER"] and row["look"][0]["item"] == kri.name
    after = svc.review_decision(d.id, "STANDS", "Still right, at the new figures", day(60))
    assert state(svc) == "STANDS" and after.figures[0]["loss"] == pytest.approx(40_000)
    assert (after.review_on, after.reviews[0]["by"]) == (day(60), "bo")
    assert state(svc, TODAY + timedelta(days=61)) == "REVIEW_DUE"


def test_a_loss_that_falls_because_of_the_decision_is_no_reason(world):
    svc, risk, _, _ = world
    decided(svc, risk)
    svc.update_risk(risk.id, frequency={"type": "poisson", "rate": 0.05})
    assert svc.decision_reviews() == []


def test_a_new_decision_replaces_the_one_that_no_longer_holds(world):
    svc, risk, _, _ = world
    first = decided(svc, risk)
    with pytest.raises(ValidationError, match="after today"):
        svc.review_decision(first.id, "STANDS", "Fine")
    svc.review_decision(first.id, "DECIDE_AGAIN", "Restoring took a week", by="Ann")
    assert state(svc) == "DECIDE_AGAIN"
    second = opened(svc, risk, replaces_id=first.id)
    assert {d["status"] for d in svc.list_decisions()} == {"DECIDE_AGAIN", "OPEN"}   # until it is decided
    with pytest.raises(ValidationError, match="has not been decided"):
        opened(svc, risk, replaces_id=second.id)
    svc.decide_decision(second.id, "Do nothing", "Too dear", day(90), decided_by="Ann")
    rows = {d["id"]: d for d in svc.list_decisions()}
    assert rows[first.id]["status"] == "REPLACED" and rows[second.id]["replaces"] == first.name
    assert svc.decision_reviews() == []
    svc.update_decision(second.id, withdrawn_on=day(0))         # then the first one is the last that holds
    assert {d["status"] for d in svc.list_decisions()} == {"WITHDRAWN", "DECIDE_AGAIN"}


def test_an_old_decision_needs_a_reason_and_so_does_deleting(world):
    svc, risk, _, _ = world
    with pytest.raises(ValidationError, match="figures kept with it are today's"):
        decided(svc, risk, when=day(-60))
    with svc.context(reason="From last year's list"):
        d = decided(svc, risk, when=day(-60))
    with pytest.raises(ValidationError, match="reason"):
        svc.delete_decision(d.id)
    svc.segregation_of_duties = True
    with svc.context(reason="Mistake"), pytest.raises(PermissionDenied):
        svc.delete_decision(d.id)
    svc.segregation_of_duties = False
    with svc.context(reason="Mistake"):
        svc.delete_decision(d.id)
    svc.delete_decision(svc.list_decision_entities()[0].id)             # an open one is only a draft
    with pytest.raises(NotFoundError):
        svc.get_decision(d.id)


def test_deleting_the_risk_leaves_the_decision(world):
    svc, risk, _, _ = world
    d = decided(svc, risk)
    svc.delete_risk(risk.id)
    left = svc.get_decision(d.id)
    assert (left.risk_ids, left.figures, left.chosen) == ([], [], "Offline copy") and state(svc) == "STANDS"


def test_it_survives_a_workbook_and_is_anonymised(world):
    svc, risk, _, _ = world
    d = decided(svc, risk, premortem="Nobody tests it")
    content = svc.export_excel()
    before = svc.get_decision(d.id).to_dict()
    svc.import_excel(content)
    assert {**svc.get_decision(d.id).to_dict(), "updated_at": 0} == {**before, "updated_at": 0}
    shared = anonymise_export(svc.export_data(), 2.0)["decisions"][0]
    assert not any(word in str(shared) for word in ("Offline", "worth", "Ann", "tests", "backups", "Restoring"))
    assert shared["figures"][0]["loss"] == pytest.approx(40_000) and shared["options"][0]["cost"] == 400_000
    assert shared["chosen"] == shared["options"][0]["name"]


def test_the_overviews_count_them(world):
    svc, risk, ann, _ = world
    opened(svc, risk, due_on=day(-1), owner_id=ann.id)
    for who in (("risk_manager",), ("owner", ann.id)):
        assert {c["key"]: c for c in svc.role_dashboard(*who)["cards"]}["decisions"]["value"] == 1


def test_the_api(world):
    api = TestClient(create_app(world[0], Settings(backend="memory")))
    r = api.post("/api/decision-log", json={"name": "Which supplier?", "options": OPTIONS})
    assert r.status_code == 201 and r.json()["status"] == "OPEN"
    path = f"/api/decision-log/{r.json()['id']}"
    assert api.patch(path, json={"assumptions": ["They stay in business"]}).json()["assumptions"]
    assert api.patch(path, json={"chosen": "Do nothing"}).status_code == 422
    body = {"chosen": "Do nothing", "reason": "Cheap", "review_on": day(30), "decided_by": "Ann"}
    assert api.post(path + "/decide", json=body).json()["status"] == "STANDS"
    assert api.patch(path, json={"assumptions": []}).status_code in (400, 422)
    assert api.post(path + "/review", json={"outcome": "DECIDE_AGAIN", "note": "No"}).json()["status"] == "DECIDE_AGAIN"
    assert len(api.get("/api/decision-log/reviews").json()) == 1
    assert api.get("/api/decision-log", params={"status": "OPEN"}).json() == []
    assert api.get("/api/decision-log/nothing").status_code == 404


def test_the_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "d.json"))
    store = ["--backend", "json"]
    svc = RiskService(JsonRepository(str(tmp_path / "d.json")))
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "Ransomware", {"type": "poisson", "rate": 1}, {"dist": "fixed", "value": 1000})
    svc.repo.close()
    log = [*store, "decision-log"]
    assert main([*log, "add", "Backups?", "--option", "Offline copy=200000", "--option", "Do nothing",
                 "--risk", "ransomware", "--assume", "A day to restore"]) == 0
    assert main([*log, "add", "Backups?", "--risk", "unknown"]) == 1
    assert main([*log, "decide", "backups?", "--option", "Offline copy", "--by", "Ann", "--reason", "Worth it",
                 "--review-on", day(30)]) == 0
    assert main([*log, "review", "backups?", "--note", "It took a week", "--again"]) == 0
    capsys.readouterr()
    assert main([*log, "list", "--look"]) == 0
    assert "to be decided again" in capsys.readouterr().out
    assert main([*log, "show", "Backups?"]) == 0
    out = capsys.readouterr().out
    assert "200,000" in out and "assumes: A day to restore" in out and "risks: Ransomware" in out
    assert main([*log, "withdraw", "Backups?", "--reason", "Not needed"]) == 0
