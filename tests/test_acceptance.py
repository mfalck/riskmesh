"""Risk treatment, review dates and acceptances: what is recorded, and when someone must decide again.
Invented data only."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain.errors import NotFoundError, PermissionDenied, ValidationError
from riskmesh.domain.models import RiskAcceptance
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

TODAY = date.today()
FIXED = {"dist": "fixed", "value": 100_000}


def day(n):
    return (TODAY + timedelta(days=n)).isoformat()


def rate(r):
    return {"type": "poisson", "rate": r}


@pytest.fixture
def world():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    return svc, svc.create_risk(unit.id, "Ransomware", rate(0.2), FIXED), svc.create_person("Ann")


def accept(svc, risk_id, why="Known", **fields):
    """An acceptance with what every one needs: until when, and where the decision is written down."""
    return svc.create_acceptance(risk_id, why, **{"valid_until": day(365), "reference": "Minutes 4", **fields})


def states(svc, **kw):
    return [a["status"] for a in svc.list_acceptances(**kw)]


def test_an_acceptance_keeps_who_when_why_and_the_loss_it_was_given_for(world):
    svc, risk, ann = world
    a = accept(svc, risk.id, " Cheaper to carry ", accepted_by_id=ann.id, valid_until=day(365))
    assert (a.accepted_by, a.accepted_on, a.justification, a.party) == ("Ann", day(0), "Cheaper to carry", "INTERNAL")
    assert a.accepted_loss == pytest.approx(20_000)
    row = svc.list_acceptances()[0]
    assert row["status"] == "VALID" and row["risk"] == "Ransomware" and row["loss_now"] == pytest.approx(20_000)
    svc.delete_person(ann.id)                                     # the name stays
    kept = svc.get_acceptance(a.id)
    assert kept.accepted_by == "Ann" and kept.accepted_by_id is None
    assert svc.verify_audit()["ok"]


def test_a_higher_loss_or_a_passed_date_calls_for_a_new_decision(world):
    svc, risk, _ = world
    accept(svc, risk.id, "Small", accepted_by="Ann", valid_until=day(10))
    svc.update_risk(risk.id, frequency=rate(0.209))               # 4.5% up: within what was accepted
    assert states(svc) == ["VALID"] and svc.acceptance_reviews() == []
    svc.update_risk(risk.id, frequency=rate(0.05))                # lower: still accepted
    assert states(svc) == ["VALID"]
    svc.update_risk(risk.id, frequency=rate(0.4))
    assert states(svc) == ["LOSS_HIGHER"]
    review = svc.acceptance_reviews()[0]
    assert review["problem"] == "LOSS_HIGHER" and review["loss_now"] == pytest.approx(40_000)
    assert states(svc, today=TODAY + timedelta(days=10)) == ["LOSS_HIGHER"]      # the last day counts
    assert states(svc, today=TODAY + timedelta(days=11)) == ["EXPIRED"]
    accept(svc, risk.id, "Also at this size", accepted_by="Ann")
    assert sorted(states(svc)) == ["REPLACED", "VALID"] and svc.acceptance_reviews() == []


def test_the_parties_accept_apart(world):
    svc, risk, _ = world
    a, b = svc.create_customer("A"), svc.create_customer("B")
    svc.update_risk(risk.id, treatment="ACCEPT")
    for c in (a, b):
        accept(svc, risk.id, "Known", party="CUSTOMER", customer_id=c.id, accepted_by="Their CISO")
    assert states(svc) == ["VALID", "VALID"]                      # one customer's does not replace another's
    assert [r["problem"] for r in svc.acceptance_reviews()] == ["NOT_ACCEPTED"]   # nor stand for ours
    ours = accept(svc, risk.id, "Known", accepted_by="Ann")
    assert svc.acceptance_reviews() == []
    svc.update_acceptance(ours.id, withdrawn_on=day(0))
    assert [r["problem"] for r in svc.acceptance_reviews()] == ["NOT_ACCEPTED"]


def test_nothing_is_accepted_by_choosing_to_accept_and_no_figure_moves(world):
    svc, risk, _ = world
    params = {"n_trials": 1000, "seed": 1}
    before, scores = svc.analysis_fingerprint(params), svc.risk_scores(risk)
    svc.update_risk(risk.id, treatment="ACCEPT", treatment_reason="x" * 1000, last_reviewed=day(0), next_review=day(90))
    assert svc.repo.list(RiskAcceptance) == []
    accept(svc, risk.id, "Known", accepted_by="Ann")
    assert svc.analysis_fingerprint(params) == before and svc.risk_scores(svc.get_risk(risk.id)) == scores


@pytest.mark.parametrize("fields, match", [
    ({}, "who accepted"),
    ({"accepted_by": "Ann", "justification": " "}, "why the risk"),
    ({"accepted_by": "Ann", "party": "BOARD"}, "party must be one of"),
    ({"accepted_by": "Ann", "accepted_on": day(2)}, "in the future"),
    ({"accepted_by": "Ann", "valid_until": day(-1)}, "expire before"),
    ({"accepted_by": "Ann", "withdrawn_on": day(-1)}, "withdrawn before"),
    ({"accepted_by": "Ann", "accepted_loss": 5}, "not entered"),
    ({"accepted_by": "Ann", "accepted_tail": 5}, "not entered"),
    ({"accepted_by": "Ann", "valid_until": None}, "until when"),
    ({"accepted_by": "Ann", "reference": " "}, "written down"),
    ({"accepted_by": "Ann", "accepted_on": day(-40)}, "give the reason"),
])
def test_what_is_refused(world, fields, match):
    svc, risk, _ = world
    with pytest.raises(ValidationError, match=match):
        accept(svc, risk.id, **{"why": "Known", **{("why" if k == "justification" else k): v for k, v in fields.items()}})


def test_what_was_accepted_cannot_be_changed(world):
    svc, risk, _ = world
    customer = svc.create_customer("A")
    with pytest.raises(ValidationError, match="Only a customer's"):
        accept(svc, risk.id, "Known", accepted_by="Ann", customer_id=customer.id)
    with pytest.raises(NotFoundError):
        accept(svc, "nope", "Known", accepted_by="Ann")
    a = accept(svc, risk.id, "Known", accepted_by="Ann")
    for change in ({"accepted_loss": 1e9}, {"valid_until": day(3000)}, {"accepted_by": "The board"},
                   {"accepted_on": day(-5)}, {"justification": "Better"}, {"scope": "All"}, {"accepted_tail": 1e9}):
        with svc.context(reason="Trying"), pytest.raises(ValidationError, match="new acceptance"):
            svc.update_acceptance(a.id, **change)
    with pytest.raises(ValidationError, match="reason"):
        svc.delete_risk(risk.id)                                  # the evidence would go with it
    with svc.context(reason="Merged with another risk"):
        svc.delete_risk(risk.id)
    assert svc.repo.list(RiskAcceptance) == []


def test_review_dates_decide_when_a_risk_is_due(world):
    svc, risk, ann = world

    def due(when):
        view = svc.role_dashboard("risk_manager", as_of=when)
        return [r[0] for r in view["tables"][0]["rows"] if r[0].startswith(("Review was", "Not reassessed"))]
    assert due(day(0)) == [] and due(day(400)) == [f"Not reassessed since {day(0)}"]
    svc.update_risk(risk.id, last_reviewed=day(-400), owner_id=ann.id)
    assert due(day(0)) == [f"Not reassessed since {day(-400)}"]   # an edit is not a review
    svc.update_risk(risk.id, next_review=day(5))                  # a planned date takes the year's place
    assert due(day(5)) == [] and due(day(6)) == [f"Review was due {day(5)}"]
    cards = {c["key"]: c for c in svc.role_dashboard("owner", ann.id, as_of=day(6))["cards"]}
    assert cards["reviews"]["value"] == 1
    for bad in ({"next_review": day(-500)}, {"last_reviewed": day(3)}, {"treatment": "IGNORE"}, {"next_review": "soon"}):
        with pytest.raises(ValidationError):
            svc.update_risk(risk.id, **bad)


def test_acceptances_are_on_the_overview(world):
    svc, risk, ann = world
    svc.update_risk(risk.id, treatment="ACCEPT", owner_id=ann.id)
    manager = svc.role_dashboard("risk_manager")
    assert {c["key"]: c for c in manager["cards"]}["acceptances"]["value"] == 1
    assert ["To be accepted, but nobody has", "Ransomware", "IT"] in manager["tables"][0]["rows"]
    assert {c["key"]: c for c in svc.role_dashboard("owner", ann.id)["cards"]}["acceptances"]["value"] == 1


def test_export_and_workbook_keep_them(world):
    svc, risk, ann = world
    svc.update_risk(risk.id, treatment="ACCEPT", treatment_reason="Small", last_reviewed=day(0), next_review=day(90))
    a = accept(svc, risk.id, "Known", accepted_by_id=ann.id, scope="Office network", reference="Minutes 4")
    other = RiskService(MemoryRepository())
    other.import_data(svc.export_data())
    assert other.get_acceptance(a.id).to_dict() == svc.get_acceptance(a.id).to_dict()
    book = svc.export_excel()
    other = RiskService(MemoryRepository())
    other.import_excel(book)
    copied = other.repo.list(RiskAcceptance)[0]
    assert (copied.accepted_by, copied.scope, copied.accepted_loss) == ("Ann", "Office network", a.accepted_loss)
    got = other.list_risks()[0]
    assert (got.treatment, got.treatment_reason, got.next_review) == ("ACCEPT", "Small", day(90))


def test_api(world):
    svc, risk, _ = world
    api = TestClient(create_app(svc, Settings(backend="memory")))
    r = api.post("/api/acceptances", json={"risk_id": risk.id, "justification": "Known", "accepted_by": "Ann",
                                           "valid_until": day(365), "reference": "Minutes 4"})
    assert r.status_code == 201 and r.json()["status"] == "VALID" and r.json()["risk"] == "Ransomware"
    path = f"/api/acceptances/{r.json()['id']}"
    assert api.patch(path, json={"withdrawn_on": day(0)}).json()["status"] == "WITHDRAWN"
    assert api.get("/api/acceptances", params={"status": "VALID"}).json() == []
    assert api.patch(f"/api/risks/{risk.id}", json={"treatment": "ACCEPT"}).json()["treatment"] == "ACCEPT"
    assert api.get("/api/acceptances/reviews").json()[0]["problem"] == "NOT_ACCEPTED"
    assert api.delete(path).status_code == 422                    # without a reason
    assert api.delete(path, headers={"X-Change-Reason": "Recorded twice"}).status_code == 204 and api.get(path).status_code == 404


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "d.json"))
    store = ["--backend", "json"]
    from riskmesh.storage import JsonRepository
    svc = RiskService(JsonRepository(str(tmp_path / "d.json")))
    svc.create_risk(svc.create_business_unit("IT").id, "Ransomware", rate(0.2), FIXED)
    svc.repo.close()
    assert main([*store, "acceptances", "add", "ransomware", "--by", "Ann", "--justification", "Known",
                 "--until", day(365), "--reference", "Minutes 4"]) == 0
    assert "accepted by Ann, expected loss a year 20,000" in capsys.readouterr().out
    assert main([*store, "acceptances", "list"]) == 0
    out = capsys.readouterr().out
    assert "Ransomware  [valid]  internal: Ann" in out
    ident = out.split("id: ")[1].split()[0]
    assert main([*store, "acceptances", "withdraw", ident, "--reason", "No longer small"]) == 0
    main([*store, "acceptances", "list"])
    assert "[withdrawn]" in capsys.readouterr().out


def test_a_rare_catastrophe_in_place_of_a_small_yearly_loss_calls_for_a_new_decision(world):
    svc, risk, _ = world
    svc.update_risk(risk.id, frequency=rate(1), impact={"dist": "fixed", "value": 100_000})
    a = accept(svc, risk.id, accepted_by="Ann")
    svc.update_risk(risk.id, frequency=rate(0.01), impact={"dist": "fixed", "value": 10_000_000})
    row = svc.list_acceptances()[0]
    assert row["loss_now"] == pytest.approx(a.accepted_loss)      # the same expected loss
    assert row["status"] == "TAIL_HIGHER" and row["tail_now"] > 5 * a.accepted_tail
    assert svc.acceptance_reviews()[0]["problem"] == "TAIL_HIGHER"


def test_with_segregation_who_records_does_not_accept_and_the_owner_does_not_accept_their_own(world):
    svc, risk, ann = world
    svc.segregation_of_duties = True
    svc.update_risk(risk.id, owner_id=ann.id)
    with svc.context(actor="ann"), pytest.raises(PermissionDenied, match="someone other than Ann, who accepts"):
        accept(svc, risk.id, accepted_by="Ann")
    with svc.context(actor="bob"):
        for given in ({"accepted_by_id": ann.id}, {"accepted_by": "ann "}):
            with pytest.raises(PermissionDenied, match="who owns it"):
                accept(svc, risk.id, **given)
        a = accept(svc, risk.id, accepted_by="The board")
        with svc.context(reason="Mine"), pytest.raises(PermissionDenied, match="deleting an acceptance"):
            svc.delete_acceptance(a.id)


def test_an_import_does_not_get_around_what_is_locked(world):
    svc, risk, _ = world
    a = accept(svc, risk.id, accepted_by="Ann")
    with svc.context(reason="Import"), pytest.raises(ValidationError, match="new acceptance"):
        svc.import_data({"risk_acceptances": [{**a.to_dict(), "accepted_loss": 9e12}]}, replace=False)
    assert svc.get_acceptance(a.id).accepted_loss == a.accepted_loss
