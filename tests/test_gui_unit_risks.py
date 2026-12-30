"""The page to click through the organisation on."""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton

from riskmesh.config import Settings
from riskmesh.gui import unit_risks
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    w = MainWindow(Settings(backend="memory", user_name="tester"), svc)
    w.open_page("Risks by unit")
    yield w
    w.close()


@pytest.fixture
def page(window):
    return window.stack.currentWidget()


def uid(page, name):
    return next(u for u, row in page.data["units"].items() if row["name"] == name)


def path(page):
    return [w.text() for i in range(page.path.count())
            if isinstance(w := page.path.itemAt(i).widget(), QPushButton)]


def test_down_and_up_through_the_levels(page):
    assert page.unit_id is None and path(page) == ["All organisations"]
    assert page.treemap.items[0][1] == "IT"       # not one box with all of Headquarters
    page.treemap.item_clicked.emit(uid(page, "IT"))
    assert path(page) == ["All organisations", "Headquarters", "IT"]
    assert page.risks.rowCount() == 3 and page.limits.text() == "Above the limit: IT risk tolerance"
    page.go(uid(page, "Software Development"))
    assert [name for _, name, _ in page.treemap.items] == ["Web app data breach"]    # the lowest level: its risks
    page.path.itemAt(2).widget().click()
    assert page.unit_id == uid(page, "Headquarters")


def test_the_controls_worst_first(page):
    assert [page.controls.item(i, 1).text() for i in range(4)] == ["Does not work", "Works partly", "Works", "Works"]
    assert page.cards["controls"].value.text() == "2 of 4"


def test_a_risk_opens_on_the_risks_page(window, page):
    page.go(uid(page, "Finance"))
    risk = page.risks.item(0, 0).data(Qt.UserRole)
    window.pages[window.PAGES.index("Risks")].search.setText("something else")
    page.treemap.item_clicked.emit(risk)
    risks = window.stack.currentWidget()
    assert window.nav.currentRow() == window.PAGES.index("Risks") and risks.table.selected_key() == risk


def test_the_place_and_the_folded_units_are_kept_when_data_changes(page):
    page.go(uid(page, "Finance"))
    page._item(uid(page, "Marketing")).setExpanded(False)
    page.refresh()
    assert page.unit_id == uid(page, "Finance") and page.tree.currentItem().text(0) == "Finance"
    assert not page._item(uid(page, "Marketing")).isExpanded() and page._item(uid(page, "IT")).isExpanded()


def test_a_unit_that_is_gone_leads_to_the_whole_organisation(page):
    unit = page.svc.create_business_unit("Short-lived")
    page.refresh()
    page.go(unit.id)
    assert page.cards["controls"].value.text() == "–" and not page.limits.isVisibleTo(page)
    page.svc.delete_business_unit(unit.id)
    page.refresh()
    assert page.unit_id is None


def test_with_many_risks_the_bad_year_waits_to_be_asked_for(page, monkeypatch):
    monkeypatch.setattr(unit_risks, "FEW_RISKS", 3)
    page.go(uid(page, "Headquarters"))
    assert page.calculate.isVisibleTo(page) and page.cards["p99"].value.text() == "–"
    page.calculate.click()
    assert page.cards["p99"].value.text() != "–" and not page.calculate.isVisibleTo(page)
    page.go(uid(page, "IT"))
    assert not page.calculate.isVisibleTo(page) and page.cards["p99"].value.text() != "–"


def test_what_the_bad_year_leaves_out_is_said_in_danish_too(page):
    from riskmesh.gui import i18n
    assert "that is left out here" in page.notes.text()
    i18n.set_language("da")
    try:
        page.refresh()
        i18n.translate(page)
        assert "korrelerede" in page.notes.text() and "that" not in page.notes.text()
        assert page.cards["controls"].hint.text().startswith("2 virker, 1 delvist")
    finally:
        i18n.set_language("en")
