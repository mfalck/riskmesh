"""The desktop program asks whether a risk's one estimate is from before or after its controls."""
import os
from argparse import Namespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QMessageBox

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings
from riskmesh.domain.models import Control
from riskmesh.gui import i18n, pages
from riskmesh.presentation import cli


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


def not_concluded(svc, risk):
    """AssuranceMesh does not conclude that the risk's control works: it counts 0% for now."""
    control = next(c for c in svc.repo.list(Control) if c.name == f"Backup of {risk}")
    svc._update(Control, control.id, {"assurance": {"state": "unassessed", "why": [], "factor": 0.0}})


@pytest.mark.parametrize("language, before, later, nothing, waits", [
    ("en", "Before the controls", "Decide later", "no figure changes now", "Not counted until AssuranceMesh"),
    ("da", "Før kontrollerne", "Afgør det senere", "Ingen tal ændres nu", "Regnes ikke med, før AssuranceMesh"),
])
def test_a_control_that_counts_nothing_for_now_is_not_said_to_be_counted(svc, monkeypatch, language, before, later,
                                                                         nothing, waits):
    not_concluded(svc, "Outage")
    ransomware = next(r for r in svc.list_risks() if r.name == "Ransomware")
    svc.create_control(ransomware.business_unit_id, "Training", risk_ids=[ransomware.id], frequency_reduction=.1,
                       implementation_status="IMPLEMENTED")
    not_concluded(svc, "Ransomware")
    was = svc.simulation_report()["total"]["mean"]
    i18n.set_language(language)
    asked = answers(monkeypatch, before, later)
    assert pages.ask_one_estimate(None, svc) is True
    assert nothing in asked[0] and waits not in asked[0]                     # none of its controls counts
    assert nothing not in asked[1] and asked[1].endswith("Backup of Ransomware.") and waits in asked[1]    # one of two
    assert svc.simulation_report()["total"]["mean"] == pytest.approx(was)


def test_the_command_line_says_the_same(svc, capsys):
    not_concluded(svc, "Outage")
    for risk in ("Outage", "Ransomware"):
        assert cli._residual_check(Namespace(explain=None, before=risk, included=None, tolerance=.2), svc) == 0
    said = capsys.readouterr().out
    assert "'Outage' is from before its controls. No figure changed.\nNot counted until" in said
    assert "built into the estimate after controls of 'Ransomware'" in said and "'Outage'." not in said
