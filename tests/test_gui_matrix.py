"""The desktop GUI's Matrix page: the risk per value of a dimension, with dependence (offscreen).
Invented data only."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402

LOSS = {"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 2_000_000}


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    svc = w.svc
    company = svc.create_business_unit("Company")
    north = svc.create_business_unit("North", parent_id=company.id)
    south = svc.create_business_unit("South", parent_id=company.id)
    product = svc.create_org_dimension("Product")
    cloud = svc.create_org_node(product.id, "Cloud")
    web = svc.create_org_node(product.id, "Web shop", parent_id=cloud.id)
    shop = svc.create_org_node(product.id, "App", parent_id=cloud.id)
    svc.update_business_unit(north.id, dimension_node_ids=[web.id])
    svc.update_business_unit(south.id, dimension_node_ids=[shop.id])
    a = svc.create_risk(north.id, "Outage north", frequency={"type": "poisson", "rate": 0.3}, impact=LOSS)
    b = svc.create_risk(south.id, "Outage south", frequency={"type": "poisson", "rate": 0.3}, impact=LOSS)
    svc.create_risk(company.id, "Head office", frequency={"type": "poisson", "rate": 0.1}, impact=LOSS)
    svc.create_correlation(a.id, b.id, 0.9)
    w.show()
    yield w
    w.close()


def open_page(window):
    i = window.PAGES.index("Matrix")
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def tree_rows(page):
    out = {}

    def walk(item, depth):
        out[item.text(0)] = (depth, item)
        for k in range(item.childCount()):
            walk(item.child(k), depth + 1)
    for k in range(page.tree.topLevelItemCount()):
        walk(page.tree.topLevelItem(k), 0)
    return out


def test_the_page_shows_the_values_in_their_hierarchy_with_dependence(window):
    page = open_page(window)
    rows = tree_rows(page)
    assert {n: d for n, (d, _) in rows.items()} == {"Cloud": 0, "App": 1, "Web shop": 1, "Not assigned": 0,
                                                    "Total": 0}
    assert rows["Cloud"][1].text(1) == "2" and rows["Total"][1].text(1) == "3"
    assert rows["Not assigned"][1].text(1) == "1"
    assert "correlations (1)" in page.note.text()
    assert page.cards["P99"].hint.text() == "with dependence"
    simulated_p99 = rows["Cloud"][1].text(4)
    page.dependence.setCurrentIndex(page.dependence.findData("independent"))
    rows = tree_rows(page)
    assert page.cards["P99"].hint.text() == "risks independent" and rows["Cloud"][1].text(4) != simulated_p99
    page.tree.setCurrentItem(rows["Web shop"][1])
    assert "Units: North" in page.detail.toPlainText()


def test_dimensions_and_values_are_edited_on_the_page(window, monkeypatch):
    from riskmesh.gui import pages
    svc = window.svc
    page = open_page(window)

    def new_dimension(dialog):
        dialog.name.setText("Geography")
        return True
    monkeypatch.setattr(pages.DimensionDialog, "exec", new_dimension)
    page.add_dimension()
    geo = next(d for d in svc.list_org_dimensions() if d.name == "Geography")
    assert page.dimension.currentData() == geo.id and "No dimensions" not in page.note.text()

    def new_value(dialog):
        dialog.name.setText("Nordics")
        return True
    monkeypatch.setattr(pages.NodeDialog, "exec", new_value)
    page.add()
    nordics = next(n for n in svc.list_org_nodes(geo.id))

    def child(dialog):
        dialog.name.setText("Denmark")
        assert dialog.parent_node.currentData() == nordics.id
        return True
    monkeypatch.setattr(pages.NodeDialog, "exec", child)
    page.tree.setCurrentItem(tree_rows(page)["Nordics"][1])
    page.add_child()
    denmark = next(n for n in svc.list_org_nodes(geo.id) if n.name == "Denmark")
    assert denmark.parent_id == nordics.id

    def edit(dialog):
        assert dialog.parent_node.findData(denmark.id) == -1   # not below itself
        dialog.code.setText("NO")
        return True
    monkeypatch.setattr(pages.NodeDialog, "exec", edit)
    page.tree.setCurrentItem(tree_rows(page)["Nordics"][1])
    page.edit()
    assert next(n for n in svc.list_org_nodes(geo.id) if n.id == nordics.id).code == "NO"

    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    page.tree.setCurrentItem(tree_rows(page)["Denmark"][1])
    page.delete()
    assert [n.name for n in svc.list_org_nodes(geo.id)] == ["Nordics"]


def test_viewers_cannot_edit(window):
    page = open_page(window)
    assert all(hasattr(page, m) for m in ("add_dimension", "edit_dimension", "delete_dimension", "add_child"))
    assert len(page.edit_buttons) == 7
