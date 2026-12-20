"""Smoke tests of the desktop GUI (offscreen). Skipped when PySide6 is not installed."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
from PySide6.QtCore import QEvent, Qt  # noqa: E402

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


def test_every_page_renders_with_data(window):
    for i in range(len(window.PAGES)):
        window.nav.setCurrentRow(i)
        window.pages[i].refresh()
    dashboard, org, risks, controls = (window.pages[window.PAGES.index(n)]
                                       for n in ("Overview", "Organisation", "Risks", "Controls"))
    assert dashboard.top.rowCount() == 5 and dashboard.cards["risks"].value.text() == "7"
    assert org.tree.topLevelItemCount() == 1
    assert risks.table.rowCount() == 7 and controls.table.rowCount() == 10


def test_analysis_page_runs_and_reuses(window):
    page = window.pages[window.PAGES.index("Analysis")]
    page.run(use_cache=True)
    page.run(use_cache=True)
    assert page.stats.rowCount() == 5 and page.history.rowCount() == 1
    assert "stored result" in page.run_info.text()


def test_risk_dialog_round_trip(window):
    from riskmesh.gui.dialogs import RiskDialog
    svc = window.svc
    risk = svc.list_risks()[0]
    dialog = RiskDialog(svc, risk)
    values = dialog.values()
    assert values["frequency"] == risk.frequency and values["impact"] == risk.impact
    dialog.freq.value.setValue(0.25)
    assert "Inherent" in dialog.preview.text()
    with svc.context(reason="test"):
        svc.update_risk(risk.id, **dialog.values())
    entry = svc.list_audit(limit=1)[0]
    assert entry.source == "gui" and entry.user_id.startswith("tester (login ") and entry.reason == "test"
    assert entry.changes["frequency"][1]["rate"] == 0.25


def test_audit_page_verifies(window):
    page = window.pages[window.PAGES.index("Audit log")]
    page.refresh()
    page.verify()
    assert "intact" in page.status.text() and "not anchored" in page.status.text()  # a note, not a dialog
    assert "no anchors" in page.status.toolTip()


def test_viewer_cannot_edit_in_the_desktop_app(app):
    from riskmesh.gui.app import MainWindow
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    svc.create_user("admin", "admin", "correct horse battery")
    viewer = svc.create_user("vera", "viewer", "correct horse battery")
    w = MainWindow(Settings(backend="memory", auth_mode="local"), svc, viewer)
    assert svc.actor == "vera" and w.role == "viewer"
    risks = w.pages[w.PAGES.index("Risks")]
    assert risks.edit_buttons and not any(b.isEnabled() for b in risks.edit_buttons)
    assert not risks.can_edit and not any(a.isEnabled() for a in w.admin_actions)
    w.close()


def test_login_dialog(app):
    from riskmesh.gui.dialogs import LoginDialog
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    svc.create_user("ed", "editor", "correct horse battery")
    d = LoginDialog(svc)
    d.username.setText("ed")
    d.password.setText("wrong password!")
    d.try_login()
    assert d.user is None and "Wrong" in d.message.text()
    d.password.setText("correct horse battery")
    d.try_login()
    assert d.user.username == "ed"


def test_reports_page_closes_and_compares(window):
    page = window.pages[window.PAGES.index("Reports")]
    window.svc.close_period("2026-Q3")
    window.svc.update_risk(window.svc.list_risks()[0].id, frequency={"type": "poisson", "rate": 4})
    window.svc.close_period("2026-Q4")
    page.refresh()
    assert page.periods.rowCount() == 2 and page.trend.rowCount() == 2
    page.compare()
    assert page.bridge.rowCount() == 6 and page.changes.rowCount() == 7


def test_third_party_page_shows_concentration(window):
    page = window.pages[window.PAGES.index("Third parties")]
    page.refresh()
    assert page.table.rowCount() == 3 and page.findings.rowCount() > 0
    page.table.selectRow(0)
    page.show_exposure()
    assert "If " in page.exposure.toPlainText()
    for tab in ("Services", "Customers"):
        page.kind.setCurrentText(tab)
        assert page.table.rowCount() == 3
        page.table.selectRow(0)
        page.show_exposure()
        assert page.exposure.toPlainText()
    from riskmesh.gui.dialogs import CustomerDialog, ServiceDialog, SupplierDialog
    c = window.svc.list_customers()[0]
    values = CustomerDialog(window.svc, c).values()
    assert values["service_ids"] == c.service_ids and values["regulations"] == c.regulations
    s = window.svc.list_services()[0]
    assert ServiceDialog(window.svc, s).values()["supplier_ids"] == s.supplier_ids
    sup = window.svc.list_suppliers()[0]
    assert SupplierDialog(window.svc, sup).values()["subcontractor_ids"] == sup.subcontractor_ids


def test_stress_test_and_outage_fields(window):
    page = window.pages[window.PAGES.index("Third parties")]
    page.refresh()
    page.table.selectRow(0)
    page.run_stress()
    assert "down for 24 hours" in page.exposure.toPlainText()
    from riskmesh.gui.dialogs import RiskDialog
    risk = next(r for r in window.svc.list_risks() if r.outage_hours)
    values = RiskDialog(window.svc, risk).values()
    assert values["outage_hours"] == risk.outage_hours and values["supplier_ids"] == risk.supplier_ids
    assert values["residual_outage_hours"] == risk.residual_outage_hours
    plain = next(r for r in window.svc.list_risks() if not r.outage_hours)
    assert RiskDialog(window.svc, plain).values()["outage_hours"] is None


def test_excel_menu_round_trip(window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    path = str(tmp_path / "data.xlsx")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (path, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (path, ""))
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    window.export_excel()
    window.import_excel()
    assert shown and "matches the stored data" in shown[-1]


def test_portfolio_page_checks_appetite_and_lists_correlations(window):
    page = window.pages[window.PAGES.index("Appetite")]
    window.nav.setCurrentRow(window.PAGES.index("Appetite"))
    assert page.appetites.rowCount() == 2 and page.correlations.rowCount() == 3
    # whether the appetite holds is a verdict: it counts the dependence by default, as the reports do
    assert page.full.isChecked() and "Monte Carlo" in page.check_info.text()
    assert all(page.correlations.item(r, 3).text() for r in range(3))
    page.full.setChecked(False)  # exact, as if independent, and the page says so
    assert "exact" in page.check_info.text() and "correlated" in page.check_info.text()
    assert not any(page.correlations.item(r, 3).text() for r in range(3))
    page.full.setChecked(True)
    window.full_action.setChecked(False)  # the menu for the pages one browses leaves the verdict alone
    assert page.full.isChecked()
    statuses = {page.appetites.item(r, 0).text(): page.appetites.item(r, 3).text() for r in range(2)}
    assert statuses == {"Group risk appetite": "within", "IT risk tolerance": "outside"}
    assert all(page.correlations.item(r, 3).text() for r in range(3))  # achieved loss correlation shown


def test_the_calculation_menu_sets_every_page(window):
    heat = window.pages[window.PAGES.index("Heat map")]
    assert window.svc.calculation["interactive"] == "exact" and not heat.full.isChecked()
    window.full_action.setChecked(True)
    assert window.svc.calculation["interactive"] == "full" and heat.full.isChecked()
    assert window.svc.engine_for("interactive")[0] == "monte_carlo"   # the demo has correlations
    window.full_action.setChecked(False)
    assert not heat.full.isChecked()


def test_appetite_and_correlation_dialogs_round_trip(window):
    from riskmesh.gui.dialogs import AppetiteDialog, CorrelationDialog
    svc = window.svc
    a = svc.list_appetites()[0]
    v = AppetiteDialog(svc, a).values()
    assert v["points"] == a.points and v["business_unit_id"] == a.business_unit_id
    c = svc.list_correlations()[0]
    v = CorrelationDialog(svc, c).values()
    assert (v["risk_a_id"], v["risk_b_id"], v["coefficient"]) == (c.risk_a_id, c.risk_b_id, c.coefficient)


def test_analysis_page_shows_appetite_and_correlation_warning(window):
    page = window.pages[window.PAGES.index("Analysis")]
    page.engine.setCurrentIndex(page.engine.findData("analytic"))
    page.run(use_cache=True)
    assert "not applied" in page.appetite_info.text() and "IT risk tolerance" in page.appetite_info.text()
    page.engine.setCurrentIndex(page.engine.findData("monte_carlo"))
    page.trials.setValue(5_000)
    page.run(use_cache=True)
    assert "correlations applied" in page.appetite_info.text()


def test_incidents_page_shows_deadlines_and_marks_sent(window):
    page = window.pages[window.PAGES.index("Incidents")]
    window.nav.setCurrentRow(window.PAGES.index("Incidents"))
    assert page.table.rowCount() == 1 and page.cards["Deadlines overdue"].value.text() == "1"
    page.table.selectRow(0)
    labels = [page.deadlines.item(r, 0).text() for r in range(page.deadlines.rowCount())]
    assert "NIS2 incident notification" in labels and "Notify East Savings Bank" in labels
    page.deadlines.selectRow(labels.index("Notify East Savings Bank"))
    page.mark(None)
    page.table.selectRow(0)
    status = {page.deadlines.item(r, 0).text(): page.deadlines.item(r, 3).text()
              for r in range(page.deadlines.rowCount())}
    assert status["Notify East Savings Bank"] == "sent late"


def test_incident_dialog_round_trip(window):
    from riskmesh.gui.dialogs import IncidentDialog
    svc = window.svc
    inc = svc.list_incidents()[0]
    v = IncidentDialog(svc, inc).values()
    assert v["detected_at"].replace(" ", "T") == inc.detected_at and v["nis2_significant"] == inc.nis2_significant
    assert v["supplier_ids"] == inc.supplier_ids


def test_evidence_page_calibrates_and_applies(window, monkeypatch):
    page = window.pages[window.PAGES.index("Data")]
    window.nav.setCurrentRow(window.PAGES.index("Data"))
    names = [page.table.item(r, 0).text() for r in range(page.table.rowCount())]
    assert "Database outage" in names
    page.table.selectRow(names.index("Database outage"))
    assert "hosting outage" in page.detail.toPlainText()
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.apply()
    risk = next(r for r in window.svc.list_risks() if r.name == "Database outage")
    assert risk.frequency["rate"] > 2.0
    page.kind.setCurrentText("Observations")
    assert page.table.rowCount() == 9
    page.kind.setCurrentText("Benchmarks")
    assert page.table.rowCount() == 2


def test_observation_and_benchmark_dialogs_round_trip(window):
    from riskmesh.gui.dialogs import BenchmarkDialog, ObservationDialog
    svc = window.svc
    o = next(x for x in svc.list_observations() if x.supplier_id)
    v = ObservationDialog(svc, o).values()
    assert (v["supplier_id"], v["business_unit_id"], v["count"], v["category"]) == (o.supplier_id, None, o.count, o.category)
    b = svc.list_benchmarks()[0]
    v = BenchmarkDialog(svc, b).values()
    assert (v["events_per_year"], v["loss_p10"], v["weight"], v["year"]) == (b.events_per_year, b.loss_p10, b.weight, b.year)
    assert BenchmarkDialog(svc).values()["year"] is None


def test_objectives_page_and_dialog(window):
    from riskmesh.gui.dialogs import ObjectiveDialog
    page = window.pages[window.PAGES.index("Objectives")]
    window.nav.setCurrentRow(window.PAGES.index("Objectives"))
    assert page.table.rowCount() == 4
    names = [page.table.item(r, 0).text() for r in range(4)]
    page.table.selectRow(names.index("Grow sales 10% in 2027"))
    assert "Major customer churn" in page.detail.toPlainText()
    o = window.svc.list_objectives()[0]
    v = ObjectiveDialog(window.svc, o).values()
    assert v["service_ids"] == o.service_ids and v["tolerance_probability"] == pytest.approx(o.tolerance_probability)


def test_decisions_page_values_plans_and_implements(window, monkeypatch):
    page = window.pages[window.PAGES.index("Decisions")]
    window.nav.setCurrentRow(window.PAGES.index("Decisions"))
    names = [page.table.item(r, 0).text() for r in range(page.table.rowCount())]
    assert "Offline backups" in names and "Database high-availability cluster" in names
    page.budget.setValue(400_000)
    page.run_plan()
    assert "Database high-availability cluster" in page.plan.toPlainText()
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.table.selectRow(names.index("Call-back verification of new payees"))
    page.implement()
    c = next(c for c in window.svc.list_controls() if c.name == "Call-back verification of new payees")
    assert c.implementation_status == "IMPLEMENTED"


def test_control_dialog_keeps_costs_and_effect(window):
    from riskmesh.gui.dialogs import ControlDialog
    c = next(c for c in window.svc.list_controls() if c.name == "Second hosting provider")
    v = ControlDialog(window.svc, c).values()
    assert (v["implementation_cost"], v["annual_cost"], v["frequency_reduction"], v["impact_reduction"]) == \
        (c.implementation_cost, c.annual_cost, c.frequency_reduction, c.impact_reduction)


def test_drivers_page_what_if_and_dialogs(window):
    from riskmesh.gui.dialogs import DriverDialog, DriverEffectDialog
    page = window.pages[window.PAGES.index("Drivers")]
    window.nav.setCurrentRow(window.PAGES.index("Drivers"))
    names = [page.table.item(r, 0).text() for r in range(page.table.rowCount())]
    page.table.selectRow(names.index("Patch and access hygiene"))
    assert page.effects.rowCount() == 2
    page.try_level.setValue(0.6)
    page.what_if()
    assert "Ransomware attack" in page.result.toPlainText()
    d = next(d for d in window.svc.list_drivers() if d.name == "Economic climate")
    v = DriverDialog(window.svc, d).values()
    assert (v["level"], v["uncertainty"]) == (d.level, d.uncertainty)
    e = window.svc.list_driver_effects(driver_id=d.id)[0]
    v = DriverEffectDialog(window.svc, e).values()
    assert (v["risk_id"], v["frequency_sensitivity"]) == (e.risk_id, e.frequency_sensitivity)


def test_dialogs_are_freed_when_they_are_no_longer_used(app):
    """
    A signal connected to a lambda that uses the dialog keeps the dialog alive: Qt owns the lambda,
    so even the garbage collector cannot free it. Without a parent it then lived until Python shut
    down, where deleting it sometimes crashed the process after all tests had passed.
    """
    import gc
    import inspect
    import weakref

    from riskmesh.gui import dialogs
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    classes = [c for _, c in inspect.getmembers(dialogs, inspect.isclass)
               if issubclass(c, QtWidgets.QDialog) and c.__module__ == dialogs.__name__ and c is not dialogs.BaseDialog]
    assert len(classes) > 10
    kept = []
    for cls in classes:
        dialog = cls(svc)
        ref = weakref.ref(dialog)
        del dialog
        gc.collect()
        if ref() is not None:
            kept.append(cls.__name__)
            ref().deleteLater()  # while the application is alive, so a failure here is not a crash as well
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert kept == []


def test_changing_the_tab_does_not_look_up_the_old_selection(window, monkeypatch):
    """The table still had the supplier's key when the Services tab asked for that service."""
    errors = []
    monkeypatch.setattr("sys.excepthook", lambda *e: errors.append(e[1]))  # where PySide reports errors in slots
    page = window.pages[window.PAGES.index("Third parties")]
    page.refresh()
    for tab in ("Services", "Customers", "Suppliers"):
        page.table.selectRow(0)
        assert page.exposure.toPlainText()
        page.kind.setCurrentText(tab)
        assert page.table.selected_key() is None and not page.exposure.toPlainText()
    page.table.selectRow(0)  # the first row can be selected again and shows its own exposure
    assert page.exposure.toPlainText().startswith("If ")
    key = page.table.selected_key()
    page.refresh()           # the same tab keeps its selection, e.g. after an edit
    assert page.table.selected_key() == key
    assert errors == []


