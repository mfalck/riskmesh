"""The sidebar: the pages in groups that fold, and a page still found by its row."""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from riskmesh.config import Settings
from riskmesh.gui import i18n


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, monkeypatch):
    from riskmesh.gui.app import MainWindow
    stored = []
    monkeypatch.setattr(MainWindow, "_open_groups", lambda self: list(self.OPEN_GROUPS))
    monkeypatch.setattr(MainWindow, "_store_open_groups", lambda self, groups: stored.append(groups))
    monkeypatch.setattr(MainWindow, "_all_pages", lambda self: True)
    monkeypatch.setattr(MainWindow, "_store_all_pages", lambda self, everything: stored.append(everything))
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    w.stored = stored
    yield w
    w.close()


def test_every_page_is_in_exactly_one_group(window):
    names = [p for _, pages in window.GROUPS for p in pages]
    assert len(names) == len(set(names)) == len(window.pages) == window.nav.count()
    assert names == window.PAGES


def test_a_page_opens_its_shut_group_and_keeps_its_row(window):
    nav = window.nav
    calc = next(h for h in nav._heads if h.text(0) == "Calculations")
    assert not calc.isExpanded()                   # shut until the user opens it
    row = window.PAGES.index("Sensitivity")
    nav.setCurrentRow(row)
    assert calc.isExpanded() and nav.currentRow() == row
    assert window.stack.currentWidget() is window.pages[row]
    assert window.stored == []                     # opening it for a page is not the user's choice


def test_a_click_on_a_group_folds_it_and_is_remembered(window):
    nav = window.nav
    status = nav._heads[0]
    assert status.isExpanded()
    before = nav.currentRow()
    nav._clicked(status, 0)
    assert not status.isExpanded()
    assert window.stored[-1] == ["Risk register"]
    assert nav.currentRow() == before              # a group is never the current page
    nav._clicked(status, 0)
    assert status.isExpanded() and window.stored[-1] == ["Status", "Risk register"]


def shown(window):
    return [p for p, item in zip(window.PAGES, window.nav._rows) if not item.isHidden() and not item.parent().isHidden()]


def test_the_usual_pages_first_and_all_with_one_click(app, window):
    window._show_pages(False)
    assert shown(window) == [p for p in window.PAGES if p in window.USUAL] and len(window.USUAL) == 10
    visible = [h for h in window.nav._heads if not h.isHidden()]
    assert all(h.isExpanded() for h in visible) and "Calculations" not in [h.text(0) for h in visible]
    window.nav._clicked(visible[0], 0)             # folding one here does not change what is open among all pages
    assert window.stored == []
    window.all_pages.click()
    assert shown(window) == window.PAGES and window.stored == [True]
    assert window.nav.open_groups() == ["Status", "Risk register"]
    window.all_pages.click()
    assert window.stored == [True, False] and window.all_pages.text() == "Show all pages"


def test_a_page_that_is_not_among_the_usual_is_shown_when_it_is_opened(window):
    window._show_pages(False)
    row = window.PAGES.index("Sensitivity")
    window.nav.setCurrentRow(row)                  # as the guided tour does
    assert window.nav.currentRow() == row and "Sensitivity" in shown(window) and "Aggregation" not in shown(window)
    window._show_pages(True)
    window._show_pages(False)
    assert "Sensitivity" in shown(window)          # the page one is on is not taken away


def test_groups_are_remembered_by_their_english_names(app, window):
    i18n.set_language("da")
    try:
        i18n.translate(window)
        heads = [h.text(0) for h in window.nav._heads]
        assert "Beregninger" in heads and "Opsætning" in heads
        window.nav._clicked(window.nav._heads[-1], 0)
        assert window.stored[-1] == ["Status", "Risk register", "Setup"]
    finally:
        i18n.set_language("en")
