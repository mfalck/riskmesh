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
