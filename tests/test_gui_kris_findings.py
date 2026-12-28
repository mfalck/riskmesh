"""The desktop GUI's KRI and findings pages: lists, dialogs, readings, driver levels and edits (offscreen).
Invented data only."""

import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
QtGui = pytest.importorskip("PySide6.QtGui", exc_type=ImportError)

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


def open_page(window, name):
    i = window.PAGES.index(name)
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def select(table, column, text):
    row = next(i for i in range(table.rowCount()) if table.item(i, column).text() == text)
    table.selectRow(row)
    return row


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


# -- KRIs ------------------------------------------------------------------------------------------

def test_the_kri_page_shows_values_status_trend_and_readings(window):
    page = open_page(window, "KRIs")
    svc = window.svc
    assert page.table.rowCount() == len(svc.list_kris())
    statuses = [page.table.item(i, 6).text().lower() for i in range(page.table.rowCount())]
    for name, status in (("Red", "red"), ("Amber", "amber"), ("Green", "green")):
        assert int(page.cards[name].value.text()) == statuses.count(status)
    select(page.table, 0, "Phishing simulation click rate")
    kri = next(x for x in svc.list_kris() if x.name == "Phishing simulation click rate")
    assert page.readings.rowCount() == len(svc.list_kri_readings(kri.id))
    assert all(b.isEnabled() for b in page.reading_buttons)
    assert page.chart.chart().series()  # the trend and its thresholds
    select(page.table, 0, "Open critical vulnerabilities")  # computed from the data: no readings
    assert page.readings.rowCount() == 0 and not any(b.isEnabled() for b in page.reading_buttons)


def test_the_kri_dialog_round_trips_and_keeps_only_the_metrics_parameters(window):
    from riskmesh.gui.dialogs import KriDialog
    svc = window.svc
    driver = svc.list_drivers()[0]
    x = svc.create_kri("Backups tested", unit="%", green=95.0, red=80.0, driver_id=driver.id, driver_at_green=0.9,
                       driver_at_red=1.4, description="restore tests passed")
    v = KriDialog(svc, svc.get_kri(x.id)).values()
    assert v["name"] == "Backups tested" and v["metric"] == "manual" and v["params"] == {}
    assert (v["green"], v["red"], v["higher_is_better"]) == (95.0, 80.0, True)
    assert (v["driver_id"], v["driver_at_green"], v["driver_at_red"]) == (driver.id, 0.9, 1.4)
    dialog = KriDialog(svc)
    dialog.measures.setCurrentIndex(dialog.measures.findData("patched_within_days"))
    assert dialog.days.isEnabled() and dialog.window_days.isEnabled() and dialog.severity.isEnabled()
    dialog.days.setValue(30)
    assert dialog.values()["params"] == {"severity": "CRITICAL", "days": 30, "window": 90,
                                          "max_scan_age": 45}
    dialog.measures.setCurrentIndex(dialog.measures.findData("open_findings"))
    assert not dialog.days.isEnabled() and dialog.values()["params"] == {"severity": "CRITICAL"}


def test_no_field_of_the_kri_dialog_hides_what_qt_calls(window):
    """Fields called `window` and `metric` made it fail in the Danish view, and when it was drawn."""
    from riskmesh.gui.dialogs import KriDialog
    dialog = KriDialog(window.svc)
    assert dialog.window() is dialog and isinstance(dialog.metric(QtGui.QPaintDevice.PdmWidth), int)