def test_dialog_controls_still_work(app):
    from riskmesh.gui.dialogs import AppetiteDialog, RiskDialog
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    d = AppetiteDialog(svc)
    buttons = {b.text(): b for b in d.findChildren(QtWidgets.QPushButton)}
    rows = d.points.rowCount()
    buttons["Add point"].click()
    assert d.points.rowCount() == rows + 1
    d.points.setCurrentCell(0, 0)
    buttons["Remove selected"].click()
    assert d.points.rowCount() == rows

    d = RiskDialog(svc)
    for on in (True, False):
        d.has_outage.setChecked(on)
        assert d.outage.isEnabled() is on and d.res_outage.isEnabled() is on
        d.has_residual.setChecked(on)
        assert d.residual_box.isHidden() is not on and ("Residual" in d.preview.text()) is on
    changes = []
    d.impact.changed.connect(lambda: changes.append(1))
    d.impact.kind.setCurrentIndex(d.impact.kind.findData("pert"))
    assert d.impact.pages.currentIndex() == d.impact.kind.currentIndex() and changes
    assert d.values()["impact"]["dist"] == "pert"


def wait_until(app, condition):
    import time
    for _ in range(600):
        app.processEvents()
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("it took too long")


def test_closing_a_period_calculates_in_the_background(app, window, monkeypatch):
    import threading

    from riskmesh.domain import closing
    window.nav.setCurrentRow(window.PAGES.index("Reports"))
    page = window.pages[window.PAGES.index("Reports")]
    shown, questions = [], []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    real, entered, go = closing.simulate, threading.Event(), threading.Event()

    def slow(*args, **kw):
        entered.set()
        assert go.wait(60)
        return real(*args, **kw)

    monkeypatch.setattr(closing, "simulate", slow)
    page.key.setText("2026-11")
    page.close_period()  # returns at once
    wait_until(app, entered.is_set)
    page.close_period()  # a second click does nothing
    wait_until(app, lambda: "blocks" in page.background.progress.labelText())
    assert window.svc.closing_status()["state"] == "running" and window.svc.list_periods() == []
    go.set()
    wait_until(app, lambda: page.background.work is None)
    assert shown == ["2026-11 closed; figures frozen."] and page.periods.rowCount() == 1 and page.background.progress is None

    # uncertain figures: Cancel closes nothing, a reason that is too short neither
    monkeypatch.setattr(closing, "simulate", real)
    monkeypatch.setattr(closing, "MUST_ACCEPT", (("residual", "total", "p99"),))
    monkeypatch.setattr(closing, "TARGET", 1e-6)
    answers = [("", False), ("short", True), ("Accepted by the risk committee", True)]

    def ask(*args, **kw):
        questions.append(args[2])
        return answers.pop(0)

    monkeypatch.setattr(QtWidgets.QInputDialog, "getMultiLineText", ask)
    for closed in (1, 1, 2):
        page.key.setText("2026-10")
        page.close_period()
        wait_until(app, lambda: page.background.work is None)
        assert len(window.svc.list_periods()) == closed
    assert "P99 of Total after controls" in questions[0] and "Give a reason" in shown[-2]
    texts = [page.periods.item(r, 5).text() for r in range(2)]
    assert all(t.startswith("closing-3") for t in texts) and sum("figures accepted" in t for t in texts) == 1
    page.a.setCurrentText("2026-10")
    page.b.setCurrentText("2026-11")
    page.compare()
    assert "is uncertain" in page.method_note.text()


