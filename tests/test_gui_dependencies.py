"""The desktop GUI's Dependencies page (offscreen). Invented data only."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.services.demo import seed_demo  # noqa: E402


@pytest.fixture
def window():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.show()
    yield w
    w.close()
    app.processEvents()


def open_page(window, name):
    i = window.PAGES.index(name)
    window.nav.setCurrentRow(i)
    window.pages[i].refresh()
    return window.pages[i]


def names(table):
    return [table.item(i, 0).text() for i in range(table.rowCount())]


def test_follow_a_failed_control_onwards_and_back(window):
    svc = window.svc
    page = open_page(window, "Dependencies")
    trouble = svc.dependency_troubles()["troubles"][0]
    assert names(page.failed)[0] == trouble["name"] and page.failed.item(0, 2).text() == "Latest test failed"
    page.failed.selectRow(0)
    page._follow_failed()
    assert page.tabs.currentIndex() == 1 and page.choice.currentText() == trouble["name"]
    assert page.kind.currentData() == "control" and "Latest test failed" in page.state.text()
    first = svc.dependencies(trouble["id"])["affects"][0]
    assert first["name"] in names(page.affects)
    assert "reduces" in page.affects.item(0, 5).text()

    page.affects.selectRow(0)
    page._follow_affects()
    assert page.choice.currentText() == first["name"] and trouble["name"] in names(page.behind)
    page.go_back()
    assert page.choice.currentText() == trouble["name"]


def test_only_direct_links_and_an_item_that_is_deleted(window):
    svc = window.svc
    page = open_page(window, "Dependencies")
    control = next(c for c in svc.list_controls() if c.name == "Offline backups")
    customer = svc.list_customers()[0]
    page.follow(control.id)
    everything = page.affects.rowCount()
    page.direct.setChecked(True)
    assert 0 < page.affects.rowCount() < everything
    page.follow(customer.id)
    with svc.context(reason="Replaced"):   # its recorded tests go with it
        svc.delete_control(control.id)
    while page.earlier:
        page.go_back()                       # the deleted control is passed over
    page.refresh()
    assert page.choice.currentText() != "Offline backups" and not page.back.isEnabled()


def test_an_empty_workspace(window):
    from riskmesh.gui.pages import DependenciesPage
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    page = DependenciesPage(RiskService(MemoryRepository()), lambda: None)
    page.refresh()
    page.go_back()
    assert page.failed.rowCount() == 0 and page.affects.rowCount() == 0


def test_the_drawing_has_the_item_in_the_middle_and_the_links_both_ways(window):
    svc = window.svc
    page = open_page(window, "Dependencies")
    control = next(c for c in svc.list_controls() if c.name == "Offline backups")
    page.follow(control.id)
    found = svc.dependencies(control.id)
    drawing = page.drawing
    assert page.views.tabText(1) == "Drawing"
    middle = drawing.nodes[("", control.id)]
    assert middle.pos().x() == 0 and middle.name == "Offline backups"
    ahead = {i for side, i in drawing.nodes if side == "affects"}
    assert ahead == {r["id"] for r in found["affects"]}
    assert {i for side, i in drawing.nodes if side == "behind"} == {r["id"] for r in found["behind"]}
    for r in found["affects"]:          # one column per step, to the right
        assert drawing.nodes[("affects", r["id"])].pos().x() > 0
    for r in found["behind"]:
        assert drawing.nodes[("behind", r["id"])].pos().x() < 0
    assert len(drawing.edges) == len(found["affects"]) + len(found["behind"])
    first = found["affects"][0]
    assert (control.id, first["id"], "reduces") in drawing.edges   # in the links' direction

    drawing.followed.emit(first["id"])                              # a double-click follows it
    assert page.choice.currentText() == first["name"] and ("", first["id"]) in drawing.nodes
    page.go_back()
    assert ("", control.id) in drawing.nodes

    page.direct.setChecked(True)
    assert all(drawing.nodes[k].pos().x() in (-300.0, 0.0, 300.0) for k in drawing.nodes)


def test_double_clicking_an_item_in_the_drawing_follows_it(window):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    page = open_page(window, "Dependencies")
    control = next(c for c in window.svc.list_controls() if c.name == "Offline backups")
    page.follow(control.id)
    page.views.setCurrentIndex(1)
    window.resize(1400, 900)
    QtWidgets.QApplication.processEvents()
    drawing = page.drawing
    key, node = next((k, n) for k, n in drawing.nodes.items() if k[0] == "affects")
    at: QPoint = drawing.mapFromScene(node.scenePos())
    QTest.mouseDClick(drawing.viewport(), Qt.MouseButton.LeftButton, pos=at)
    assert page.item_id == key[1]


def test_the_drawing_of_an_empty_workspace_is_empty():
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui.pages import DependenciesPage
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    page = DependenciesPage(RiskService(MemoryRepository()), lambda: None)
    page.refresh()
    assert page.drawing.nodes == {} and page.drawing.edges == []
    page.drawing.fit()