def test_new_edit_and_delete_a_kri_and_its_readings(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = open_page(window, "KRIs")

    def fill(dialog):
        dialog.name.setText("Staff with security training")
        dialog.unit_text.setText("%")
        dialog.green.setText("90")
        dialog.red.setText("70")
        return True
    monkeypatch.setattr(pages.KriDialog, "exec", fill)
    page.add()
    made = next(x for x in svc.list_kris() if x.name == "Staff with security training")
    assert (made.metric, made.green, made.red, made.higher_is_better) == ("manual", 90.0, 70.0, True)

    page.refresh()
    select(page.table, 0, "Staff with security training")

    def reading(dialog):
        dialog.date.setText(ago(5))
        dialog.value.setText("82,5")
        dialog.note.setText("HR list")
        return True
    monkeypatch.setattr(pages.KriReadingDialog, "exec", reading)
    page.add_reading()
    assert [(r.value, r.note) for r in svc.list_kri_readings(made.id)] == [(82.5, "HR list")]
    page.refresh()
    assert page.table.selected_key() == made.id  # the selection survives the refresh
    assert page.readings.rowCount() == 1
    row = select(page.table, 0, "Staff with security training")
    assert page.table.item(row, 6).text() == "Amber"

    def correct(dialog):
        dialog.value.setText("91")
        return True
    monkeypatch.setattr(pages.KriReadingDialog, "exec", correct)
    page.readings.selectRow(0)
    page.edit_reading()
    assert svc.list_kri_readings(made.id)[0].value == 91.0

    def rename(dialog):
        dialog.name.setText("Staff trained this year")
        return True
    monkeypatch.setattr(pages.KriDialog, "exec", rename)
    page.refresh()
    select(page.table, 0, "Staff with security training")
    page.edit()
    assert svc.get_kri(made.id).name == "Staff trained this year"

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.refresh()
    select(page.table, 0, "Staff trained this year")
    page.readings.selectRow(0)
    page.delete_reading()
    assert svc.list_kri_readings(made.id) == []
    page.refresh()
    select(page.table, 0, "Staff trained this year")
    page.delete()
    assert all(x.id != made.id for x in svc.list_kris())


def test_the_driver_level_a_kri_suggests_is_applied_after_a_question(window, monkeypatch):
    svc = window.svc
    page = open_page(window, "KRIs")
    suggestion = svc.kri_overview(months=0)["driver_suggestions"][0]
    kri_name = suggestion["kris"][0]
    asked = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or QtWidgets.QMessageBox.No)
    select(page.table, 0, kri_name)
    page.apply_driver()
    assert asked and svc.get_driver(suggestion["driver_id"]).level == suggestion["level"]  # "No" changes nothing
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.apply_driver()
    assert svc.get_driver(suggestion["driver_id"]).level == suggestion["suggested"]

    told = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    page.refresh()
    select(page.table, 0, "Open critical vulnerabilities")  # no driver
    page.apply_driver()
    assert told and "does not suggest" in told[0]


def test_a_bad_reading_is_refused_and_nothing_is_stored(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = open_page(window, "KRIs")
    select(page.table, 0, "Phishing simulation click rate")
    kri = next(x for x in svc.list_kris() if x.name == "Phishing simulation click rate")
    before = len(svc.list_kri_readings(kri.id))
    shown = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: shown.append(a))

    def bad(dialog):
        dialog.value.setText("a lot")
        return True
    monkeypatch.setattr(pages.KriReadingDialog, "exec", bad)
    page.add_reading()
    assert len(svc.list_kri_readings(kri.id)) == before and shown


# -- findings ----------------------------------------------------------------------------------------

def test_the_findings_page_lists_filters_counts_and_marks_overdue(window):
    svc = window.svc
    control = svc.list_controls()[0]
    svc.create_finding("Firewall rules not reviewed", ago(40), source_type="ISAE3402", severity="HIGH",
                       due_at=ago(2), control_id=control.id, reference="ISAE-2026-07",
                       description="No review in the period.")
    svc.create_finding("Old test account", ago(90), source_type="PENTEST", severity="LOW", status="CLOSED",
                       closed_at=ago(30))
    page = open_page(window, "Findings")
    assert page.table.rowCount() == len(svc.list_findings())
    s = svc.finding_summary()
    assert int(page.cards["Open"].value.text()) == s["open"]
    assert int(page.cards["Overdue"].value.text()) == s["overdue"]
    page.status_filter.setCurrentIndex(page.status_filter.findData("not_closed"))
    titles = {page.table.item(i, 1).text() for i in range(page.table.rowCount())}
    assert "Firewall rules not reviewed" in titles and "Old test account" not in titles
    page.source_filter.setCurrentIndex(page.source_filter.findData("ISAE3402"))
    assert "Firewall rules not reviewed" in {page.table.item(i, 1).text() for i in range(page.table.rowCount())}
    assert {page.table.item(i, 2).text() for i in range(page.table.rowCount())} == {"Isae3402"}
    page.status_filter.setCurrentIndex(0)
    page.source_filter.setCurrentIndex(0)
    page.severity_filter.setCurrentIndex(page.severity_filter.findData("LOW"))
    assert "Old test account" in {page.table.item(i, 1).text() for i in range(page.table.rowCount())}
    page.severity_filter.setCurrentIndex(0)
    row = select(page.table, 1, "Firewall rules not reviewed")
    assert page.table.item(row, 6).text() == control.name
    assert page.table.item(row, 5).background().color().name() != page.table.item(row, 0).background().color().name()
    text = page.detail.toPlainText()
    assert "ISAE-2026-07" in text and control.name in text and "No review in the period." in text