def test_stopping_and_closing_the_window_end_the_calculation(app, monkeypatch):
    import threading

    from riskmesh.domain import closing
    from riskmesh.domain.models import ClosingJob
    from riskmesh.gui.app import MainWindow
    monkeypatch.setattr(closing, "STAGES", (100_000,))  # hours of work
    for how in ("stop", "window"):
        w = MainWindow(Settings(backend="memory", user_name="tester"))
        seed_demo(w.svc)
        w.show()
        page = w.pages[w.PAGES.index("Reports")]
        page.key.setText("2026-11")
        page.close_period()
        wait_until(app, lambda page=page: page.background.how_far[0] > 2)
        try:
            if how == "stop":
                page.background.progress.findChild(QtWidgets.QPushButton).click()
                wait_until(app, lambda page=page: page.background.work is None)
        finally:
            w.close()  # also ends the calculation
        assert page.background.work is None and page.background.progress is None
        assert not [t for t in threading.enumerate() if t.name.startswith("riskmesh-closing")]
        job = w.svc.repo.list(ClosingJob)[0]
        assert job.status == "failed" and "stopped" in job.details and w.svc.list_periods() == []
        w.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_recalculating_a_closing_run_in_the_desktop_app(app, window, monkeypatch):
    """In the background, and only for administrators; ordinary runs are for everyone, as before."""
    shown = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    closing_run = window.svc.prepare_closing().id
    ordinary = window.svc.run_analysis(mode="single", engine="analytic")["run"]["id"]
    page = window.pages[window.PAGES.index("Analysis")]
    selected = [closing_run]
    monkeypatch.setattr(page.history, "selected_key", lambda: selected[0])
    page.is_admin = False
    page.reproduce_selected()
    assert "Only an administrator" in shown[-1] and page.background.work is None
    selected[0] = ordinary
    page.reproduce_selected()
    assert "exactly the stored result" in shown[-1]
    selected[0] = "deleted"
    page.reproduce_selected()
    assert "not found" in shown[-1]
    page.is_admin, selected[0] = True, closing_run
    page.reproduce_selected()
    assert page.background.work is not None  # it returned at once
    wait_until(app, lambda: page.background.work is None)
    assert "exactly the stored result" in shown[-1] and len(shown) == 4


