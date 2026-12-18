"""The desktop GUI's register of risk events: list, filters, dialog and edits (offscreen). Invented data only."""

import os
from datetime import date, timedelta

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
    i = window.PAGES.index("Risk events")
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def recent(days):
    return (date.today() - timedelta(days=days)).isoformat()


def test_the_register_lists_filters_and_counts(window, page):
    svc = window.svc
    fire = next(r for r in svc.list_risks() if r.name == "Fire at headquarters")
    fraud = next(r for r in svc.list_risks() if r.name == "Payment fraud")
    svc.create_risk_event(fire.id, "Smoke in the server room", recent(10), event_type="NEAR_MISS")
    svc.create_risk_event(fraud.id, "Fake invoice paid", recent(20), financial_impact=12_000.0,
                          impact_description="paid to a fraudulent account", description="Found in the monthly check.")
    svc.create_risk_event(fraud.id, "Second fake invoice", recent(30), status="CLOSED")
    page.refresh()
    total = len(svc.list_risk_events())
    assert page.table.rowCount() == total
    page.type_filter.setCurrentIndex(page.type_filter.findData("NEAR_MISS"))
    assert page.table.rowCount() >= 1
    assert all("near" in page.table.item(i, 3).text().lower() for i in range(page.table.rowCount()))
    page.type_filter.setCurrentIndex(0)
    page.risk_filter.setCurrentIndex(page.risk_filter.findData(fraud.id))
    names = {page.table.item(i, 1).text() for i in range(page.table.rowCount())}
    assert {"Fake invoice paid", "Second fake invoice"} <= names
    page.status_filter.setCurrentIndex(page.status_filter.findData("open"))
    names = {page.table.item(i, 1).text() for i in range(page.table.rowCount())}
    assert "Fake invoice paid" in names and "Second fake invoice" not in names
    row = next(i for i in range(page.table.rowCount()) if page.table.item(i, 1).text() == "Fake invoice paid")
    page.table.selectRow(row)
    text = page.detail.toPlainText()
    assert "Payment fraud" in text and "fraudulent account" in text and "monthly check" in text
    assert int(page.cards["Near misses, last 12 months"].value.text()) >= 1


def test_the_dialog_round_trips_an_event(window):
    from riskmesh.gui.dialogs import RiskEventDialog
    svc = window.svc
    risk = svc.list_risks()[0]
    e = svc.create_risk_event(risk.id, "Audit remark", "2026-05-04", event_type="AUDIT_FINDING", status="INVESTIGATING",
                              financial_impact=None, impact_description="weak access review")
    v = RiskEventDialog(svc, svc.get_risk_event(e.id)).values()
    assert v == {"risk_id": risk.id, "name": "Audit remark", "date": "2026-05-04", "event_type": "AUDIT_FINDING",
                 "status": "INVESTIGATING", "financial_impact": None, "impact_description": "weak access review",
                 "description": None}
    new = RiskEventDialog(svc, risk_id=risk.id).values()
    assert new["risk_id"] == risk.id and new["date"] == date.today().isoformat() and new["event_type"] == "INCIDENT"


def test_new_edit_and_delete_through_the_page(window, page, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    risk = next(r for r in svc.list_risks() if r.name == "Database outage")
    before = len(svc.list_risk_events())

    def fill(dialog):
        dialog.risk.setCurrentIndex(dialog.risk.findData(risk.id))
        dialog.name.setText("Primary database down")
        dialog.date.setText(recent(3))
        dialog.loss.setText("25 000")
        return True
    monkeypatch.setattr(pages.RiskEventDialog, "exec", fill)
    page.add()
    made = next(e for e in svc.list_risk_events() if e.name == "Primary database down")
    assert (made.risk_id, made.financial_impact, made.event_type) == (risk.id, 25_000.0, "INCIDENT")

    def close(dialog):
        dialog.status.setCurrentIndex(dialog.status.findData("CLOSED"))
        return True
    monkeypatch.setattr(pages.RiskEventDialog, "exec", close)
    page.refresh()
    row = next(i for i in range(page.table.rowCount()) if page.table.item(i, 1).text() == "Primary database down")
    page.table.selectRow(row)
    page.edit()
    assert svc.get_risk_event(made.id).status == "CLOSED"
    page.refresh()
    row = next(i for i in range(page.table.rowCount()) if page.table.item(i, 1).text() == "Primary database down")
    page.table.selectRow(row)
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.delete()
    assert len(svc.list_risk_events()) == before


def test_a_bad_date_is_refused_and_nothing_is_stored(window, page, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    before = len(svc.list_risk_events())
    shown = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: shown.append(a))
    monkeypatch.setattr(QtWidgets.QMessageBox, "critical", lambda *a, **k: shown.append(a))

    def fill(dialog):
        dialog.name.setText("Bad date")
        dialog.date.setText("yesterday")
        return True
    monkeypatch.setattr(pages.RiskEventDialog, "exec", fill)
    page.add()
    assert len(svc.list_risk_events()) == before and shown


def test_a_viewer_cannot_change_risk_events(window, page, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    page.can_edit = False
    before = len(window.svc.list_risk_events())
    page.add()
    assert len(window.svc.list_risk_events()) == before



def test_a_consequence_in_a_share_of_the_events(window):
    from riskmesh.gui.dialogs import ConsequenceDialog, EventDialog
    leak = {"name": "Data leak", "impact": {"dist": "fixed", "value": 1_000_000}, "probability": 0.3}
    d = ConsequenceDialog(window.svc, leak)
    assert d.share.value() == 30 and d.values() == leak
    d.share.setValue(100)
    assert "probability" not in d.values()      # always: nothing stored
    e = EventDialog(window.svc, {"name": "Ransomware", "frequency": {"type": "poisson", "rate": 0.4},
                                 "consequences": [{"name": "Recovery", "impact": {"dist": "fixed", "value": 50_000}},
                                                  leak]})
    assert "in 30% of the events" in e.consequence_list.item(1).text()
    assert e.values()["consequences"][1]["probability"] == 0.3
