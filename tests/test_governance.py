"""Governance: evidence that cannot be changed quietly, segregation of duties, and what verify cannot show."""

from datetime import date, timedelta

import pytest

from riskmesh.domain.errors import PermissionDenied, ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

TOMORROW = (date.today() + timedelta(days=1)).isoformat()
TODAY = date.today().isoformat()


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository(), actor="tester")
    unit = s.create_business_unit("IT")
    s.control = s.create_control(unit.id, "Backup")
    return s


def test_a_recorded_result_is_changed_only_with_a_reason(svc):
    e = svc.create_control_event(svc.control.id, TODAY, status="FAILED")
    for change in ({"status": "PASSED"}, {"description": "Restore took 9 hours"}):
        with pytest.raises(ValidationError, match="give the reason"):
            svc.update_control_event(e.id, **change)
    with svc.context(reason="The restore was retested and passed"):
        assert svc.update_control_event(e.id, status="PASSED").status == "PASSED"
    entry = svc.list_audit(entity_id=e.id)[0]
    assert entry.reason == "The restore was retested and passed" and "status" in entry.changes
    planned = svc.create_control_event(svc.control.id, TODAY)          # in progress: no result yet
    assert svc.update_control_event(planned.id, status="FAILED").status == "FAILED"


def test_results_and_closings_are_not_dated_in_the_future(svc):
    with pytest.raises(ValidationError, match="future"):
        svc.create_control_event(svc.control.id, TOMORROW, status="PASSED")
    assert svc.create_control_event(svc.control.id, TOMORROW).status == "IN_PROGRESS"  # a planned test
    f = svc.create_finding("Weak passwords", TODAY)
    with pytest.raises(ValidationError, match="future"):
        svc.update_finding(f.id, status="CLOSED", closed_at=TOMORROW)


def test_segregation_of_duties(svc):
    svc.segregation_of_duties = True
    e = svc.create_control_event(svc.control.id, TODAY, status="FAILED")
    f = svc.create_finding("Weak passwords", TODAY)
    with svc.context(reason="Retested"):
        with pytest.raises(PermissionDenied, match="someone other than tester"):
            svc.update_control_event(e.id, status="PASSED")
    with pytest.raises(PermissionDenied, match="closing a finding"):
        svc.update_finding(f.id, status="CLOSED")
    with svc.context(actor="reviewer", reason="Retested"):
        assert svc.update_control_event(e.id, status="PASSED").status == "PASSED"
        assert svc.update_finding(f.id, status="CLOSED").status == "CLOSED"
    with svc.context(reason="Again"):       # the reviewer set it last: now the tester may change it
        assert svc.update_control_event(e.id, status="PARTIAL").status == "PARTIAL"


def test_evidence_is_not_deleted_or_redated_without_a_reason(svc):
    e = svc.create_control_event(svc.control.id, TODAY, status="FAILED")
    f = svc.create_finding("Weak passwords", TODAY)
    for change in (lambda: svc.update_control_event(e.id, date="2020-01-01"), lambda: svc.delete_control_event(e.id),
                   lambda: svc.delete_control(svc.control.id), lambda: svc.delete_finding(f.id)):
        with pytest.raises(ValidationError, match="reason"):
            change()
    assert svc.get_control_event(e.id).date == TODAY and svc.get_finding(f.id)
    with svc.context(reason="Entered twice"):
        svc.delete_control_event(e.id)
        svc.delete_finding(f.id)