# -- the quantitative views --------------------------------------------------------------------------

def test_risk_profile_what_if_and_save(window):
    risks = window.pages[window.PAGES.index("Risks")]
    window.nav.setCurrentRow(window.PAGES.index("Risks"))
    names = [risks.table.item(i, 0).text() for i in range(risks.table.rowCount())]
    risks.table.selectRow(names.index("Payment fraud"))
    profile = risks.profile
    assert profile.risk_id and profile.curve.curves and profile.counts.values
    profile.rate.setValue(1)
    profile.minimum.setValue(0)
    profile.median.setValue(400_000)
    profile.p90.setValue(1_000_000)
    profile.what_if()
    c = profile.curve.curves
    assert "What-if" in profile.note.text()
    assert abs(c["expected_annual_loss"] - 516_000) < 6_000  # Poisson 1 a year, median 400k, P90 1M
    assert profile.curve.picture().width() > 0
    profile.save()
    risk = window.svc.get_risk(profile.risk_id)
    saved = risk.residual_impact or risk.impact
    assert saved["dist"] == "lognorm_min_p50_p90" and saved["p90"] == 1_000_000
    profile.median.setValue(2_000_000)  # above the P90: no curve, a message instead
    profile.what_if()
    assert "below" in profile.note.text()


def test_heat_map_aggregation_and_scales_pages(window):
    heat = window.pages[window.PAGES.index("Heat map")]
    window.nav.setCurrentRow(window.PAGES.index("Heat map"))
    heat.units.setChecked(True)
    kinds = {p.get("kind") for p in heat.chart.points}
    assert len(heat.chart.points) >= 7 and "unit" in kinds
    risk_point = next(p for p in heat.chart.points if p.get("kind") != "unit")
    heat.clicked(risk_point["id"])
    assert heat.profile.risk_id == risk_point["id"] and heat.profile.curve.curves
    heat.appetite.setValue(100_000)
    assert heat.chart.appetite == 100_000 and heat.chart.picture().width() > 0

    agg = window.pages[window.PAGES.index("Aggregation")]
    window.nav.setCurrentRow(window.PAGES.index("Aggregation"))
    total = sum(v for _, _, v in agg.treemap.items)
    c = agg.curve.curves
    assert c and abs(total - c["expected_annual_loss"]) < 1e-6 * total and c.get("lognormal_cdf")
    unit_id = agg.treemap.items[0][0]
    agg.clicked(unit_id)
    assert agg.unit.currentData() == unit_id
    agg.group.setCurrentIndex(agg.group.findData("category"))
    assert agg.treemap.items and agg.figures.rowCount() == 5

    scales = window.pages[window.PAGES.index("Non-monetary")]
    window.nav.setCurrentRow(window.PAGES.index("Non-monetary"))
    s = window.svc.create_consequence_scale("Safety", ["Minor injury", "Serious injury", "Death"], 50_000, 10)
    rid = window.svc.list_risks()[0].id
    window.svc.update_risk(rid, non_monetary=[{"scale_id": s.id, "level": 2, "probability": 0.1}])
    scales.refresh()
    assert scales.levels.rowCount() == 3 and scales.level_bars.values == [50_000, 500_000, 5_000_000]
    assert scales.by_risk.rowCount() == 1 and "Total including both" in scales.summary.text()