def test_the_finding_dialog_round_trips_a_finding(window):
    from riskmesh.gui.dialogs import FindingDialog
    svc = window.svc
    supplier = svc.list_suppliers()[0]
    f = svc.create_finding("Supplier without a contingency plan", "2026-03-02", source_type="SUPPLIER",
                           severity="MEDIUM", status="IN_PROGRESS", due_at="2026-09-30", iso_control="A.5.30",
                           supplier_id=supplier.id, reference="SR-12")
    v = FindingDialog(svc, svc.get_finding(f.id)).values()
    assert v == {"title": "Supplier without a contingency plan", "reference": "SR-12", "source_type": "SUPPLIER",
                 "severity": "MEDIUM", "status": "IN_PROGRESS", "found_at": "2026-03-02", "due_at": "2026-09-30",
                 "closed_at": None, "iso_control": "A.5.30", "control_id": None, "business_unit_id": None,
                 "supplier_id": supplier.id, "owner_id": None, "description": None,
                 "accepted_by": None, "accepted_until": None, "acceptance_reason": None}
    new = FindingDialog(svc).values()
    assert new["found_at"] == date.today().isoformat() and new["status"] == "OPEN" and new["source_type"] == "AUDIT"


def test_new_close_and_delete_a_finding_through_the_page(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = open_page(window, "Findings")
    before = len(svc.list_findings())

    def fill(dialog):
        dialog.title_.setText("Logging not enabled on the file server")
        dialog.severity.setCurrentIndex(dialog.severity.findData("HIGH"))
        dialog.due.setText(ago(-30))
        dialog.iso.setText("a.8.15")
        return True
    monkeypatch.setattr(pages.FindingDialog, "exec", fill)
    page.add()
    made = next(f for f in svc.list_findings() if f.title == "Logging not enabled on the file server")
    assert (made.severity, made.status, made.iso_control) == ("HIGH", "OPEN", "A.8.15")

    def close(dialog):
        dialog.status.setCurrentIndex(dialog.status.findData("CLOSED"))
        return True
    monkeypatch.setattr(pages.FindingDialog, "exec", close)
    page.refresh()
    select(page.table, 1, "Logging not enabled on the file server")
    page.edit()
    closed = svc.get_finding(made.id)
    assert closed.status == "CLOSED" and closed.closed_at == date.today().isoformat()

    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a, **k: ("Recorded twice", True))
    page.refresh()
    select(page.table, 1, "Logging not enabled on the file server")
    page.delete()
    assert len(svc.list_findings()) == before


def test_a_finding_closed_before_it_was_found_is_refused(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = open_page(window, "Findings")
    before = len(svc.list_findings())
    shown = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: shown.append(a))

    def fill(dialog):
        dialog.title_.setText("Impossible dates")
        dialog.found.setText("2026-05-10")
        dialog.closed.setText("2026-05-01")
        return True
    monkeypatch.setattr(pages.FindingDialog, "exec", fill)
    page.add()
    assert len(svc.list_findings()) == before and shown


def test_a_findings_list_is_imported_from_a_file(window, tmp_path, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = open_page(window, "Findings")
    path = tmp_path / "isae-findings.csv"
    path.write_text("Title;Reference;Severity;Found;Status\n"
                    "Access reviews late;ISAE-2026-21;High;2026-04-01;Open\n"
                    "Change log incomplete;ISAE-2026-22;Medium;2026-04-01;Open\n", encoding="utf-8")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *a, **k: (str(path), ""))
    seen = []

    def choose(dialog):
        seen.append(dialog.summary.text())
        dialog.source.setCurrentIndex(dialog.source.findData("ISAE3402"))
        dialog.report.setText("ISAE 3402 Portal")
        dialog.year.setText("2025")
        return True
    monkeypatch.setattr(pages.FindingsImportDialog, "exec", choose)
    told = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: told.append(a[2]))
    page.import_list()
    got = {f.reference: f for f in svc.list_findings() if f.reference in ("ISAE-2026-21", "ISAE-2026-22")}
    assert set(got) == {"ISAE-2026-21", "ISAE-2026-22"}
    assert got["ISAE-2026-21"].source_type == "ISAE3402" and got["ISAE-2026-21"].severity == "HIGH"
    assert (got["ISAE-2026-21"].report_name, got["ISAE-2026-21"].report_year) == ("ISAE 3402 Portal", 2025)
    assert seen and seen[0].startswith("2 findings, 0 of them closed")
    assert told and "2 new" in told[0]
    assert page.table.rowCount() == len(svc.list_findings())


def test_a_viewer_cannot_change_kris_or_findings(window, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    svc = window.svc
    kris, findings = open_page(window, "KRIs"), open_page(window, "Findings")
    for p in (kris, findings):
        p.can_edit = False
    before = (len(svc.list_kris()), len(svc.list_findings()))
    kris.add()
    findings.add()
    findings.import_list()
    select(kris.table, 0, "Phishing simulation click rate")
    kris.add_reading()
    kris.apply_driver()
    assert (len(svc.list_kris()), len(svc.list_findings())) == before
