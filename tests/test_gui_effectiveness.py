"""The controls that are not concluded effective, in the desktop program (offscreen). Invented data only."""

import os
import re
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtCore = pytest.importorskip("PySide6.QtCore", exc_type=ImportError)
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from test_integration import CTL, RECENT, _risk_with_effect, _sync, assurancemesh, control_status  # noqa: E402

from riskmesh.config import Settings  # noqa: E402
from riskmesh.domain.models import Control, Risk  # noqa: E402
from riskmesh.gui import effectiveness, i18n, pages  # noqa: E402
from riskmesh.services.integration import owned_elsewhere  # noqa: E402

NAME, RISK, WHY = "CTL-BACKUP-01 Backup of customer data", "Loss of customer data", "Afprøvet i hånden"


@pytest.fixture
def window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    w.svc.unit = w.svc.create_business_unit("IT")
    w.svc.owned = owned_elsewhere("https://contractmesh.example.test", "https://assurancemesh.example.test")
    _sync(w.svc, am=said("EFFECTIVE", on_current_version=False))
    w.loss = _risk_with_effect(w.svc)
    w.show()
    yield w
    w.close()
    i18n.set_language("en")
    # the window and its dialogs are deleted while Qt runs: left to the end of the process, it can crash there
    w.deleteLater()
    app.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
    app.processEvents()


def said(conclusion, **more):
    return assurancemesh(status=control_status(conclusion, **more))


def page_of(window, cls):
    return next(p for p in window.pages if isinstance(p, cls))


def english(root, *data):
    """The texts of the labels, buttons and tables under the widget that are still English."""
    out = [x.text() for kind in (QtWidgets.QLabel, QtWidgets.QPushButton) for x in root.findChildren(kind)]
    for t in root.findChildren(QtWidgets.QTableWidget):
        out += [t.horizontalHeaderItem(j).text() for j in range(t.columnCount())]
        out += [t.item(i, j).text() for i in range(t.rowCount()) for j in range(t.columnCount())]
    return [x for x in out if x not in data and re.search("[a-z]{2}", x) and i18n.missing(x)]


def test_a_control_that_does_not_count_and_an_override_in_danish(window, monkeypatch):
    i18n.set_language("da")
    before = window.loss()
    page = page_of(window, pages.DecisionsPage)
    page.refresh()
    monkeypatch.setattr(pages.QMessageBox, "question", lambda *a: pages.QMessageBox.Yes)
    page.table.selectRow(0)
    page.implement()
    assert window.svc.repo.get(Control, CTL).built_in and window.loss() == before
    page.refresh()
    assert "så de tæller 0 %: " + NAME in page.warning.text()

    controls = page_of(window, pages.ControlsPage)
    controls.refresh()
    controls.table.selectRow(0)
    i18n.translate(controls)
    assert "I tallene: forældet, 0 %" in controls.failure.text() and "tidligere version" in controls.failure.text()
    assert "så de tæller 0 %" in controls.left.text() and not controls.unproven.isHidden()

    until = (date.today() + timedelta(days=20)).isoformat()

    def answered(ask):
        i18n.translate(ask)
        assert english(ask, NAME) == []
        ask.reason.setPlainText(WHY)
        ask.until.setDate(effectiveness.QDate.fromString(until, "yyyy-MM-dd"))
        return QtWidgets.QDialog.Accepted
    monkeypatch.setattr(effectiveness.OverrideDialog, "exec", answered)
    dialog = effectiveness.UnprovenDialog(window.svc, window)
    i18n.translate(dialog)
    work = dialog.work.text().split("\n")
    assert work[0] == "Hvis dem, der tæller 0 %, virkede, ville det forventede tab om året være lavere med:"
    assert len(work) == 2 and work[1].startswith("Forældet (1): ")
    texts = (NAME, RISK, f"Forældet · {RECENT}", dialog.work.text())
    assert english(dialog, *texts) == []
    dialog.table.selectRow(0)
    assert dialog.override.isEnabled() and not dialog.withdraw.isEnabled() and dialog.apply.isHidden()
    dialog.set_override()
    assert dialog.moved and window.loss() == pytest.approx(before / 2)
    i18n.translate(dialog)
    assert english(dialog, *texts) == [] and "Virkningen af 1 kontroller" in dialog.said.text()
    assert f"regnes med til og med {until}: {WHY}" in dialog.table.item(0, 5).text()
    assert "efter en undtagelse" in effectiveness.control_text(window.svc.repo.get(Control, CTL))
    dialog.table.selectRow(0)
    dialog.end_override()
    assert window.loss() == before
    window.svc.set_assurance_override(CTL, WHY, until)
    window.svc.conclusion_max_age_days = 30                       # too old as well: the override was not given on that
    dialog.refresh()
    assert not dialog.apply.isHidden()
    dialog.apply.click()
    assert window.loss() == before and dialog.apply.isHidden()
    dialog.close()


def test_one_concluded_ineffective_has_no_override_and_a_hand_written_estimate_is_named(window):
    i18n.set_language("da")
    risk = window.svc.repo.list(Risk)[0]
    window.svc.update_risk(risk.id, residual_frequency={"type": "poisson", "rate": 0.25})
    _sync(window.svc, am=said("INEFFECTIVE"))
    dialog = effectiveness.UnprovenDialog(window.svc, window)
    i18n.translate(dialog)
    dialog.table.selectRow(0)
    assert not dialog.override.isEnabled() and dialog.table.item(0, 5).text() == "stadig med i estimatet"
    page = page_of(window, pages.DecisionsPage)
    page.refresh()
    assert "lavere, end de bekræftede kontroller kan bære: " + NAME in page.warning.text()
    assert not i18n.missing(window.svc.residual_consistency()[0]["explanation"])
    dialog.close()


def test_nothing_is_shown_when_the_control_is_effective(window):
    _sync(window.svc)
    window.svc.implement_control(CTL)
    controls = page_of(window, pages.ControlsPage)
    controls.refresh()
    assert controls.unproven.isHidden() and controls.left.isHidden()
    assert effectiveness.UnprovenDialog(window.svc, window).table.rowCount() == 0