def test_squarify_keeps_areas():
    from PySide6.QtCore import QRectF

    from riskmesh.gui.charts import squarify
    boxes = squarify([6, 6, 4, 3, 2, 2, 1], QRectF(0, 0, 600, 400))
    areas = [b.width() * b.height() for b in boxes]
    assert all(abs(a - v / 24 * 240_000) < 1e-6 for a, v in zip(areas, [6, 6, 4, 3, 2, 2, 1]))


def test_risk_dialog_with_events_and_control_dialog(window):
    from riskmesh.gui.dialogs import ControlDialog, RiskDialog
    svc = window.svc
    risk = svc.list_risks()[0]
    d = RiskDialog(svc, risk)
    d.events = [{"name": "Phishing", "frequency": {"type": "poisson", "rate": 2},
                 "impact": {"dist": "lognorm_p10_p90", "p10": 1_000, "p90": 20_000}},
                {"name": "Insider", "frequency": {"type": "poisson", "rate": 0.1},
                 "consequences": [{"name": "Recovery", "impact": {"dist": "fixed", "value": 50_000}},
                                  {"name": "Fine", "impact": {"dist": "fixed", "value": 100_000}}]}]
    d._events_changed()
    assert d.event_table.rowCount() == 2 and d.inherent_box.isHidden() and "2.1" in d.derived.text()
    assert d.freq.spec()["rate"] == 2.1
    svc.update_risk(risk.id, **d.values())
    stored = svc.get_risk(risk.id)
    assert [e["name"] for e in stored.events] == ["Phishing", "Insider"] and stored.frequency["rate"] == 2.1
    d.close()

    c = ControlDialog(svc)
    assert c.events.count() == 2
    c.events.item(0).setCheckState(Qt.Checked)
    c.freq_red.setValue(40)
    c.in_place.setValue(50)
    assert "Today: prevents 20%" in c.today.text() and "Fully in place: 40%" in c.today.text()
    v = c.values()
    assert v["in_place"] == 0.5 and v["event_ids"] == [stored.events[0]["id"]]
    c.close()


