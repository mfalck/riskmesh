"""The desktop GUI's calibration review: the note on the risk, the dialog with the calibrated value and the
decision, and the To review list (offscreen, also in Danish). Invented data only."""

import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.gui import i18n  # noqa: E402

LOGNORM = {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 1_000_000}


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    svc = w.svc
    unit = svc.create_business_unit(name="IT")
    w.risk = svc.create_risk(unit.id, "Phishing", {"type": "poisson", "rate": 0.2}, LOGNORM, category="phishing")
    svc.create_observation(ago(5 * 365), "phishing", count=0, source="log")
    for year in range(5):
        svc.create_observation(ago(year * 365 + 100), "phishing", count=6, loss=60_000, source="log")
    w.show()
    yield w
    w.close()


def open_page(window, name):
    i = window.PAGES.index(name)
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def test_the_risk_says_so_and_the_dialog_decides(window, monkeypatch):
    from riskmesh.gui import calibration
    from riskmesh.gui.calibration import CalibrationReviewDialog
    told = []
    monkeypatch.setattr(calibration.QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    svc = window.svc
    risks = open_page(window, "Risks")
    risks.profile.show_risk(window.risk.id)
    assert not risks.profile.calibration_button.isHidden()
    assert "disagree" in risks.profile.calibration_note.text()
    d = CalibrationReviewDialog(svc, window.risk.id)
    texts = [w.text() for w in d.findChildren(QtWidgets.QLabel)]
    assert any("below the calibrated 90% interval" in t for t in texts)
    assert d.apply_button.isEnabled() and d.keep_button.isEnabled()
    d.keep()                                                   # no reason: nothing happens
    assert svc.get_risk(window.risk.id).calibration_review is None and "Give a reason" in told[0]
    d.reason.setText("The filter catches most of them")
    d.keep()
    assert svc.get_risk(window.risk.id).calibration_review["decision"] == "kept"
    viewer = CalibrationReviewDialog(svc, window.risk.id, can_edit=False)
    assert not viewer.apply_button.isEnabled() and not viewer.keep_button.isEnabled()


def test_the_review_list(window):
    from riskmesh.gui.calibration import CalibrationReviewDialog
    svc = window.svc
    page = open_page(window, "Data")
    page.kind.setCurrentIndex(page.TABS.index("To review"))
    assert page.table.rowCount() == 1 and page.table.item(0, 1).text() == "to review"
    page.table.selectRow(0)
    assert "disagree" in page.detail.toPlainText()
    d = CalibrationReviewDialog(svc, window.risk.id)
    d.reason.setText("Five years of the incident log")
    d.apply()
    assert svc.get_risk(window.risk.id).frequency["rate"] > 0.2
    page.refresh()
    assert page.table.rowCount() == 0 or page.table.item(0, 1).text() == "applied"


def test_in_danish(window):
    i18n.set_language("da")
    try:
        page = open_page(window, "Data")
        page.kind.setCurrentIndex(1)
        i18n.translate(window)
        assert page.kind.currentText() == "Til gennemgang" and page.table.rowCount() == 1
        assert page.table.item(0, 1).text() == "til gennemgang"
        from riskmesh.gui.calibration import CalibrationReviewDialog
        d = CalibrationReviewDialog(window.svc, window.risk.id)
        i18n.translate(d)
        assert d.windowTitle() == "Kalibrering: Phishing" and d.keep_button.text() == "Behold estimatet"
        texts = [w.text() for w in d.findChildren(QtWidgets.QLabel)]
        assert "De observerede hændelser passer ikke med estimatet." in " ".join(texts)
    finally:
        i18n.set_language("en")
