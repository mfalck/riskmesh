"""The desktop GUI's reference data page: the versions, the detail and the checked upload (offscreen). Invented data."""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402

SCENARIOS = {"domain": "AA", "scenarios": [{"id": "AA-1", "title": "First", "description": "Text"},
                                           {"id": "AA-2", "title": "Second"}]}


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    w.show()
    yield w
    w.close()


@pytest.fixture
def page(window):
    i = window.PAGES.index("Reference data")
    window.nav.setCurrentRow(i)
    p = window.pages[i]
    p.refresh()
    return p


def upload(page, monkeypatch, path, accept):
    from riskmesh.gui import pages
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *a, **k: (str(path), ""))
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    seen = []

    def exec_(dialog):
        seen.append(dialog)
        return accept(dialog)
    monkeypatch.setattr(pages.ReferencePreviewDialog, "exec", exec_)
    page.upload()
    return seen


def test_a_file_is_checked_then_stored_and_a_second_one_is_a_new_version(window, page, monkeypatch, tmp_path):
    path = tmp_path / "scenarios.json"
    path.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    seen = upload(page, monkeypatch, path, lambda d: True)
    assert len(seen) == 1 and seen[0].preview["can_be_stored"]
    sets = window.svc.list_reference_data()
    assert len(sets) == 1 and sets[0]["name"] == "scenarios" and sets[0]["number"] == 1
    page.refresh()
    assert page.table.rowCount() == 1
    page.table.selectRow(0)
    assert page.versions.rowCount() == 1
    assert "version 1" in page.detail.toPlainText() and "AA-1" in page.detail.toPlainText()

    newer = {**SCENARIOS, "scenarios": SCENARIOS["scenarios"] + [{"id": "AA-3", "title": "Third"}]}
    path2 = tmp_path / "scenarios-2.json"
    path2.write_text(json.dumps(newer), encoding="utf-8")

    def rename(dialog):  # the same name as the stored data makes a new version of it
        dialog.name.setText("scenarios")
        return True
    seen = upload(page, monkeypatch, path2, rename)
    assert len(seen) == 2  # checked again under the new name
    sets = window.svc.list_reference_data()
    assert len(sets) == 1 and sets[0]["number"] == 2 and len(sets[0]["versions"]) == 2
    page.refresh()
    page.table.selectRow(0)
    assert "Changes since version 1" in page.detail.toPlainText() and "Added: 1" in page.detail.toPlainText()


def test_a_file_with_errors_cannot_be_stored(window, page, monkeypatch, tmp_path):
    path = tmp_path / "broken.json"
    path.write_text(json.dumps({"domain": "AA", "scenarios": [{"id": "AA-1"}]}), encoding="utf-8")
    states = []

    def look(dialog):
        ok = dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Ok)
        states.append((ok.isEnabled(), dialog.report.toPlainText()))
        return False
    upload(page, monkeypatch, path, look)
    assert states and states[0][0] is False and "Errors:" in states[0][1]
    assert window.svc.list_reference_data() == []


def test_a_viewer_cannot_store_reference_data(window, page, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    called = []
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *a, **k: called.append(1) or ("", ""))
    page.can_edit = False
    page.upload()
    assert called == []