@pytest.fixture
def omin_window(app):
    from riskmesh.gui.app import MainWindow
    from riskmesh.services.datasets import seed
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed(w.svc, "omin")
    w.show()
    yield w
    w.close()


def test_owners_page_shows_the_gaps_and_the_dialog_names_an_owner(omin_window):
    w = omin_window
    page = w.pages[w.PAGES.index("Owners")]
    w.nav.setCurrentRow(w.PAGES.index("Owners"))
    structures = [page.summary.item(i, 0).text() for i in range(page.summary.rowCount())]
    assert structures == ["Line", "Business area", "Programme"] and "no owner" in page.status.text()
    page.summary.selectRow(structures.index("Business area"))
    assert page.gaps.rowCount() == 12
    rid = page.gaps.item(0, 0).data(Qt.UserRole)

    from riskmesh.gui.dialogs import RiskDialog
    svc = w.svc
    area = next(d for d in svc.list_org_dimensions() if d.name == "Business area")
    d = RiskDialog(svc, svc.get_risk(rid))
    combo = d.owner_combos[area.id]
    combo.setCurrentIndex(combo.findData(next(p.id for p in svc.list_persons() if p.name == "Alicia Fontaine")))
    d.add_non_monetary()
    d.non_monetary.cellWidget(d.non_monetary.rowCount() - 1, 1).setValue(3)
    v = d.values()
    assert v["structure_owner_ids"][area.id] and v["non_monetary"][-1]["level"] == 3
    svc.update_risk(rid, **v)
    d.close()
    page.refresh()
    page.summary.selectRow(structures.index("Business area"))
    assert page.gaps.rowCount() == 11
    assert svc.get_risk(rid).non_monetary[-1]["level"] == 3


