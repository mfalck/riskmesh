"""The desktop GUI's import of an assessment sheet (offscreen). Invented data only."""

import io
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from openpyxl import Workbook, load_workbook  # noqa: E402

from riskmesh.config import Settings  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    w.svc.create_business_unit("IT")
    w.show()
    yield w
    w.close()


def sheet_file(tmp_path, rows):
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    path = tmp_path / "register.xlsx"
    wb.save(path)
    return str(path)


def test_columns_preview_scale_and_import(window, tmp_path):
    from riskmesh.gui.sheet_import import SheetImportDialog
    svc = window.svc
    path = sheet_file(tmp_path, [["Risiko", "Afdeling", "S", "K", "Score"], ["Nedbrud", "IT", 3, 4, None],
                                 ["Brand", "IT", None, None, 12]])
    d = SheetImportDialog(svc, path=path)
    assert d.preview["counts"]["draft"] == 1 and d.preview["counts"]["error"] == 1 and not d.import_button.isEnabled()  # S and K are not recognised
    d.columns["likelihood"].setCurrentIndex(d.columns["likelihood"].findData("S"))
    d.columns["consequence"].setCurrentIndex(d.columns["consequence"].findData("K"))
    d.columns["name"].setCurrentIndex(d.columns["name"].findData("Risiko"))
    d.columns["unit"].setCurrentIndex(d.columns["unit"].findData("Afdeling"))
    d.columns["score"].setCurrentIndex(d.columns["score"].findData("Score"))
    d.run_preview(by_hand=True)
    assert d.table.rowCount() == 2 and d.table.item(0, 1).text() == "New"
    assert d.table.item(1, 1).text() == "Draft: assess first"
    assert not d.scale.isHidden() and "Likelihood 1:" in d.scale.toPlainText()
    assert not d.import_button.isEnabled()
    d.confirm.setChecked(True)
    assert d.import_button.isEnabled()
    d.mapping.setEditText("Gammelt register")
    d.do_import()
    assert d.result and len(d.result["created"]) == 1
    assert svc.list_risks()[0].method_inputs["likelihood"] == 3
    again = SheetImportDialog(svc)
    assert again.mapping.findText("Gammelt register") >= 0


def test_the_risks_page_sends_a_sheet_out(window, tmp_path, monkeypatch):
    from riskmesh.gui import sheet_import
    page = window.pages[window.PAGES.index("Risks")]
    out = tmp_path / "out.xlsx"
    monkeypatch.setattr(sheet_import.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a, **k: None)
    page.send_out()
    assert load_workbook(io.BytesIO(out.read_bytes())).sheetnames == ["Guide", "Risks", "Lists"]
    assert "No drafts" in sheet_import.drafts_text(window.svc)
