"""The desktop GUI's insurance: the page, the policy dialog, gross and net in the analysis, and the policies
next to the controls in the decisions (offscreen, also in Danish). Invented data only."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import Qt  # noqa: E402

from riskmesh.config import Settings  # noqa: E402
from riskmesh.gui import i18n  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    svc = w.svc
    unit = svc.create_business_unit(name="Group")
    w.risk_ids = [svc.create_risk(unit.id, name, frequency=f, impact=i).id for name, f, i in (
        ("Ransomware", {"type": "poisson", "rate": 0.8}, {"dist": "lognorm_p10_p90", "p10": 1e5, "p90": 5e6}),
        ("Fraud", {"type": "poisson", "rate": 3.0}, {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 4e5}))]
    w.show()
    yield w
    w.close()


def open_page(window, name):
    i = window.PAGES.index(name)
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def test_the_policy_dialog_reads_amounts_as_typed(window):
    from riskmesh.gui.dialogs import PolicyDialog, _amount
    d = PolicyDialog(window.svc)
    for text, value in (("1 000 000", 1e6), ("1.000.000", 1e6), ("1,000,000", 1e6), ("2500,5", 2500.5),
                        ("250000", 250000.0), ("", None)):
        d.limit.setText(text)
        assert _amount(d.limit) == value, text
    d.limit.setText("a lot")
    with pytest.raises(ValueError, match="not an amount"):
        _amount(d.limit)
    d.name.setText("Cyber")
    d.deductible.setText("250.000")
    d.limit.setText("")
    d.premium.setText("150000")
    for i in range(d.risks.count()):
        d.risks.item(i).setCheckState(Qt.Checked)
    v = d.values()
    assert v["deductible"] == 250_000 and v["limit"] is None and v["premium"] == 150_000
    assert v["status"] == "IN_FORCE" and len(v["risk_ids"]) == 2
    policy = window.svc.create_policy(v.pop("name"), v.pop("risk_ids"), **v)
    shown = PolicyDialog(window.svc, policy)
    assert shown.deductible.text() == "250000" and shown.limit.text() == ""


def test_the_page_the_analysis_and_the_decisions(window):
    svc = window.svc
    svc.create_policy("Cyber", window.risk_ids, deductible=250_000, limit=3_000_000, premium=150_000,
                      insurer="Invented Insurance A/S")
    svc.create_policy("Stop loss", window.risk_ids[1:], status="PROPOSED", aggregate_deductible=500_000,
                      premium=40_000)
    page = open_page(window, "Insurance")
    assert page.table.rowCount() == 2 and page.table.item(0, 0).text() == "Cyber"
    assert page.totals.rowCount() == 4 and page.totals.item(0, 0).text() == "Expected annual loss"
    analysis = open_page(window, "Analysis")
    analysis.run(use_cache=True)
    assert "Insurance in force" in analysis.insurance_info.text()
    assert "Net of insurance" in [s.name() for s in analysis.chart.chart().series()]
    decisions = open_page(window, "Decisions")
    assert decisions.insurance.rowCount() == 2 and not decisions.insurance.isHidden()
    decisions.run_plan()
    assert "With the insurance in force" in decisions.plan.toPlainText()
    assert "Alternative: Stop loss" in decisions.plan.toPlainText()


def test_in_danish(window):
    svc = window.svc
    svc.create_policy("Cyber", window.risk_ids, deductible=250_000, premium=150_000)
    i18n.set_language("da")
    try:
        page = open_page(window, "Insurance")
        i18n.translate(window)
        headers = [page.table.horizontalHeaderItem(c).text() for c in range(page.table.columnCount())]
        assert "Selvrisiko" in headers and "Præmie /år" in headers
        analysis = open_page(window, "Analysis")
        analysis.run(use_cache=True)
        i18n.translate(window)
        assert analysis.insurance_info.text().startswith("Forsikring i kraft")
    finally:
        i18n.set_language("en")