def test_owners_page_shows_risks_that_may_count_twice(omin_window):
    w = omin_window
    page = w.pages[w.PAGES.index("Owners")]
    w.nav.setCurrentRow(w.PAGES.index("Owners"))
    why = [page.overlap.item(i, 3).text() for i in range(page.overlap.rowCount())]
    assert sum(t.startswith("The same scenario OM-HOST-1") for t in why) == 2
    assert sum(t.startswith("Group HOST") for t in why) == 4 and sum("not decided" in t for t in why) == 2
    assert any("typing error" in t for t in why) and "count twice" in page.overlap_status.text()

    from riskmesh.gui.dialogs import RiskDialog
    svc = w.svc
    rid = next(r.id for r in svc.list_risks() if r.name == "Corruption in public contracts")
    d = RiskDialog(svc, svc.get_risk(rid))
    assert d.scenarios.text() == "OM-LEG-1"
    d.scenarios.setText("")
    svc.update_risk(rid, **d.values())
    d.close()
    page.refresh()
    assert not any("typing error" in page.overlap.item(i, 3).text() for i in range(page.overlap.rowCount()))


def test_tail_heat_map(omin_window):
    w = omin_window
    page = w.pages[w.PAGES.index("Heat map")]
    w.nav.setCurrentRow(w.PAGES.index("Heat map"))
    page.mode.setCurrentIndex(page.mode.findData(99))
    assert page.chart.tail and page.chart.keys == ("events_per_year", "tail_contribution")
    assert len(page.chart.points) >= 30 and not page.appetite.isEnabled()
    assert page.chart.picture().width() > 0
    page.mode.setCurrentIndex(0)
    assert not page.chart.tail and page.appetite.isEnabled()


