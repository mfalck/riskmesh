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
    names = [n for _, pages in window.GROUPS for p in pages for n in (p[1] if isinstance(p, tuple) else [p])]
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
    checks = nav._rows[row].parent()
    assert checks.text(0) == "Checks of the estimates" and checks.isExpanded() and checks.parent() is calc
    assert not nav._heads[0].isExpanded()          # one group open at a time


def test_a_click_on_a_group_folds_it_and_is_remembered(window):
    nav = window.nav
    status = nav._heads[0]
    assert status.isExpanded()
    before = nav.currentRow()
    nav._clicked(status, 0)
    assert not status.isExpanded()
    assert window.stored[-1] == []
    assert nav.currentRow() == before              # a group is never the current page
    nav._clicked(status, 0)
    assert status.isExpanded() and window.stored[-1] == ["Status"]
    nav._clicked(nav._heads[1], 0)
    assert window.stored[-1] == ["Risk register"] and not status.isExpanded()    # the others shut


def test_a_submenu_folds_and_is_remembered_with_its_group(window):
    nav = window.nav
    nav._clicked(nav._heads[1], 0)
    treatment = next(s for s in nav._subs if s.text(0) == "Treatment")
    assert not treatment.isExpanded()
    nav._clicked(treatment, 0)
    assert window.stored[-1] == ["Risk register", "Treatment"]
    nav._clicked(treatment, 0)
    assert window.stored[-1] == ["Risk register"]


@pytest.mark.parametrize("everything", [True, False])
def test_a_search_finds_a_page_in_any_group_and_leaves_the_menu_as_it_was(window, everything):
    window._show_pages(everything)
    before = shown(window), window.nav.open_groups()
    window.search.setText("ACC")
    assert shown(window) == ["Acceptances"] and window.nav._subs[1].isExpanded()
    window.search.clear()
    assert (shown(window), window.nav.open_groups()) == before
    window.search.setText("sensi")
    window.search.returnPressed.emit()
    assert window.PAGES[window.nav.currentRow()] == "Sensitivity" and window.search.text() == ""
    window.search.setText("no such page")
    window.search.returnPressed.emit()             # nothing found: nothing happens
    assert window.PAGES[window.nav.currentRow()] == "Sensitivity" and shown(window) == []


def test_every_page_is_in_the_go_to_menu(window):
    def names(menu):
        return [n for a in menu.actions() for n in (names(a.menu()) if a.menu() else [a.text()])]
    go = next(a.menu() for a in window.menuBar().actions() if a.text() == "&Go to")
    assert names(go) == window.PAGES
    next(a for a in go.actions()[1].menu().actions() if a.text() == "Controls").trigger()
    assert window.PAGES[window.nav.currentRow()] == "Controls"


def test_the_window_fits_a_small_screen_and_only_the_page_shown_sets_its_size(app, window):
    size = window.minimumSizeHint()
    assert size.width() <= 700 and size.height() <= 700
    wide = max(window.pages, key=lambda p: p.minimumSizeHint().width())
    window.nav.setCurrentRow(0)
    assert window.stack.minimumSizeHint().width() < wide.minimumSizeHint().width()
    window.nav.setCurrentRow(window.pages.index(wide))
    assert window.stack.minimumSizeHint() == wide.minimumSizeHint()


def shown(window):
    return [p for p, item in zip(window.PAGES, window.nav._rows) if not item.isHidden() and not item.parent().isHidden()]


def test_the_usual_pages_first_and_all_with_one_click(app, window):
    window._show_pages(False)
    assert shown(window) == [p for p in window.PAGES if p in window.USUAL] and len(window.USUAL) == 11
    visible = [h for h in window.nav._heads if not h.isHidden()]
    assert all(h.isExpanded() for h in visible)
    assert window.nav._rows[window.PAGES.index("Weak links")].parent().text(0) == "Calculations"   # no submenus here
    window.nav._clicked(visible[0], 0)             # folding one here does not change what is open among all pages
    assert window.stored == []
    window.all_pages.click()
    assert shown(window) == window.PAGES and window.stored == [True]
    assert window.nav.open_groups() == ["Status"]
    assert window.nav._rows[window.PAGES.index("Weak links")].parent().text(0) == "Further questions"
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
        assert window.stored[-1] == ["Setup"]
    finally:
        i18n.set_language("en")
