"""The desktop GUI's Acceptances page and a risk's treatment and review dates (offscreen). Invented data only."""

import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.services.demo import seed_demo  # noqa: E402


@pytest.fixture
def window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.show()
    yield w
    w.close()
    app.processEvents()


def open_page(window, name):
    i = window.PAGES.index(name)
    window.nav.setCurrentRow(i)
    window.pages[i].refresh()
    return window.pages[i]


def test_record_and_withdraw_an_acceptance(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    risk, person = svc.list_risks()[0], svc.list_persons()[0]
    svc.update_risk(risk.id, treatment="ACCEPT")
    page = open_page(window, "Acceptances")
    assert page.missing.item(0, 0).text() == risk.name and page.info.text() == "1 to decide on"

    def fill(dialog):
        assert dialog.risk.currentData() == risk.id
        dialog.person.setCurrentIndex(dialog.person.findData(person.id))
        assert dialog.by.isHidden() and dialog.customer.isHidden()
        dialog.justification.setPlainText("Cheaper to carry")
        dialog.until.setText((date.today() + timedelta(days=300)).isoformat())
        dialog.reference.setText("Minutes 12")
        return True
    monkeypatch.setattr(pages.AcceptanceDialog, "exec", fill)
    page.missing.selectRow(0)
    page.add(page.missing.selected_key())
    stored = svc.list_acceptances()[0]
    assert stored["accepted_by"] == person.name and stored["status"] == "VALID"
    assert page.table.item(0, 1).text() == "Valid" and page.missing.rowCount() == 0

    def another_reference(dialog):                      # what was decided stands; only where it is written changes
        dialog.reference.setText("Minutes 13")
        dialog.reason.setText("The number was wrong")
        return True
    monkeypatch.setattr(pages.AcceptanceDialog, "exec", another_reference)
    page.table.selectRow(0)
    page.edit()
    changed = svc.get_acceptance(stored["id"])
    assert changed.reference == "Minutes 13" and changed.accepted_by == person.name

    monkeypatch.setattr(pages.QInputDialog, "getText", lambda *a, **k: ("No longer small", True))
    page.table.selectRow(0)
    page.withdraw()
    assert svc.get_acceptance(stored["id"]).withdrawn_on == date.today().isoformat()
    assert page.missing.rowCount() == 1


def test_treatment_and_review_dates_on_a_risk(window):
    from riskmesh.gui.dialogs import RiskDialog
    svc = window.svc
    risk = svc.list_risks()[0]
    dialog = RiskDialog(svc, risk)
    assert dialog.values()["treatment"] is None and dialog.values()["next_review"] is None
    dialog.treatment.setCurrentIndex(dialog.treatment.findData("MITIGATE"))
    dialog.treatment_reason.setText("Two controls planned")
    next(b for b in dialog.findChildren(QtWidgets.QPushButton) if b.text() == "Reviewed today").click()
    svc.update_risk(risk.id, **dialog.values())
    got = svc.get_risk(risk.id)
    assert (got.treatment, got.treatment_reason, got.last_reviewed) == ("MITIGATE", "Two controls planned",
                                                                        date.today().isoformat())
