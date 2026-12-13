"""The desktop GUI's scenarios page: the overview, the detail and the dialog (offscreen). Invented data only."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.services.demo import seed_demo  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.show()
    yield w
    w.close()


@pytest.fixture
def page(window):
    i = window.PAGES.index("Scenarios")
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def test_the_overview_lists_every_scenario_with_today(window, page):
    scenarios = window.svc.list_scenarios()
    assert scenarios, "the demo has scenarios"
    assert page.table.rowCount() == len(scenarios)
    assert page.today.text().startswith("Today: expected loss")
    page.table.selectRow(0)
    page.show_detail()
    text = page.detail.toPlainText()
    assert "Expected loss" in text and "P99" in text and "Analytic engine" in text


def test_the_dialog_round_trips_a_scenario(window):
    from riskmesh.gui.dialogs import ScenarioDialog
    svc = window.svc
    driver = svc.list_drivers()[0]
    risk = next(r for r in svc.list_risks() if r.name == "Fire at headquarters")
    supplier = svc.list_suppliers()[0]
    sc = svc.create_scenario("Hard year", likelihood="once in 10 years", driver_levels={driver.id: driver.level * 2},
                             risk_factors={risk.id: {"frequency": 3.0}}, outage_supplier_id=supplier.id,
                             outage_hours=48.0)
    dialog = ScenarioDialog(svc, svc.get_scenario(sc.id))
    v = dialog.values()
    assert v["driver_levels"] == {driver.id: round(driver.level * 2, 4)}
    assert v["risk_factors"] == {risk.id: {"frequency": 3.0}}
    assert (v["outage_supplier_id"], v["outage_service_id"], v["outage_hours"]) == (supplier.id, None, 48.0)
    assert v["likelihood"] == "once in 10 years"
    # levels as today and multipliers of 1 are not stored
    blank = ScenarioDialog(svc).values()
    assert blank["driver_levels"] == {} and blank["risk_factors"] == {} and blank["outage_hours"] is None


def test_new_copy_and_delete_through_the_page(window, page, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    before = len(svc.list_scenarios())
    risk = svc.list_risks()[0]

    def fill(dialog):
        dialog.name.setText("Everything twice")
        dialog._risk_spins[risk.id][1].setValue(2.0)
        return True
    monkeypatch.setattr(pages.ScenarioDialog, "exec", fill)
    page.add()
    made = next(s for s in svc.list_scenarios() if s.name == "Everything twice")
    assert made.risk_factors == {risk.id: {"impact": 2.0}}
    page.refresh()
    row = next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text() == "Everything twice")
    page.table.selectRow(row)
    monkeypatch.setattr(pages.ScenarioDialog, "exec", lambda dialog: True)
    page.copy()
    assert any(s.name == "Everything twice (copy)" and s.risk_factors == made.risk_factors
               for s in svc.list_scenarios())
    page.refresh()
    row = next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text() == "Everything twice")
    page.table.selectRow(row)
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.delete()
    assert len(svc.list_scenarios()) == before + 1


def test_a_viewer_cannot_change_scenarios(window, page, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    page.can_edit = False
    before = len(window.svc.list_scenarios())
    page.add()
    assert len(window.svc.list_scenarios()) == before
