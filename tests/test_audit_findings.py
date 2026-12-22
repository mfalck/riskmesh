"""What an audit of the audit trail asked for: completeness, closings, settings and versions. Invented data only."""

from datetime import date, timedelta

import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import load_settings
from riskmesh.domain import anchoring
from riskmesh.domain.errors import ConflictError, PermissionDenied, ValidationError
from riskmesh.domain.models import ApiToken, AuditEntry, Risk
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

ODD_TIMES = True
TODAY = date.today()
PASSWORD = "correct horse battery"
LAST_MONTH = (TODAY.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
THIS_YEAR = str((TODAY + timedelta(days=1)).year)


@pytest.fixture
def signed(tmp_path):
    svc = RiskService(MemoryRepository(), actor="ada")
    path, _ = anchoring.generate_key(tmp_path / "key.pem")
    svc.anchor_key_path = str(path)
    seed_demo(svc)
    return svc


def config(tmp_path, text=""):
    path = tmp_path / "riskmesh.toml"
    path.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n' + text, encoding="utf-8")
    return str(path)


# -- the log is held against anchors kept elsewhere ----------------------------------------------------------

def test_a_kept_copy_of_the_anchors_shows_that_the_log_was_replaced(signed):
    before = signed.backup_data()
    signed.create_anchor("quarter")
    kept = signed.export_anchors()
    assert signed.verify_audit(against=kept)["compared_with"] == 1
    other = RiskService(MemoryRepository())
    other.restore_data(before)                 # a log that never had the anchor looks fine by itself
    assert other.verify_audit()["ok"]
    result = other.verify_audit(against=kept)
    assert not result["ok"] and result["anchor_errors"]
    for useless in ({}, {"format": "riskmesh-anchors", "anchors": []}, {"anchors": kept["anchors"]}):
        with pytest.raises(ValidationError):
            signed.verify_audit(against=useless)


def test_verify_tells_intact_from_proven_with_its_exit_code(tmp_path, capsys):
    cfg = config(tmp_path)
    assert main(["--config", cfg, "demo"]) == 0
    assert main(["--config", cfg, "audit", "verify"]) == 3 and "NOT PROVEN" in capsys.readouterr().out
    repo = make_service(load_settings(cfg)).repo
    risk = repo.list(Risk)[0]
    risk.name = "Changed behind its back"
    repo.save(risk)
    repo.close()
    assert main(["--config", cfg, "audit", "verify"]) == 2


def test_a_restore_is_logged_and_does_not_lose_anchors_silently(signed):
    old = signed.backup_data()
    signed.create_anchor("quarter")
    head = signed.repo.latest(AuditEntry, "seq").seq
    with pytest.raises(ConflictError, match="accept-lost-anchors"):
        signed.restore_data(old, force=True)
    assert signed.repo.latest(AuditEntry, "seq").seq == head and signed.list_anchors()   # nothing was changed
    result = signed.restore_data(old, force=True, accept_lost_anchors=True)
    entry = next(e for e in signed.list_audit() if e.action == "RESTORE")
    assert len(result["lost_anchors"]) == 1
    assert f"over a log of {head} entries" in entry.details and "1 anchors were lost" in entry.details
    assert signed.verify_audit()["ok"]


def test_an_api_key_put_in_the_storage_is_found(svc):
    user = svc.create_user("ada", "admin", PASSWORD)
    svc.issue_token(user.id, "api", "script")
    assert svc.verify_audit()["ok"]
    svc.reset_all()                              # keeps users and their keys, and says so in the new log
    assert svc.verify_audit()["ok"]
    real = svc.repo.list(ApiToken)[0]
    fake = ApiToken.from_dict({**real.to_dict(), "id": "inserted", "token_hash": "0" * 64})
    svc.repo.save(fake)
    assert "not in the audit log" in svc.verify_audit()["data_errors"][0]["error"]
    svc.repo.delete(ApiToken, fake.id)
    real.token_hash = "1" * 64
    svc.repo.save(real)
    assert "changed outside" in svc.verify_audit()["data_errors"][0]["error"]


def test_the_log_is_filtered_by_user_and_day(svc):
    with svc.context(actor="Bo Example"):
        svc.create_business_unit("Sales")
    svc.create_business_unit("IT")
    assert {e.user_id for e in svc.list_audit(user="bo ex")} == {"Bo Example"}
    today = svc.list_audit()[0].timestamp[:10]
    assert svc.list_audit(since=today, until=today) and not svc.list_audit(until="2020-01-01")
    with pytest.raises(ValidationError):
        svc.list_audit(since="yesterday")


# -- closing --------------------------------------------------------------------------------------------------

def test_where_users_sign_in_a_closing_needs_an_anchor(tmp_path, signed):
    cfg = config(tmp_path, '[auth]\nmode = "local"\n')
    assert make_service(load_settings(cfg)).require_anchor is True
    cfg = config(tmp_path, '[audit]\nrequire_anchor = false\n[auth]\nmode = "local"\n')
    assert make_service(load_settings(cfg)).require_anchor is False
    assert make_service(load_settings(config(tmp_path))).require_anchor is False
    signed.require_anchor, key = True, signed.anchor_key_path
    signed.anchor_key_path = None
    with pytest.raises(ConflictError, match="keygen"):
        signed.close_period(LAST_MONTH)
    signed.anchor_key_path, signed.anchor_on_period_close = key, False
    assert signed.close_period(LAST_MONTH).anchor_id


def test_a_period_is_closed_when_it_is_over_or_with_a_reason(signed):
    with pytest.raises(ValidationError, match="has not begun"):
        signed.close_period(str(TODAY.year + 1))
    with pytest.raises(ValidationError, match="before the period ended"):
        signed.close_period(THIS_YEAR)
    assert "before the period ended" in signed.close_period(THIS_YEAR, note="For the board").remarks[0]
    with pytest.raises(ValidationError, match="days after"):
        signed.close_period("2020")
    assert signed.close_period(LAST_MONTH).remarks == []
    assert signed.period_details()[THIS_YEAR]["remarks"]


def test_who_prepared_the_figures_does_not_close_the_period(signed):
    signed.segregation_of_duties = True
    signed.prepare_closing()
    with pytest.raises(PermissionDenied, match="closing a period"):
        signed.close_period(LAST_MONTH, prepare=False)
    bo = signed.create_user("bo", "admin", PASSWORD)          # an account made by the one being checked shows
    with signed.context(actor="bo", actor_id=bo.id):
        period = signed.close_period(LAST_MONTH, prepare=False)
        assert "created by ada" in period.remarks[0]
        with pytest.raises(PermissionDenied, match="reopening"):
            signed.reopen_period(LAST_MONTH, "A mistake")


def test_the_scale_is_kept_with_the_period(signed):
    before = signed.close_period("2026-10", note="late").settings["impact_bands"]
    signed.scoring = type(signed.scoring)(likelihood_bands=signed.scoring.likelihood_bands,
                                          impact_bands=(1, 2, 3, 4))
    signed.close_period("2026-11", note="late")
    result = signed.compare_periods("2026-10", "2026-11")
    assert before != [1, 2, 3, 4] and result["scale_changed"] is True
    assert "scales were changed" in result["method"]["note"]


def test_a_run_from_another_version_of_the_program_is_recalculated(signed, monkeypatch):
    from riskmesh.services import closing
    run = signed.prepare_closing()
    assert len(run.build) == 16
    monkeypatch.setattr(closing, "_package_version", lambda: "99.0")
    monkeypatch.setattr(closing.closing, "versions", lambda: {"numpy": "99"})
    result = signed.reproduce_run(run.id)
    assert result["reproducible"] is True and "now RiskMesh 99.0, numpy 99" in result["message"]


def test_the_largest_deviation_is_shown():
    from riskmesh.services.closing import _largest_deviation
    old = {"a": {"p99": 100.0, "mean": 10}, "b": [1, 2]}
    assert _largest_deviation(old, {"a": {"p99": 101.0, "mean": 10}, "b": [1, 2]})["figure"] == "a.p99"
    assert _largest_deviation(old, {"a": {}, "b": [1, 2]}) is None


# -- settings, versions and the model card --------------------------------------------------------------------

def test_a_change_of_settings_is_in_the_log(tmp_path):
    def entries(text, change=True):
        svc = make_service(load_settings(config(tmp_path, text)))
        if change:
            svc.create_business_unit(f"Unit {len(svc.list_business_units())}")
        assert svc.verify_audit()["ok"]
        return [e for e in svc.list_audit() if e.action == "SETTINGS"]
    assert len(entries("")) == 1 and len(entries("")) == 1
    scale = "[scoring]\nimpact_bands = [1, 2, 3, 4]\n"
    assert len(entries(scale, change=False)) == 1        # only reading writes nothing
    changed = entries(scale)
    assert len(changed) == 2 and changed[0].details == "changed: impact_bands"


FAIR = {"tef": 2, "vulnerability": 0.3, "primary_loss": {"min": 1e4, "mode": 5e4, "max": 4e5}}


def test_another_version_of_a_method_is_a_choice_of_its_own(svc):
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Breach", method="fair", method_inputs={**FAIR, "method_version": "2"})
    with pytest.raises(ValidationError, match="update-method"):
        svc.update_risk(risk.id, method_inputs={**FAIR, "method_version": "3"})
    with pytest.raises(ValidationError, match="reason"):
        svc.update_assessment_method(risk.id)
    with svc.context(reason="Losses can exceed the maximum"):
        assert svc.update_assessment_method(risk.id).method_inputs["method_version"] == "3"
    entry = svc.list_audit(entity_id=risk.id)[0]
    assert "Losses can exceed" in entry.reason and "P99" in entry.reason


def test_the_card_says_who_validated_the_model_and_which_estimates_are_old(svc):
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Fire", frequency={"type": "poisson", "rate": 100_000},
                           impact={"dist": "fixed", "value": 1e12})
    card = svc.model_card()
    assert "validation" in " ".join(card["conditions"]["cautions"]) and card["inputs"]["without_owner"] == 1
    assert len(card["inputs"]["implausible"]) == 2
    svc.model_governance = {"owner": "Ada", "validator": "Bo", "validated_on": "2026-11-01"}
    assert "Independent validation: Bo, 2026-11-01" in svc.model_card()["markdown"]
    made = next(e for e in svc.list_audit(entity_id=risk.id))
    svc.update_risk(risk.id, description="Only the text")
    assert svc._estimates_changed()[risk.id] == made.timestamp
    svc.update_risk(risk.id, frequency={"type": "poisson", "rate": 2})
    assert svc._estimates_changed()[risk.id] > made.timestamp


@pytest.mark.parametrize("bad", ["1e3", "1.000", "nan"])
def test_a_number_given_as_text_is_refused(svc, bad):
    unit = svc.create_business_unit("IT")
    with pytest.raises(ValidationError, match="as a number"):
        svc.create_risk(unit.id, "Fire", frequency={"type": "poisson", "rate": bad},
                        impact={"dist": "fixed", "value": 1})


def test_a_finding_with_the_same_title_in_another_report_is_another(svc):
    n = 0

    def load(reference, report):
        nonlocal n
        n += 1                       # the same file is not imported twice
        text = f"title;severity;date;reference\nWeak passwords;HIGH;2026-05-01;{reference}\n" \
               f"Other {n};LOW;2026-05-01;X-{n}\n"
        return svc.import_findings(text.encode(), "f.csv", report_name=report)
    assert load("A-1", "Report A")["created"] == 2
    assert load("B-7", "Report A")["created"] == 2
    assert load("", "Report B")["created"] == 2
    again = load("", "Report A")
    assert again["created"] == 1 and any("title and date" in w for w in again["warnings"])