def test_no_way_around_segregation_of_duties(svc):
    svc.segregation_of_duties = True
    e = svc.create_control_event(svc.control.id, TODAY, status="FAILED")
    f = svc.create_finding("Weak passwords", TODAY)
    with svc.context(actor="colleague"):
        svc.update_finding(f.id, title="Weak passwords on servers")     # does not make the colleague its recorder
    f = svc.get_finding(f.id)
    with svc.context(reason="Because"):
        for change in (
                lambda: svc.import_data({"control_events": [{**e.to_dict(), "status": "PASSED"}]}, replace=False),
                lambda: svc.import_data({"findings": [{**f.to_dict(), "status": "CLOSED"}]}, replace=False),
                lambda: svc.update_control_event(e.id, date="2026-01-01"),
                lambda: svc.delete_control_event(e.id), lambda: svc.delete_control(svc.control.id),
                lambda: svc.update_finding(f.id, status="ACCEPTED"), lambda: svc.update_finding(f.id, status="CLOSED"),
                lambda: svc.delete_finding(f.id), lambda: svc.create_finding("Another", TODAY, status="CLOSED")):
            with pytest.raises(PermissionDenied, match="Segregation of duties"):
                change()
    assert svc.get_control_event(e.id).status == "FAILED" and svc.get_finding(f.id).status == "OPEN"
    # a list from the auditor, archived as received, can hold findings that are closed already
    listed = svc.import_findings(b"Reference,Title,Found,Status\nX-1,Old finding,2026-01-05,Closed\n")
    assert listed["created"] == 1 and svc.verify_audit()["ok"]


def test_a_finding_counts_as_open_until_the_day_it_was_accepted(svc):
    from riskmesh.domain.kri import metric_value
    f = svc.create_finding("Weak passwords", "2026-01-10", severity="HIGH")
    assert svc.update_finding(f.id, status="ACCEPTED", accepted_by="The board").accepted_on == TODAY
    rows = [f.to_dict() for f in svc.list_findings()]
    assert metric_value("open_findings", {}, "2026-02-01", [], rows) == 1
    assert metric_value("open_findings", {}, TODAY, [], rows) == 0
    assert svc.update_finding(f.id, status="OPEN").accepted_on is None


def test_a_test_says_who_how_and_on_how_many(svc):
    e = svc.create_control_event(svc.control.id, TODAY, status="PARTIAL", tester="Test Person", method="inspection",
                                 sample_size=25, exceptions=2, evidence="Archive 12")
    assert svc.get_control_event(e.id).sample_size == 25
    for bad in ({"sample_size": 1, "exceptions": 2}, {"sample_size": -1}, {"exceptions": "2"}):
        with pytest.raises(ValidationError):
            svc.create_control_event(svc.control.id, TODAY, **bad)


def test_segregation_of_duties_is_off_by_default(svc):
    f = svc.create_finding("Weak passwords", TODAY)
    assert svc.update_finding(f.id, status="CLOSED").status == "CLOSED"


def test_who_reopens_a_period_does_not_close_it_again():
    from riskmesh.services.demo import seed_demo
    svc = RiskService(MemoryRepository(), actor="admin")
    seed_demo(svc)
    svc.close_period("2026")
    svc.segregation_of_duties = True
    with pytest.raises(PermissionDenied, match="reopening"):          # nor does who closed it reopen it
        svc.reopen_period("2026", "Corrected a loss")
    with svc.context(actor="manager"):
        svc.reopen_period("2026", "Corrected a loss")
        with pytest.raises(PermissionDenied, match="closing period 2026 again"):
            svc.close_period("2026")
    with svc.context(actor="controller"):
        assert svc.close_period("2026").status == "closed"


def test_verify_says_when_the_newest_entries_are_not_anchored(svc, tmp_path):
    out = svc.verify_audit()
    assert out["ok"] and "no anchors" in out["coverage_warnings"][0]
    from riskmesh.domain import anchoring
    svc.anchor_key_path = str(anchoring.generate_key(tmp_path / "k.pem")[0])
    svc.create_anchor("test")
    assert svc.verify_audit()["coverage_warnings"] == []
    svc.create_finding("Later", TODAY)
    out = svc.verify_audit()
    assert out["ok"] and "1 entries after the newest anchor" in out["coverage_warnings"][0]


def test_the_setting_is_read(tmp_path):
    from riskmesh.config import load_settings
    p = tmp_path / "riskmesh.toml"
    p.write_text("[audit]\nsegregation_of_duties = true\n", encoding="utf-8")
    assert load_settings(str(p)).segregation_of_duties is True
