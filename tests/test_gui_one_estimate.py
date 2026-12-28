"""The desktop program asks whether a risk's one estimate is from before or after its controls."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QMessageBox

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.gui import i18n, pages


@pytest.fixture
def svc():
    QApplication.instance() or QApplication([])
    svc = make_service(Settings(backend="memory", user_name="tester"))
    unit = svc.create_business_unit("IT")
    for name in ("Outage", "Ransomware"):
        risk = svc.create_risk(unit.id, name, {"type": "poisson", "rate": 2.0}, {"dist": "uniform", "min": 1e5, "max": 2e5})
        svc.create_control(unit.id, f"Backup of {name}", risk_ids=[risk.id], frequency_reduction=.5,
                           implementation_status="IMPLEMENTED")
    yield svc
    i18n.set_language("en")


def answers(monkeypatch, *wanted):
    """Presses the buttons in turn, and returns what was asked."""
    asked, left = [], list(wanted)

    def pressed(box):
        asked.append(box.text() + " | " + box.informativeText())
        press = left.pop(0)
        box._pressed = next(b for b in box.buttons() if b.text() == press)
        return 0
    monkeypatch.setattr(QMessageBox, "exec", pressed)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box._pressed)
    return asked


def test_each_risk_is_asked_about_until_put_off(svc, monkeypatch):
    page = pages.DecisionsPage(svc, lambda: None)
    page.refresh()
    asked = answers(monkeypatch, "Before the controls", "With them in place")
    page.one_estimate()
    assert len(asked) == 2 and "Backup of Outage" in asked[0] and "one estimate" in asked[0]
    risks = {r.name: r for r in svc.list_risks()}
    assert [r["risk"] for r in svc.uncounted_controls()] == ["Ransomware"] and svc.uncounted_controls()[0]["said"]
    assert svc.verify_audit()["ok"] and set(risks) == {"Outage", "Ransomware"}


def test_putting_it_off_asks_no_more_and_changes_nothing(svc, monkeypatch):
    asked = answers(monkeypatch, "Decide later")
    assert pages.ask_one_estimate(None, svc) is False
    assert len(asked) == 1 and len(svc.uncounted_controls()) == 2


def test_it_is_asked_in_danish(svc, monkeypatch):
    i18n.set_language("da")
    asked = answers(monkeypatch, "Før kontrollerne", "Afgør det senere")
    assert pages.ask_one_estimate(None, svc) is True
    assert "har ét estimat" in asked[0] and "regnes med" in asked[0]
