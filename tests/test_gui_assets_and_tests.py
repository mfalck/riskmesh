"""The desktop GUI's assets (Organisation page) and control tests (Controls page), offscreen. Invented data only."""

import os
from datetime import date

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.services.demo import seed_demo  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, monkeypatch):
    from riskmesh.gui.app import MainWindow
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.show()
    yield w
    w.close()


def page_of(window, name):
    i = window.PAGES.index(name)
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def select_unit(page, unit_id):
    from PySide6.QtCore import Qt
    for item in page.tree.findItems("*", Qt.MatchWildcard | Qt.MatchRecursive):
        if item.data(0, Qt.UserRole) == unit_id:
            page.tree.setCurrentItem(item)
            return
    raise AssertionError("unit not in the tree")


def test_assets_are_listed_made_edited_and_deleted_per_unit(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = page_of(window, "Organisation")
    unit = svc.list_business_units()[0]
    select_unit(page, unit.id)
    before = len(svc.list_assets(unit.id))
    assert page.assets.rowCount() == before and unit.name in page.assets_label.text()

    def fill(dialog):
        dialog.name.setText("Customer database")
        dialog.asset_type.setCurrentText("information")
        dialog.criticality.setCurrentIndex(dialog.criticality.findData("critical"))
        dialog.value.setText("2 500 000")
        return True
    monkeypatch.setattr(pages.AssetDialog, "exec", fill)
    page.add_asset()
    made = next(a for a in svc.list_assets(unit.id) if a.name == "Customer database")
    assert (made.asset_type, made.criticality, made.value, made.business_unit_id) == \
        ("information", "critical", 2_500_000.0, unit.id)

    select_unit(page, unit.id)
    page.assets.selectRow(next(i for i in range(page.assets.rowCount())
                               if page.assets.item(i, 0).text() == "Customer database"))

    def own_type(dialog):
        dialog.asset_type.setCurrentText("register of citizens")  # a type of one's own
        return True
    monkeypatch.setattr(pages.AssetDialog, "exec", own_type)
    page.edit_asset()
    assert svc.get_asset(made.id).asset_type == "register of citizens"

    select_unit(page, unit.id)
    page.assets.selectRow(next(i for i in range(page.assets.rowCount())
                               if page.assets.item(i, 0).text() == "Customer database"))
    page.delete_asset()
    assert len(svc.list_assets(unit.id)) == before


def test_control_tests_and_the_failure_rate(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = page_of(window, "Controls")
    control = svc.list_controls()[0]
    page.table.selectRow(next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text() == control.name))
    before = len(svc.list_control_events(control.id))
    assert page.tests.rowCount() == before and "failure rate" in page.failure.text()

    def failed(dialog):
        dialog.status.setCurrentIndex(dialog.status.findData("FAILED"))
        dialog.description.setPlainText("Restore test did not finish within the window")
        return True
    monkeypatch.setattr(pages.ControlTestDialog, "exec", failed)
    page.add_test()
    events = svc.list_control_events(control.id)
    assert len(events) == before + 1
    test = next(e for e in events if e.description == "Restore test did not finish within the window")
    assert (test.status, test.date) == ("FAILED", date.today().isoformat())

    page.refresh()
    page.table.selectRow(next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text() == control.name))
    page.tests.selectRow(next(i for i in range(page.tests.rowCount())
                              if page.tests.item(i, 3).text().startswith("Restore test")))

    def partial(dialog):
        dialog.status.setCurrentIndex(dialog.status.findData("PARTIAL"))
        dialog.reason.setText("Re-run showed the restore finished, but late")
        return True
    monkeypatch.setattr(pages.ControlTestDialog, "exec", partial)
    page.edit_test()
    assert svc.get_control_event(test.id).status == "PARTIAL"

    page.refresh()
    page.table.selectRow(next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text() == control.name))
    expected = next(r for r in svc.control_failure_rates() if r["id"] == control.id)["failure_rate"]
    page.use_failure_rate()
    assert svc.get_control(control.id).failure_rate == expected

    page.refresh()
    page.table.selectRow(next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text() == control.name))
    page.tests.selectRow(next(i for i in range(page.tests.rowCount())
                              if page.tests.item(i, 3).text().startswith("Restore test")))
    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a, **k: ("Recorded twice", True))
    page.delete_test()
    assert len(svc.list_control_events(control.id)) == before


def test_viewers_cannot_change_assets_or_tests(window, monkeypatch):
    from riskmesh.gui import pages
    called = []
    monkeypatch.setattr(pages.AssetDialog, "exec", lambda d: called.append(d) or False)
    monkeypatch.setattr(pages.ControlTestDialog, "exec", lambda d: called.append(d) or False)
    org = page_of(window, "Organisation")
    org.can_edit = False
    select_unit(org, window.svc.list_business_units()[0].id)
    org.add_asset()
    controls = page_of(window, "Controls")
    controls.can_edit = False
    controls.table.selectRow(0)
    controls.add_test()
    assert called == []
