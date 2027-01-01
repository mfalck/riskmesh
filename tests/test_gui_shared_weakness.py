"""Shared weaknesses on the desktop GUI's Appetite and correlation page (offscreen). Invented data only."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.gui import i18n  # noqa: E402


@pytest.fixture
def window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    unit = w.svc.create_business_unit("IT")
    r = w.svc.create_risk(unit.id, "Ransomware", {"type": "poisson", "rate": 1}, {"dist": "fixed", "value": 1_000_000})
    for name, f in (("Backup", 0.8), ("Monitoring", 0.7)):
        w.svc.implement_control(w.svc.create_control(unit.id, name, risk_ids=[r.id], frequency_reduction=f).id)
    w.show()
    yield w
    w.close()
    i18n.set_language("en")
    app.processEvents()


def test_state_change_and_delete(window, monkeypatch):
    from riskmesh.gui import pages
    page = next(p for p in window.pages if isinstance(p, pages.PortfolioPage))
    page.refresh()
    assert page.shared.rowCount() == 0 and "independently" in page.shared_info.text()

    def fill(dialog):
        dialog.name.setText("Same operator")
        for i in range(dialog.controls.count()):
            dialog.controls.item(i).setCheckState(pages.Qt.Checked)
        dialog.degree.setValue(1.0)
        dialog.why.setPlainText("One team")
        return True
    monkeypatch.setattr(pages.SharedWeaknessDialog, "exec", fill)
    page.add_shared()
    page.refresh()
    row = [page.shared.item(0, j).text() for j in range(8)]
    assert row[0] == "Same operator" and row[3] == "Ransomware" and row[7] == "One team"
    assert row[4] == row[6] != row[5]

    def lower(dialog):
        assert dialog.degree.value() == 1.0
        dialog.degree.setValue(0.5)
        return True
    monkeypatch.setattr(pages.SharedWeaknessDialog, "exec", lower)
    page.shared.selectRow(0)
    page.edit_shared()
    assert window.svc.list_shared_weaknesses()[0].degree == 0.5
    page.refresh()
    monkeypatch.setattr(pages.QMessageBox, "question", lambda *a: pages.QMessageBox.Yes)
    page.shared.selectRow(0)
    page.delete_shared()
    assert window.svc.list_shared_weaknesses() == []


def test_the_texts_are_in_danish(window):
    svc = window.svc
    svc.create_shared_weakness("Zq", [c.id for c in svc.list_controls()], 0.5, "Zq")
    from riskmesh.gui import pages
    from riskmesh.gui.dialogs import SharedWeaknessDialog
    page = next(p for p in window.pages if isinstance(p, pages.PortfolioPage))
    page.refresh()
    dialog = SharedWeaknessDialog(svc)
    texts = [page.shared_info.text(), *(page.shared.horizontalHeaderItem(j).text() for j in range(8)),
             *(x.text() for x in dialog.findChildren(QtWidgets.QLabel) if x.text()), dialog.windowTitle()]
    i18n.set_language("da")
    same = {t for t in texts if i18n.tr(t) == t} - {"Risk"}
    assert not {t for t in same if t not in i18n.load("da")}


def test_years_when_all_fail_are_shown_once_a_chance_is_given(window, monkeypatch):
    from riskmesh.gui import pages
    page = next(p for p in window.pages if isinstance(p, pages.PortfolioPage))
    page.refresh()
    assert page.failures.isHidden() and page.failures_info.isHidden()

    def fill(dialog):
        assert not dialog.fails.isChecked() and not dialog.chance.isEnabled() and dialog.values()["chance"] is None
        dialog.name.setText("Operator fails")
        dialog.controls.item(0).setCheckState(pages.Qt.Checked)
        dialog.degree.setValue(0)
        dialog.fails.setChecked(True)
        dialog.chance.setValue(10)
        dialog.why.setPlainText("One operator")
        return True
    monkeypatch.setattr(pages.SharedWeaknessDialog, "exec", fill)
    page.add_shared()
    page.refresh()
    assert window.svc.list_shared_weaknesses()[0].chance == 0.1 and not page.failures.isHidden()
    assert [page.failures.item(i, 0).text() for i in range(2)] == ["Without such years", "Operator fails"]
    assert page.failures.item(1, 1).text() == "10.0%" and page.failures.item(1, 2).text() == "1"
    i18n.set_language("da")
    for i in range(7):
        text = page.failures.horizontalHeaderItem(i).text()
        assert text in ("P90", "P99") or not i18n.missing(text)
    assert not i18n.missing(page.failures_info.text())


def test_stronger_dependence_on_the_aggregation_page(window):
    page = next(p for p in window.pages if hasattr(p, "check_bounds"))
    unit = window.svc.list_business_units()[0]
    window.svc.create_risk(unit.id, "Fraud", {"type": "poisson", "rate": 1}, {"dist": "fixed", "value": 500_000})
    page.refresh()
    assert page.stronger.isHidden()
    page.check_bounds()
    assert not page.stronger.isHidden() and page.stronger.rowCount() == 4
    assert page.stronger.item(0, 2).text() == "" and "%" in page.stronger.item(3, 4).text()
    i18n.set_language("da")
    texts = [page.stronger.item(i, 0).text() for i in range(4)] + page.bounds_notes.text().split("\n")[1:]
    assert [t for t in texts if i18n.missing(t)] == []
