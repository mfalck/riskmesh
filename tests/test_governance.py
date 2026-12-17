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
    with pytest.raises(ValidationError, match="give the reason"):
        svc.update_control_event(e.id, status="PASSED")
    svc.update_control_event(e.id, description="Restore took 9 hours")  # other fields need none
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


def test_segregation_of_duties_is_off_by_default(svc):
    f = svc.create_finding("Weak passwords", TODAY)
    assert svc.update_finding(f.id, status="CLOSED").status == "CLOSED"


def test_who_reopens_a_period_does_not_close_it_again():
    from riskmesh.services.demo import seed_demo
    svc = RiskService(MemoryRepository(), actor="admin")
    seed_demo(svc)
    svc.close_period("2026")
    svc.segregation_of_duties = True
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
