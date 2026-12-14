"""
Importing an organisation's own risk assessment sheet in the desktop application (docs/SHEET_IMPORT.md):
choose the file, check or choose the columns, see what every row would do, confirm the scale, import.
The service decides everything; this only shows it.
"""

from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..domain import sheet_import as sheet
from ..services import RiskService
from .dialogs import _unit_combo
from .theme import role
from .widgets import guarded

ACTION_TEXT = {"new": "New", "update": "Update", "unchanged": "Unchanged", "draft": "Draft: assess first",
               "error": "Not imported"}
NOT_USED = "(not used)"


class SheetImportDialog(QDialog):
    """Import an assessment sheet: columns, preview, scale, import."""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None, path: Optional[str] = None):
        super().__init__(parent)
        self.svc = svc
        self.setWindowTitle("Import an assessment sheet")
        self.resize(1100, 760)
        self.content: Optional[bytes] = None
        self.filename = ""
        self.preview: Optional[Dict[str, Any]] = None
        self.result: Optional[Dict[str, Any]] = None
        layout = QVBoxLayout(self)
        intro = QLabel("Your own risk register as it is: one row per risk with a department and either likelihood "
                       "and consequence 1-5 or min, likely and max for the events per year and the loss of one "
                       "event. Nothing is stored until you import, and the file is archived as it was received.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        top = QFormLayout()
        file_row = QHBoxLayout()
        self.file = QLineEdit()
        self.file.setReadOnly(True)
        self.file.setPlaceholderText("Choose a workbook (.xlsx)")
        browse = QPushButton("Choose file…")
        browse.clicked.connect(self.choose_file)
        file_row.addWidget(self.file, 1)
        file_row.addWidget(browse)
        top.addRow("File", file_row)
        self.mapping = QComboBox()
        self.mapping.setEditable(True)
        self.mapping.addItem("")
        for m in svc.sheet_mappings():
            self.mapping.addItem(m["name"])
        self.mapping.setToolTip("A name for these column choices: saved with the import, and used again for the "
                                "same kind of sheet")
        self.mapping.activated.connect(self.use_saved_mapping)
        top.addRow("Column choices", self.mapping)
        self.unit = _unit_combo(svc, None, allow_none=True)
        top.addRow("Department of rows without one", self.unit)
        self.unit.currentIndexChanged.connect(lambda *_: self.run_preview(by_hand=self.preview is not None))
        self.source = QLineEdit()
        self.source.setPlaceholderText("e.g. HR, annual review 2026")
        top.addRow("Where it came from", self.source)
        layout.addLayout(top)
        split = QSplitter(Qt.Horizontal)
        cols_box = QGroupBox("Columns")
        cols_layout = QFormLayout(cols_box)
        self.columns: Dict[str, QComboBox] = {}
        for f in sheet.FIELDS:
            combo = QComboBox()
            combo.addItem(NOT_USED, "")
            self.columns[f] = combo
            cols_layout.addRow(sheet.LABELS[f], combo)
        split.addWidget(cols_box)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        again = QPushButton("Preview with these columns")
        again.clicked.connect(lambda: self.run_preview(by_hand=True))
        right_layout.addWidget(again, 0, Qt.AlignLeft)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        right_layout.addWidget(self.summary)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Row", "What happens", "Risk", "Department", "Owner", "Notes"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        right_layout.addWidget(self.table, 1)
        split.addWidget(right)
        split.setSizes([330, 770])
        layout.addWidget(split, 1)
        self.scale = QPlainTextEdit()
        self.scale.setReadOnly(True)
        self.scale.setFixedHeight(120)
        self.scale.hide()
        layout.addWidget(self.scale)
        self.confirm = QCheckBox("Convert the levels 1-5 on this scale (each risk is marked as converted from a "
                                 "score until it is assessed in RiskMesh)")
        self.confirm.hide()
        self.confirm.toggled.connect(self._enable)
        layout.addWidget(self.confirm)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.import_button = buttons.addButton("Import", QDialogButtonBox.AcceptRole)
        self.import_button.setEnabled(False)
        buttons.accepted.connect(self.do_import)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if path:
            self.load(path)

    # -- the file and the columns ---------------------------------------------------------------

    def choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import an assessment sheet", "", "Excel workbook (*.xlsx)")
        if path:
            self.load(path)

    def load(self, path: str) -> None:
        self.content = Path(path).read_bytes()
        self.filename = Path(path).name
        self.file.setText(path)
        self.run_preview(by_hand=False)

    def use_saved_mapping(self) -> None:
        if self.content is not None:
            self.run_preview(by_hand=False)

    def _chosen(self) -> Dict[str, str]:
        return {f: c.currentData() or "" for f, c in self.columns.items()}

    def _unit_id(self) -> Optional[str]:
        return self.unit.currentData() or None

    def _mapping_name(self) -> Optional[str]:
        return self.mapping.currentText().strip() or None

    def run_preview(self, by_hand: bool) -> None:
        if self.content is None:
            return
        saved = {m["name"] for m in self.svc.sheet_mappings()}
        name = self._mapping_name()
        mapping = self._chosen() if by_hand else None
        if not by_hand and name not in saved:
            name_for_lookup = None
        else:
            name_for_lookup = name
        content = self.content
        p = guarded(self, lambda: self.svc.preview_sheet(content, self.filename, None, mapping, name_for_lookup,
                                                         self._unit_id()))
        if p is None:
            self.preview = None
            self.summary.setText("Choose the columns of the risk's name and its estimate, then preview again.")
            self.table.setRowCount(0)
            self._enable()
            return
        self.preview = p
        self._show_columns(p)
        self._show_rows(p)
        self._show_scale(p)
        self._enable()

    def _show_columns(self, p: Dict[str, Any]) -> None:
        for f, combo in self.columns.items():
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(NOT_USED, "")
            for h in p["headers"]:
                combo.addItem(h, h)
            combo.setCurrentIndex(max(0, combo.findData(p["columns"].get(f, ""))))
            combo.blockSignals(False)

    def _show_rows(self, p: Dict[str, Any]) -> None:
        c = p["counts"]
        self.summary.setText(f"Sheet '{p['sheet']}', header in row {p['header_row']}: {c['new']} new, "
                             f"{c['update']} updated, {c['unchanged']} unchanged, {c['draft']} drafts to assess "
                             f"first, {c['error']} not imported.")
        self.table.setRowCount(len(p["rows"]))
        for i, r in enumerate(p["rows"]):
            notes = "; ".join(r["problems"] + r["warnings"] + ([f"changes: {', '.join(r['changes'])}"]
                                                                if r.get("changes") else []))
            for j, text in enumerate((str(r["row"]), ACTION_TEXT[r["action"]], r["name"] or "", r["unit"] or "",
                                      r["owner"] or "", notes)):
                item = QTableWidgetItem(text)
                if j == 1 and r["action"] in ("error", "draft"):
                    item.setForeground(Qt.red if r["action"] == "error" else Qt.darkYellow)
                item.setToolTip(text)
                self.table.setItem(i, j, item)
        self.table.resizeColumnsToContents()

    def _show_scale(self, p: Dict[str, Any]) -> None:
        scale = p["scale"]
        self.scale.setVisible(bool(scale))
        self.confirm.setVisible(bool(scale))
        if not scale:
            self.confirm.setChecked(False)
            return
        lines = ["Levels 1-5 are converted on the scoring scale (" + scale["method"] + "):"]
        lines += [f"Likelihood {x['level']}: {x['text']}" for x in scale["likelihood"]]
        lines += [f"Consequence {x['level']}: {x['text']}" for x in scale["consequence"]]
        self.scale.setPlainText("\n".join(lines))

    def _enable(self) -> None:
        p = self.preview
        ok = bool(p) and (p["counts"]["new"] + p["counts"]["update"]) > 0 \
            and (not p["needs_scale_confirmation"] or self.confirm.isChecked())
        self.import_button.setEnabled(ok)

    # -- importing --------------------------------------------------------------------------------

    def do_import(self) -> None:
        if self.content is None or self.preview is None:
            return
        content = self.content
        mapping = self._chosen()
        result = guarded(self, lambda: self.svc.import_sheet(
            content, self.filename, self.preview["sheet"] if self.preview else None, mapping, self._mapping_name(),
            self._unit_id(), self.confirm.isChecked(), self.source.text().strip() or None))
        if result is not None:
            self.result = result
            self.accept()


def save_template(parent: QWidget, svc: RiskService, unit_id: Optional[str]) -> Optional[str]:
    """Writes the workbook to send out; returns the path."""
    path, _ = QFileDialog.getSaveFileName(parent, "Assessment sheet to send out", "risk-assessment.xlsx",
                                          "Excel workbook (*.xlsx)")
    if not path:
        return None

    def write() -> bool:
        Path(path).write_bytes(svc.assessment_template(unit_id))
        return True
    return path if guarded(parent, write) else None


def drafts_text(svc: RiskService) -> str:
    rows = svc.sheet_drafts()
    if not rows:
        return "No drafts: every imported row has been assessed."
    return "\n".join(f"{d['name']} ({d['unit'] or '?'}): {d['score'] or d['colour']} - {d['filename']} row {d['row']}"
                     for d in rows)


__all__ = ["SheetImportDialog", "drafts_text", "role", "save_template"]