def test_impact_editor_shows_the_curve_through_two_percentiles(app, monkeypatch):
    from riskmesh.gui import widgets
    monkeypatch.setattr(widgets, "CURRENCY", "EUR")  # amounts say their currency
    from riskmesh.gui.widgets import ImpactEditor, describe_impact
    spec = {"dist": "lognorm_percentiles", "min": 0, "p_low": 50, "low": 40_000, "p_high": 80, "high": 90_000}
    editor = ImpactEditor()
    editor.set_spec(spec)
    assert editor.spec() == spec and editor.preview.isVisibleTo(editor)
    assert "P99" in editor.figures.text() and editor.chart.preview is not None
    editor.fields["lognorm_percentiles"]["high"].setValue(30_000)   # below the lower point
    assert editor.chart.preview is None and "low &lt; high" in editor.figures.text()
    editor.kind.setCurrentIndex(0)
    assert not editor.preview.isVisibleTo(editor)
    assert describe_impact(spec) == "P50 40 t. EUR, P80 90 t. EUR"
    assert ImpactEditor(hours=True).preview is None


def test_names_from_the_data_are_shown_as_text_not_markup(window, monkeypatch):
    """A name in an imported workbook cannot change what the desktop app shows."""
    hostile = "<b>Bank</b><img src='x'>"
    customer = window.svc.list_customers()[0]
    window.svc.update_customer(customer.id, name=hostile)
    page = window.pages[window.PAGES.index("Incidents")]
    window.nav.setCurrentRow(window.PAGES.index("Incidents"))
    page.refresh()
    page.table.selectRow(0)
    text = page.affected.text()
    assert "&lt;b&gt;Bank&lt;/b&gt;&lt;img" in text and "<img" not in text

    from riskmesh.gui import widgets
    shown = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    widgets.show_error(window, ValueError(hostile + "\nnext line"))
    assert shown == ["<p>&lt;b&gt;Bank&lt;/b&gt;&lt;img src=&#x27;x&#x27;&gt;<br>next line</p>"]
