"""The desktop GUI's sandboxes page: make, extend, move results back, archive and delete (offscreen). Invented data."""

import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
pytest.importorskip("sqlalchemy")

from PySide6.QtCore import Qt  # noqa: E402

from riskmesh import bootstrap  # noqa: E402
from riskmesh.config import Settings  # noqa: E402
from riskmesh.services.demo import seed_demo  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, tmp_path):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester", sandbox_path=str(tmp_path / "sandboxes")))
    seed_demo(w.svc)
    w.show()
    yield w
    w.close()


@pytest.fixture
def page(window, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    i = window.PAGES.index("Sandboxes")
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def make(page, monkeypatch, title, source="empty"):
    from riskmesh.gui import pages

    def fill(dialog):
        dialog.title_.setText(title)
        dialog.source.setCurrentIndex(dialog.source.findData(source))
        return True
    monkeypatch.setattr(pages.SandboxDialog, "exec", fill)
    page.add()
    page.refresh()
    return next(r for r in page.svc.list_sandboxes() if r.title == title)


def select(page, slug):
    page.table.selectRow(next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).text().endswith(slug)))


def test_make_extend_archive_and_delete(window, page, monkeypatch):
    record = make(page, monkeypatch, "Hosting supplier change", "copy")
    assert page.table.rowCount() == 1 and page.table.item(0, 2).text() == "active"
    sandbox = bootstrap.open_sandbox(window.svc, window.settings, record.slug)
    assert len(sandbox.list_risks()) == len(window.svc.list_risks())  # a copy of everything
    sandbox.repo.close()

    later = (date.today() + timedelta(days=200)).isoformat()
    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a, **k: (later, True))
    select(page, record.slug)
    page.extend()
    assert window.svc.get_sandbox(record.slug).expires_on == later

    page.refresh()
    select(page, record.slug)
    page.archive()
    assert window.svc.get_sandbox(record.slug).status == "archived"

    page.refresh()
    select(page, record.slug)
    page.delete()
    assert window.svc.get_sandbox(record.slug).status == "deleted"
    page.refresh()
    assert page.table.rowCount() == 0
    page.show_deleted.setChecked(True)
    assert page.table.rowCount() == 1


def test_results_are_moved_back_after_a_check(window, page, monkeypatch):
    from riskmesh.gui import pages
    record = make(page, monkeypatch, "Ransomware study", "copy")
    sandbox = bootstrap.open_sandbox(window.svc, window.settings, record.slug, "tester")
    unit = sandbox.list_business_units()[0]
    sandbox.create_risk(unit.id, "Ransomware on backups",
                        {"type": "poisson", "rate": 0.1},
                        {"dist": "lognorm_p10_p90", "p10": 50_000.0, "p90": 900_000.0})
    sandbox.repo.close()
    before = len(window.svc.list_risks())

    def tick_and_move(dialog):
        names = [dialog.table.item(r, 3).text() for r in range(dialog.table.rowCount())]
        row = names.index("Ransomware on backups")
        dialog.table.item(row, 0).setCheckState(Qt.Checked)
        assert not dialog.move_btn.isEnabled()  # check first
        dialog.check()
        assert dialog.move_btn.isEnabled() and "Ready to move" in dialog.result.toPlainText()
        dialog.accept()
        return True
    monkeypatch.setattr(pages.PromoteDialog, "exec", tick_and_move)
    select(page, record.slug)
    page.promote()
    assert len(window.svc.list_risks()) == before + 1
    assert any(r.name == "Ransomware on backups" for r in window.svc.list_risks())


def test_a_viewer_cannot_make_sandboxes(window, page, monkeypatch):
    from riskmesh.gui import pages
    called = []
    monkeypatch.setattr(pages.SandboxDialog, "exec", lambda d: called.append(d) or False)
    page.can_edit = False
    page.add()
    assert called == [] and window.svc.list_sandboxes() == []
