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
