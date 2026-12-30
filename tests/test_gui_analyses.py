"""The desktop GUI's views of the backtest, transitions, concentration and the fitted loss tail (offscreen)."""

import os
from datetime import date

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

import numpy as np  # noqa: E402
from scipy import stats  # noqa: E402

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


def page_of(window, name):
    window.nav.setCurrentRow(window.PAGES.index(name))
    return window.pages[window.PAGES.index(name)]


def test_forecast_checks_without_closed_periods(window):
    page = page_of(window, "Forecast checks")
    page.refresh()
    assert "No closed periods" in page.bt_summary.text()
    assert "two different closed periods" in page.tr_summary.text()


def test_forecast_checks_backtest_and_transitions(window, monkeypatch):
    svc = window.svc
    svc.close_period("2026-Q3")
    fire = next(r for r in svc.list_risks() if r.name == "Fire at headquarters")
    svc.update_risk(fire.id, frequency={"type": "poisson", "rate": 50.0},
                    residual_frequency={"type": "poisson", "rate": 50.0})
    svc.close_period("2026-Q4")
    svc.create_risk_event(fire.id, "Small fire", "2027-03-01", financial_impact=20_000.0)
    page = page_of(window, "Forecast checks")
    page.refresh()
    # the test year of 2026-Q3 runs to 2027-09-30: what happened so far, no tests
    assert page.bt_period.currentText() == "2026-Q3" and "2027-09-30" in page.bt_summary.text()
    assert page.bt_risks.rowCount() == 7 and page.bt_calibration.rowCount() == 0
    # after the test year
    monkeypatch.setattr(svc, "backtest", lambda key, today=None: type(svc).backtest(svc, key, today=date(2028, 1, 1)))
    page.backtest()
    text = page.bt_summary.text()
    assert "Risks with an incident: 2 of 7" in text  # the demo's incident of October 2026 and the fire and "Brier" in text and "independent" in text
    assert page.bt_calibration.rowCount() > 0
    # transitions: the fire moved up between the two quarters
    assert (page.tr_a.currentText(), page.tr_b.currentText()) == ("2026-Q3", "2026-Q4")
    assert "1 worse" in page.tr_summary.text() and page.tr_matrix.rowCount() == 6
    assert page.tr_moves.rowCount() == 1 and page.tr_moves.item(0, 1).text() == "Fire at headquarters"
    page.tr_mode.setCurrentIndex(page.tr_mode.findData("quarter"))
    assert "2026-Q3, 2026-Q4" in page.tr_summary.text() and not page.tr_a.isVisible()
    page.tr_mode.setCurrentIndex(page.tr_mode.findData("year"))
    assert "fewer than two" in page.tr_summary.text() and page.tr_matrix.rowCount() == 0


def test_heat_map_tail_shows_the_concentration(window):
    page = page_of(window, "Heat map")
    page.mode.setCurrentIndex(page.mode.findData(99))
    page.refresh()
    assert "effective risks" in page.off_map.text() and "expected loss from" in page.off_map.text()


def test_calibration_shows_and_applies_the_fitted_tail(window, monkeypatch):
    svc = window.svc
    unit = svc.list_business_units()[0]
    body = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000}
    risk = svc.create_risk(unit.id, "Claims", {"type": "poisson", "rate": 20.0}, body)
    losses = stats.genpareto(0.35, scale=40_000).rvs(160, random_state=np.random.default_rng(1)) + 5_000
    for i, loss in enumerate(losses):
        svc.create_observation(f"2025-{1 + i % 12:02d}-{1 + i % 28:02d}", "claims", risk_id=risk.id,
                               loss=float(loss), source="claims log")
    page = page_of(window, "Data")
    page.refresh()
    names = [page.table.item(r, 0).text() for r in range(page.table.rowCount())]
    page.table.selectRow(names.index("Database outage"))
    assert "Loss tail: not fitted" in page.detail.toPlainText() and not page.tail_btn.isEnabled()
    page.table.selectRow(names.index("Claims"))
    assert "Loss tail: GPD over" in page.detail.toPlainText() and page.tail_btn.isEnabled()
    assert "P99 per event, 90% interval" in page.detail.toPlainText()
    svc.tail_min_exceedances = 40
    page.show_detail()
    assert "40 are needed" in page.detail.toPlainText() and not page.tail_btn.isEnabled()
    svc.tail_min_exceedances = 30
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.apply(tail=True)
    assert svc.get_risk(risk.id).impact["dist"] == "spliced"
