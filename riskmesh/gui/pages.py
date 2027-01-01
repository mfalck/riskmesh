"""The pages of the main window. Each has refresh(); the window calls it after any change."""

import functools
import html
import json
import os
from concurrent.futures import Future
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCharts import QChart, QChartView, QLineSeries, QLogValueAxis, QValueAxis
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..domain import backtest, files
from ..domain.errors import DomainError
from ..domain.models import FINDING_SOURCES, FINDING_STATUSES, RISK_EVENT_TYPES, SEVERITIES
from ..services import RiskService
from ..services.closing import PreparationStopped, UncertainFigures, describe_uncertain
from ..services.decision_log import LOOK
from . import effectiveness, theme
from .dialogs import (
    AcceptanceDialog,
    AppetiteDialog,
    AssetDialog,
    AssuranceReportsDialog,
    BenchmarkDialog,
    ControlDialog,
    ControlTestDialog,
    CorrelationDialog,
    CustomerDialog,
    CustomerReportDialog,
    DecideDialog,
    DecisionDialog,
    DecisionReviewDialog,
    DimensionDialog,
    DoraMajorIncidentsDialog,
    DriverDialog,
    DriverEffectDialog,
    FindingDialog,
    FindingsImportDialog,
    ImpactToleranceDialog,
    IncidentDialog,
    KriDialog,
    KriReadingDialog,
    ManagementReportDialog,
    ModelCardDialog,
    NeededFrequencyDialog,
    NodeDialog,
    ObjectiveDialog,
    ObservationDialog,
    PasswordDialog,
    PolicyDialog,
    PromoteDialog,
    ReferencePreviewDialog,
    RegisterDialog,
    ResponseTimesDialog,
    RiskDialog,
    RiskEventDialog,
    SandboxDialog,
    ScenarioDialog,
    ServiceDialog,
    SharedWeaknessDialog,
    SupplierDialog,
    ThreatActorDialog,
    ThreatDialog,
    UnitDialog,
    UserDialog,
    WeaknessDialog,
    reference_lines,
)
from .i18n import tr
from .profile import RiskProfile
from .relation_graph import RelationView
from .theme import role
from .widgets import (
    LEVEL_COLORS,
    Background,
    Card,
    DependenceBox,
    Table,
    busy,
    compact,
    danish_amounts,
    describe_frequency,
    describe_impact,
    guarded,
    heading,
    money,
    often,
    show_error,
    title,
)


class Page(QWidget):
    def __init__(self, svc: RiskService, on_change: Callable[[], None]):
        super().__init__()
        self.svc = svc
        self.on_change = on_change  # tell the window that data changed (refreshes all pages)
        self.layout_ = QVBoxLayout(self)
        self.can_edit = True        # both set by the window from the signed-in user's role
        self.is_admin = True
        self.background = Background(self)  # for the heavy calculations of closings
        self.edit_buttons: list = []

    def refresh(self) -> None:
        raise NotImplementedError

    def changed(self) -> None:
        self.on_change()


def unit_names(svc: RiskService) -> Dict[str, str]:
    return {u.id: u.name for u in svc.list_business_units()}


def unit_filter_combo(svc: RiskService, combo: QComboBox) -> None:
    current = combo.currentData()
    combo.blockSignals(True)
    combo.clear()
    combo.addItem("All organisations", None)
    for u in svc.list_business_units():
        combo.addItem(u.name, u.id)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    combo.blockSignals(False)


# ---------------------------------------------------------------------------

class DashboardPage(Page):
    """The overview, or what one role looks at first (services/role_dashboard.py): management, the risk
    manager, or one risk owner (by default the person the login is)."""

    VIEWS = (("overview", "Overview"), ("management", "Management"), ("risk_manager", "Risk manager"),
             ("owner", "Risk owner"))
    LEVEL_STYLE = {"bad": "color: #c0392b;", "warn": "color: #b9770e;", "good": "color: #1e8449;", "": ""}

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.user = None            # the login, set by the main window
        self._chosen = False        # whether the view was chosen here or remembered
        self.layout_.addWidget(heading("Overview"))
        bar = QHBoxLayout()
        self.view = QComboBox()
        for key, label in self.VIEWS:
            self.view.addItem(label, key)
        self.person = QComboBox()
        self.person.setMinimumWidth(220)
        bar.addWidget(QLabel("Show as"))
        bar.addWidget(self.view)
        bar.addWidget(self.person)
        bar.addStretch()
        self.layout_.addLayout(bar)
        from PySide6.QtWidgets import QStackedWidget
        self.stack = QStackedWidget()
        self.layout_.addWidget(self.stack, 1)

        overview = QWidget()
        o = QVBoxLayout(overview)
        o.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        self.cards = {key: Card(caption) for key, caption in (
            ("risks", "Risks"), ("high", "High priority risks"), ("score", "Average risk score"),
            ("eal", "Expected annual loss"), ("eff", "Controls that passed their latest test"), ("events", "Open risk events"))}
        for i, card in enumerate(self.cards.values()):
            grid.addWidget(card, i // 3, i % 3)
        o.addLayout(grid)
        row = QHBoxLayout()
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(QLabel("<b>Top risks by expected loss (after controls)</b>"))
        self.top = Table(["Risk", "Expected loss / year"], numeric=[1])
        left.addWidget(self.top)
        right.addWidget(QLabel("<b>Risks by severity (inherent)</b>"))
        self.severity = Table(["Level", "Risks"], numeric=[1])
        right.addWidget(self.severity)
        row.addLayout(left, 3)
        row.addLayout(right, 2)
        o.addLayout(row, 1)
        self.stack.addWidget(overview)

        self.role_page = QWidget()
        self.role_layout = QVBoxLayout(self.role_page)
        self.role_layout.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self.role_page)
        self.view.currentIndexChanged.connect(self.choose_view)
        self.person.currentIndexChanged.connect(self.choose_view)

    # the choice is kept on this computer, per login
    def _settings_key(self) -> str:
        return f"dashboard/{self.user.username if self.user is not None else '-'}"

    def _stored(self):
        from PySide6.QtCore import QSettings
        return QSettings("RiskMesh", "RiskMesh").value(self._settings_key())

    def _store(self, value: str) -> None:
        from PySide6.QtCore import QSettings
        QSettings("RiskMesh", "RiskMesh").setValue(self._settings_key(), value)

    def _remembered(self) -> tuple:
        stored = self._stored()
        if isinstance(stored, str) and "|" in stored:
            view, person = stored.split("|", 1)
            return view, person or None
        me = self.svc.person_for_user(self.user)
        return ("owner", me.id) if me is not None else ("overview", None)

    def choose_view(self, *_):
        self._chosen = True
        self._store(f"{self.view.currentData()}|{self.person.currentData() or ''}")
        self.refresh()

    def refresh(self) -> None:
        people = sorted(self.svc.list_persons(), key=lambda p: p.name.lower())
        view, person = (self.view.currentData(), self.person.currentData()) if self._chosen else self._remembered()
        with QSignalBlocker(self.view), QSignalBlocker(self.person):
            self.person.clear()
            for p in people:
                self.person.addItem(p.name, p.id)
            index = self.view.findData(view)
            self.view.setCurrentIndex(max(0, index))
            if person is not None and self.person.findData(person) >= 0:
                self.person.setCurrentIndex(self.person.findData(person))
        view = self.view.currentData()
        self.person.setVisible(view == "owner")
        if view == "overview":
            self.stack.setCurrentIndex(0)
            self.refresh_overview()
        else:
            self.stack.setCurrentIndex(1)
            self.refresh_role(view)

    def refresh_role(self, view: str) -> None:
        while self.role_layout.count():
            item = self.role_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                self._clear(item.layout())
        if view == "owner" and self.person.currentData() is None:
            self.role_layout.addWidget(QLabel("Add the people who own risks first (Organisation)."))
            self.role_layout.addStretch()
            return
        d = guarded(self, lambda: self.svc.role_dashboard(view, self.person.currentData()))
        if d is None:
            return
        grid = QGridLayout()
        for i, c in enumerate(d["cards"]):
            card = Card(c["label"])
            value = c["value"]
            text = money(value) if c["unit"] == "money" else ("–" if value is None else str(value))
            card.set(text, danish_amounts(c["hint"]))
            card.value.setStyleSheet(self.LEVEL_STYLE.get(c["level"], ""))
            grid.addWidget(card, i // 3, i % 3)
        self.role_layout.addLayout(grid)
        for t in d["tables"]:
            caption = QLabel(t["title"])
            caption.setTextFormat(Qt.PlainText)
            caption.setStyleSheet("font-weight: bold;")
            self.role_layout.addWidget(caption)
            if not t["rows"]:
                self.role_layout.addWidget(QLabel(t["empty"]))
                continue
            tbl = Table(t["columns"], numeric=t["money"])
            tbl.fill([[money(v) if j in t["money"] else ("" if v is None else
                       f"{v:.2f}" if isinstance(v, float) else str(v)) for j, v in enumerate(row)]
                      for row in t["rows"]])
            self.role_layout.addWidget(tbl, 1)
        self.role_layout.addStretch()

    @staticmethod
    def _clear(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def refresh_overview(self) -> None:
        d = self.svc.dashboard_summary()
        c = d["counts"]
        self.cards["risks"].set(str(c["risks"]), f"{c['risks_without_controls']} without controls")
        self.cards["high"].set(str(c["high_priority_risks"]), "inherent score 9 or higher")
        self.cards["score"].set(f"{d['average_inherent_score']:.1f} → {d['average_residual_score']:.1f}",
                                "inherent → residual (1-25)")
        self.cards["eal"].set(compact(d["expected_annual_loss_total"]), "sum over all risks after controls")
        t = d["control_tests"]
        self.cards["eff"].set(f"{t['PASSED']} of {c['controls_implemented']}",
                              f"{t['PARTIAL']} partly, {t['FAILED']} failed, {t['NOT_TESTED']} not tested")
        self.cards["events"].set(str(c["open_risk_events"]),
                                 f"{c['units_without_risk_owner']} of {c['business_units']} units lack a risk owner")
        self.top.fill([[r["name"], money(r["expected_annual_loss"])] for r in d["top_risks"]])
        sev = d["risks_by_severity"]
        self.severity.fill([[s["level"], s["count"]] for s in sev],
                           colors={(i, 0): LEVEL_COLORS[s["level"]] for i, s in enumerate(sev)})


# ---------------------------------------------------------------------------

class OrganisationPage(Page):
    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Organisation"))
        buttons = QHBoxLayout()
        for text, slot in (("New unit", self.add), ("New sub-unit", self.add_child), ("Edit", self.edit),
                           ("Close", self.close_unit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            buttons.addWidget(b)
        history = QPushButton("History")  # for viewers too
        history.clicked.connect(self.history)
        buttons.addWidget(history)
        buttons.addStretch()
        self.layout_.addLayout(buttons)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Unit", "Number", "Org. number", "Type", "Risks", "Avg score",
                                   "Expected loss / year"])
        self.tree.itemDoubleClicked.connect(lambda *_: self.edit())
        self.tree.currentItemChanged.connect(lambda *_: self.show_assets())
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.tree)
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        abar = QHBoxLayout()
        self.assets_label = QLabel("Assets: select a unit")
        abar.addWidget(self.assets_label)
        abar.addStretch()
        for text, slot in (("New asset", self.add_asset), ("Edit asset", self.edit_asset),
                           ("Delete asset", self.delete_asset)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            abar.addWidget(b)
        bl.addLayout(abar)
        self.assets = Table(["Asset", "Type", "Criticality", "Value", "Risks", "Description"], numeric=[3, 4])
        self.assets.doubleClicked.connect(lambda *_: self.edit_asset())
        bl.addWidget(self.assets)
        split.addWidget(bottom)
        split.setSizes([480, 260])
        self.layout_.addWidget(split, 1)

    def refresh(self) -> None:
        summary = {u["id"]: u for u in self.svc.unit_risk_summary()}
        self.tree.clear()

        def add(nodes, parent):
            for n in nodes:
                s = summary.get(n["id"], {})
                item = QTreeWidgetItem([n["name"], n.get("number") or "", n.get("code") or "", title(n["organization_type"]),
                                        str(s.get("risk_count", 0)),
                                        f"{s.get('average_inherent_score', 0):.1f}",
                                        money(s.get("expected_annual_loss", 0))])
                item.setData(0, Qt.UserRole, n["id"])
                for col in (4, 5, 6):
                    item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
                (parent.addChild(item) if parent else self.tree.addTopLevelItem(item))
                add(n["children"], item)

        add(self.svc.organisation_tree(), None)
        self.tree.expandAll()
        for col in range(7):
            self.tree.resizeColumnToContents(col)
        self.tree.header().setStretchLastSection(False)       # the spare width to the names, not to the figures
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.show_assets()

    def show_assets(self) -> None:
        uid = self._selected()
        if not uid:
            self.assets_label.setText("Assets: select a unit")
            self.assets.fill([])
            return
        unit = self.svc.get_business_unit(uid)
        assets = self.svc.list_assets(uid)
        used: Dict[str, int] = {}
        for r in self.svc.list_risks():
            for a in r.asset_ids:
                used[a] = used.get(a, 0) + 1
        self.assets_label.setText(f"Assets of {unit.name}: {len(assets)}")
        self.assets.fill([[a.name, a.asset_type, (a.criticality or "").capitalize(),
                           money(a.value) if a.value is not None else "", used.get(a.id, 0), a.description or ""]
                          for a in assets], keys=[a.id for a in assets])

    def add_asset(self):
        uid = self._selected()
        if not uid:
            QMessageBox.information(self, "Assets", "Select the unit the asset belongs to first.")
            return
        dialog = AssetDialog(self.svc, unit_id=uid, parent=self)
        if dialog.exec():
            v = dialog.values()
            if guarded(self, lambda: self.svc.create_asset(v.pop("business_unit_id"), v.pop("name"),
                                                           v.pop("asset_type"), **v)):
                self.changed()

    def edit_asset(self):
        aid = self.assets.selected_key()
        if not aid:
            return
        dialog = AssetDialog(self.svc, self.svc.get_asset(aid), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_asset(aid, **dialog.values())):
                    self.changed()

    def delete_asset(self):
        aid = self.assets.selected_key()
        if not aid:
            return
        asset = self.svc.get_asset(aid)
        if QMessageBox.question(self, "Delete asset", f"Delete the asset '{asset.name}'? Risks that name it no "
                                "longer will.") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_asset(aid)) is not None:
                self.changed()

    def _selected(self) -> Optional[str]:
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def _open(self, unit=None, parent_id=None):
        dialog = UnitDialog(self.svc, unit, parent_id, self)
        if dialog.exec():
            v = dialog.values()
            with self.svc.context(reason=dialog.change_reason()):
                if unit:
                    result = guarded(self, lambda: self.svc.update_business_unit(unit.id, **v))
                else:
                    owner = v.pop("risk_owner_id")

                    def create():
                        bu = self.svc.create_business_unit(v.pop("name"), v.pop("description"), v.pop("parent_id"), **v)
                        if owner:
                            self.svc.assign_risk_owner(bu.id, owner)
                        return bu
                    result = guarded(self, create)
            if result:
                self.changed()

    def add(self):
        self._open()

    def add_child(self):
        self._open(parent_id=self._selected())

    def edit(self):
        uid = self._selected()
        if uid:
            self._open(self.svc.get_business_unit(uid))

    def close_unit(self):
        uid = self._selected()
        if not uid:
            return
        unit = self.svc.get_business_unit(uid)
        day, ok = QInputDialog.getText(
            self, "Close unit", f"Close '{unit.name}' ({unit.number})? It must be empty. Its number and history "
            "are kept.\nTo split or merge units, use the command line.\n\n"
            "Closed from (YYYY-MM-DD, empty = today):")
        if ok and guarded(self, lambda: self.svc.close_business_unit(uid, day.strip() or None)):
            self.changed()

    def history(self):
        uid = self._selected()
        h = guarded(self, lambda: self.svc.unit_history(uid)) if uid else None
        if h:
            lines = [f"{h['number']}  {h['name']}"]
            for label, units in (("Came from", h["came_from"]), ("Became", h["became"])):
                if units:
                    lines.append(f"{label}: " + ", ".join(f"{u['number']} {u['name']}" for u in units))
            for e in h["events"]:
                lines.append(f"{e['effective_date']}  {title(e['event_type'])}" + (f" - {e['note']}" if e["note"] else ""))
            if len(h["names"]) > 1:
                lines.append("Names: " + " -> ".join(h["names"]))
            QMessageBox.information(self, "History", "\n".join(lines))

    def delete(self):
        uid = self._selected()
        if not uid:
            return
        unit = self.svc.get_business_unit(uid)
        reason, ok = QInputDialog.getText(
            self, "Delete unit", f"Delete '{unit.name}' and everything below it (sub-units, assets, risks, "
            "controls, events)?\n\nDelete is for mistakes: a unit that existed should be closed instead.\n\n"
            "Reason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.delete_business_unit(uid, cascade=True)) is not None:
                    self.changed()


# ---------------------------------------------------------------------------

class RisksPage(Page):
    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Risks"))
        bar = QHBoxLayout()
        self.unit = QComboBox()
        self.unit.currentIndexChanged.connect(self.refresh)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search risks…")
        self.search.textChanged.connect(self.refresh)
        bar.addWidget(self.unit)
        bar.addWidget(self.search, 1)
        for text, slot in (("New risk", self.add), ("Edit", self.edit), ("Delete", self.delete),
                           ("Import sheet…", self.import_sheet), ("Sheet to send out…", self.send_out),
                           ("Drafts", self.show_drafts)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        register = QPushButton("Risk register…")
        register.setToolTip("The risks with owners, controls and figures, as Excel to read or send on")
        register.clicked.connect(self.save_register)
        bar.addWidget(register)
        self.layout_.addLayout(bar)
        self.table = Table(["Risk", "Organisation", "Type", "Frequency", "Loss per event", "Inherent",
                            "Residual", "Expected loss / year"], numeric=[7])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_profile)
        self.profile = RiskProfile(svc)
        self.profile.saved.connect(self.changed)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.profile)
        split.setSizes([300, 460])
        self.layout_.addWidget(split, 1)

    def save_register(self) -> None:
        shown = [self.table.item(i, 0).data(Qt.UserRole) for i in range(self.table.rowCount())]
        RegisterDialog(self.svc, self.unit.currentData() or None, shown, self).exec()

    def import_sheet(self) -> None:
        """An organisation's own assessment sheet: columns, preview, scale, import."""
        from .sheet_import import SheetImportDialog
        dialog = SheetImportDialog(self.svc, self)
        if dialog.exec() and dialog.result:
            r = dialog.result
            self.changed()
            QMessageBox.information(self, "Import an assessment sheet",
                                    f"{len(r['created'])} new and {len(r['updated'])} updated risks, "
                                    f"{r['unchanged']} unchanged. {len(r['drafts'])} drafts to assess, "
                                    f"{len(r['errors'])} rows not imported. The file is archived.")

    def send_out(self) -> None:
        from .sheet_import import save_template
        path = save_template(self, self.svc, self.unit.currentData() or None)
        if path:
            QMessageBox.information(self, "Sheet to send out", f"Written to {path}. Import it again with "
                                    "Import sheet… when it has been filled in.")

    def show_drafts(self) -> None:
        from .sheet_import import drafts_text
        QMessageBox.information(self, "Drafts from imported sheets", drafts_text(self.svc))

    def show_profile(self) -> None:
        rid = self.table.selected_key()
        if rid != self.profile.risk_id:
            self.profile.can_edit = self.can_edit
            guarded(self, lambda: self.profile.show_risk(rid))

    def refresh(self) -> None:
        unit_filter_combo(self.svc, self.unit)
        names = unit_names(self.svc)
        q = self.search.text().lower()
        risks = [r for r in self.svc.list_risk_views(unit_id=self.unit.currentData(), include_children=True)
                 if q in (r["name"] + (r.get("description") or "") + names.get(r["business_unit_id"], "")).lower()]
        risks.sort(key=lambda r: r["scores"]["inherent"]["score"], reverse=True)
        rows, colors = [], {}
        for i, r in enumerate(risks):
            inh, res = r["scores"]["inherent"], r["scores"]["residual"]
            rows.append([r["name"], names.get(r["business_unit_id"], "?"), r.get("category") or "",
                         describe_frequency(r["frequency"]), describe_impact(r["impact"]),
                         f"{inh['score']} ({inh['likelihood']}×{inh['impact']})",
                         f"{res['score']} ({res['likelihood']}×{res['impact']})"
                         + (" · rare, severe" if res["rare_severe"] else ""),
                         money(res["expected_annual_loss"])])
            colors[(i, 5)] = LEVEL_COLORS[inh["level"]]
            colors[(i, 6)] = LEVEL_COLORS[res["level"]]
        self.table.fill(rows, keys=[r["id"] for r in risks], colors=colors)
        if self.profile.risk_id in {r["id"] for r in risks}:
            self.profile.load()
        else:
            self.profile.show_risk(None)

    def add(self):
        dialog = RiskDialog(self.svc, unit_id=self.unit.currentData(), parent=self)
        if dialog.exec():
            v = dialog.values()
            if guarded(self, lambda: self.svc.create_risk(v.pop("business_unit_id"), v.pop("name"),
                                                          v.pop("frequency"), v.pop("impact"), **v)):
                self.changed()

    def edit(self):
        rid = self.table.selected_key()
        if not rid:
            return
        dialog = RiskDialog(self.svc, self.svc.get_risk(rid), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_risk(rid, **dialog.values())):
                    self.changed()

    def delete(self):
        rid = self.table.selected_key()
        if not rid:
            return
        risk = self.svc.get_risk(rid)
        reason, ok = QInputDialog.getText(self, "Delete risk", f"Delete '{risk.name}' and its risk events?\n\n"
                                          "Reason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.delete_risk(rid)) is not None:
                    self.changed()


# ---------------------------------------------------------------------------

def ask_one_estimate(parent: QWidget, svc: RiskService, risk_ids: Optional[List[str]] = None) -> bool:
    """
    For each risk with one estimate and implemented controls that are not counted: is the estimate from before the
    controls, or with them in place? True when something was said. Nothing changes for what is put off.
    """
    done = False
    for r in [r for r in svc.uncounted_controls() if not r["said"] and (risk_ids is None or r["risk_id"] in risk_ids)]:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("Before or after controls?"))
        box.setText(tr(f"'{r['risk']}' has one estimate: {money(r['estimate']).strip()} a year. Is it the loss before these "
                       f"controls, or with them in place?"))
        waiting = [c["name"] for c in r["controls"] if not c["counts"]]     # 0% until AssuranceMesh concludes they work
        if len(waiting) == len(r["controls"]):
            what = tr("Before: no figure changes now, because none of them is concluded to work in AssuranceMesh. Their "
                      "effect is counted once they are. With them in place: no figure changes, now or then.")
        else:
            what = tr(f"Before: their effect is counted, and the loss after controls becomes "
                      f"{money(r['with_controls']).strip()}. With them in place: no figure changes.")
            if waiting:
                what += "\n\n" + tr(f"Not counted until AssuranceMesh concludes that they work: {', '.join(waiting)}.")
        box.setInformativeText(", ".join(c["name"] for c in r["controls"]) + "\n\n" + what)
        before = box.addButton(tr("Before the controls"), QMessageBox.AcceptRole)
        after = box.addButton(tr("With them in place"), QMessageBox.AcceptRole)
        box.addButton(tr("Decide later"), QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is before:
            done = bool(guarded(parent, lambda r=r: svc.count_controls(r["risk_id"]))) or done
        elif box.clickedButton() is after:
            done = bool(guarded(parent, lambda r=r: svc.controls_in_estimate(r["risk_id"]))) or done
        else:
            break
    return done


class ControlsPage(Page):
    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Controls"))
        bar = QHBoxLayout()
        self.unit = QComboBox()
        self.unit.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.unit)
        bar.addStretch()
        coverage = QPushButton("Framework coverage…")
        coverage.setToolTip("How your controls cover ISO 27001 Annex A or your own catalogue of controls")
        coverage.clicked.connect(self.framework_coverage)
        bar.addWidget(coverage)
        self.unproven = QPushButton("Not concluded effective…")
        self.unproven.setToolTip("Controls that AssuranceMesh does not conclude to work: they count 0%, and where their "
                                 "effect is in the figures all the same")
        self.unproven.clicked.connect(lambda: effectiveness.open_dialog(self))
        bar.addWidget(self.unproven)
        times = QPushButton("Detection and response…")
        times.setToolTip("The outage hours the controls' times to detect and respond imply, per risk")
        times.clicked.connect(lambda: ResponseTimesDialog(self.svc, self).exec())
        bar.addWidget(times)
        for text, slot in (("New control", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        self.table = Table(["Control", "Organisation", "Type", "Implementation", "Effectiveness", "Latest test",
                            "Risks"], numeric=[6])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_tests)
        tests = QWidget()
        tl = QVBoxLayout(tests)
        tbar = QHBoxLayout()
        self.failure = QLabel("Select a control to see its tests")
        self.failure.setWordWrap(True)
        tbar.addWidget(self.failure, 1)
        for text, slot in (("New test", self.add_test), ("Edit test", self.edit_test), ("Delete test", self.delete_test),
                           ("Use failure rate", self.use_failure_rate)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            tbar.addWidget(b)
        tl.addLayout(tbar)
        self.left = QLabel()        # controls that are gone, but whose effect is still in the figures
        self.left.setWordWrap(True)
        self.left.setVisible(False)
        self.layout_.addWidget(self.left)
        self.tests = Table(["Date", "Kind", "Result", "Description"])
        self.tests.doubleClicked.connect(lambda *_: self.edit_test())
        tl.addWidget(self.tests)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.table)
        split.addWidget(tests)
        split.setSizes([300, 460])
        self.layout_.addWidget(split, 1)

    def framework_coverage(self) -> None:
        from .dialogs import FrameworkCoverageDialog
        FrameworkCoverageDialog(self.svc, self.unit.currentData(), parent=self).exec()

    def refresh(self) -> None:
        unit_filter_combo(self.svc, self.unit)
        names = unit_names(self.svc)
        tests = self.svc.latest_control_tests()
        controls = self.svc.list_controls(self.unit.currentData())
        colors = {}
        rows = []
        for i, c in enumerate(controls):
            t = tests.get(c.id)
            rows.append([c.name, names.get(c.business_unit_id, "?"), title(c.control_type),
                         title(c.implementation_status),
                         "●" * (c.effectiveness_rating or 0) + "○" * (5 - (c.effectiveness_rating or 0))
                         if c.effectiveness_rating else "not rated",
                         f"{title(t.status)} · {t.date}" + (f" · {t.place}" if t.place else "") if t else "not tested", len(c.risk_ids)])
            if t:
                colors[(i, 5)] = {"PASSED": "#bbf7d0", "PARTIAL": "#fef08a", "FAILED": "#fecaca"}.get(t.status, "")
        self.table.fill(rows, keys=[c.id for c in controls], colors={k: v for k, v in colors.items() if v})
        gone = [x["name"] for x in self.svc.effects_left()]
        found = self.svc.unproven_effects(totals=False)
        self.unproven.setVisible(any(found[k] for k in ("controls", "in_doubt", "due")))
        said = ["No longer in place, but their effect is still in the figures: " + ", ".join(gone)
                + ". `riskmesh sync --take-out-effects` takes it out."] if gone else []
        self.left.setText("\n".join(tr(x) for x in said + effectiveness.warnings(found)))
        said += effectiveness.warnings(found)
        self.left.setVisible(bool(said))
        self.show_tests()

    def show_tests(self) -> None:
        cid = self.table.selected_key()
        if not cid:
            self.failure.setText("Select a control to see its tests")
            self.tests.fill([])
            return
        events = self.svc.list_control_events(cid)
        colors = {(i, 2): {"PASSED": "#bbf7d0", "PARTIAL": "#fef08a", "FAILED": "#fecaca"}.get(e.status, "")
                  for i, e in enumerate(events)}
        self.tests.fill([[e.date, title(e.event_type), title(e.status), ": ".join(x for x in (e.place, e.description) if x)]
                         for e in events], keys=[e.id for e in events], colors={k: v for k, v in colors.items() if v})
        header = self.tests.horizontalHeader()
        for col in range(3):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)  # the description gets the spare width
        row = next((r for r in self.svc.control_failure_rates() if r["id"] == cid), None)
        if row:
            current = (f"{row['current_failure_rate']:.0%}" if row["current_failure_rate"] is not None
                       else "none yet")
            tests = f"{row['tests']} test" + ("" if row["tests"] == 1 else "s")
            findings = f"{row['findings']} finding" + ("" if row["findings"] == 1 else "s")
            self.failure.setText(f"Last 3 years: {tests} ({row['failed_tests']:g} failures in "
                                 f"{row['checks']:g} checks) and {findings}. "
                                 f"Estimated failure rate {row['failure_rate']:.0%} (the share of the time it does "
                                 f"not work); the control's own failure rate: {current}."
                                 + (f" {row['reference_note']}" if row["reference_note"] else ""))
        concluded = effectiveness.control_text(self.svc.get_control(cid))
        if concluded:
            self.failure.setText(tr(self.failure.text() if row else "") + ("\n" if row else "") + concluded)

    def add_test(self):
        cid = self.table.selected_key()
        if not cid:
            QMessageBox.information(self, "Control tests", "Select the control that was tested first.")
            return
        dialog = ControlTestDialog(self.svc, control_id=cid, parent=self)
        if dialog.exec():
            v = dialog.values()
            if guarded(self, lambda: self.svc.create_control_event(v.pop("control_id"), v.pop("date"), **v)):
                self.changed()

    def edit_test(self):
        eid = self.tests.selected_key()
        if not eid:
            return
        dialog = ControlTestDialog(self.svc, self.svc.get_control_event(eid), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_control_event(eid, **dialog.values())):
                    self.changed()

    def delete_test(self):
        eid = self.tests.selected_key()
        if not eid:
            return
        reason, ok = QInputDialog.getText(self, "Delete test", "Delete this test of the control?"
                                          "\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.delete_control_event(eid)) is not None:
                    self.changed()

    def use_failure_rate(self):
        cid = self.table.selected_key()
        if not cid:
            return
        row = next((r for r in self.svc.control_failure_rates() if r["id"] == cid), None)
        if row and QMessageBox.question(
                self, "Use failure rate", f"Set the failure rate of '{row['name']}' to {row['failure_rate']:.0%}, "
                "from its tests and findings? Its effect on the risks is then reduced by that share.") \
                == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.apply_failure_rate(cid)):
                self.changed()

    def add(self):
        dialog = ControlDialog(self.svc, unit_id=self.unit.currentData(), parent=self)
        if dialog.exec():
            v = dialog.values()
            made = guarded(self, lambda: self.svc.create_control(v.pop("business_unit_id"), v.pop("name"), **v))
            if made:
                ask_one_estimate(self, self.svc, made.risk_ids)
                self.changed()

    def edit(self):
        cid = self.table.selected_key()
        if not cid:
            return
        dialog = ControlDialog(self.svc, self.svc.get_control(cid), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                done = guarded(self, lambda: self.svc.update_control(cid, **dialog.values()))
            if done:
                ask_one_estimate(self, self.svc, done.risk_ids)
                self.changed()

    def delete(self):
        cid = self.table.selected_key()
        if not cid:
            return
        control = self.svc.get_control(cid)
        reason, ok = QInputDialog.getText(self, "Delete control", f"Delete '{control.name}' and its test events?"
                                          "\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.delete_control(cid)) is not None:
                    self.changed()


def appetite_summary(report: Dict[str, Any]) -> str:
    """One line per appetite (kept or not), plus a warning when correlations were not applied."""
    lines = []
    corr = report.get("correlation")
    if corr and not corr["applied"]:
        lines.append(f"<span style='color:#b45309'>⚠ {corr['pair_count']} correlations are not applied by the "
                     "analytic engine (it treats risks as independent). Choose Monte Carlo to include them.</span>")
    elif corr:
        lines.append(f"{len(corr['pairs'])} correlations applied"
                     + (" (adjusted: the pairs did not fit together)" if corr["adjusted"] else "") + ".")
    for a in report.get("appetite", []):
        worst = [p for p in a["points"] if p["breached"]]
        if worst:
            p = max(worst, key=lambda p: p["ratio"] or 0)
            lines.append(f"<span style='color:#b91c1c'>✗ <b>{html.escape(a['name'])}</b>: outside – "
                         f"{p['actual']:.1%} chance of losing more than {money(p['loss']).strip()}, "
                         f"accepted {p['tolerance']:.1%}</span>")
        else:
            lines.append(f"<span style='color:#15803d'>✓ <b>{html.escape(a['name'])}</b>: within appetite</span>")
    return "<br>".join(lines)


def tolerance_text(points) -> str:
    return "; ".join(f"> {compact(p['loss'])} at most {p['probability']:.1%}" for p in points)


# ---------------------------------------------------------------------------

def insurance_summary(report: Dict[str, Any]) -> str:
    """Gross, net and premium in one line, when insurance in force covers risks in the report."""
    block = report.get("insurance")
    if not block:
        return ""
    t = block["total"]
    g, n, w = t["gross"], t["net"], t["net_with_premium"]
    text = (f"Insurance in force (premium {money(t['premium']).strip()} a year): expected loss "
            f"{money(g['mean']).strip()} gross, {money(n['mean']).strip()} net, {money(w['mean']).strip()} net plus "
            f"premium. P99 {money(g['p99']).strip()} gross, {money(n['p99']).strip()} net.")
    breached = [a["name"] for a in block.get("appetite", []) if a["breached"]]
    if breached:
        text += "\n" + f"Net of insurance outside the appetite: {', '.join(breached)}."
    elif block.get("appetite"):
        text += "\n" + "Net of insurance within the appetite."
    return text


def sampling_note(report: Dict[str, Any]) -> str:
    """For a Monte Carlo report: how far the total's figures may be from an endless simulation's."""
    se = report.get("total_std_errors") or {}
    parts = [f"{label} ± {money(1.645 * se[k])}" for k, label in
             (("mean", "expected loss"), ("p90", "P90"), ("p99", "P99"), ("tvar99", "TVaR 99")) if se.get(k)]
    if not parts:
        return ""
    return ("Simulated: with controls, " + ", ".join(parts) + " (90% interval from the simulation alone; "
            "more years make it narrower).")


def checks_text(checks: Dict[str, Any]) -> str:
    """What to look at before the figures are used, one line each."""
    return "\n".join(w["text"] for w in checks["warnings"])


TAIL_BASIS = (("assumed", "assumed by the chosen distribution"), ("entered", "entered by hand"),
              ("fitted", "fitted to losses"), ("bounded", "none: a highest loss"))


def tail_note(checks: Dict[str, Any]) -> str:
    """How much of the expected loss has a tail that is data, and how much one that is assumed."""
    if not checks.get("tail"):
        return ""
    by = checks["tail"]["by_basis"]
    parts = [f"{label} {by[key]['share_of_expected_loss']:.0%}" for key, label in TAIL_BASIS if by[key]["risks"]]
    return f"The tails behind P99 and TVaR 99, by share of the expected loss: {', '.join(parts)}." if parts else ""


class AnalysisPage(Page):
    STATS = [("mean", "Expected annual loss"), ("p50", "Typical year (P50)"), ("p80", "One year in five (P80)"),
             ("p90", "Bad year (P90)"), ("p99", "Rare years: P99"), ("tvar99", "Rare years: TVaR 99")]
    RARE = ("p99", "tvar99")     # shown apart: few data reach that far

    def __init__(self, svc, on_change, defaults: Dict[str, Any]):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Analysis"))
        bar = QHBoxLayout()
        self.unit = QComboBox()
        self.engine = QComboBox()
        self.engine.addItem("Analytic (exact, FFT)", "analytic")
        self.engine.addItem("Monte Carlo simulation", "monte_carlo")
        self.engine.setCurrentIndex(self.engine.findData(defaults.get("engine", "analytic")))
        self.trials = QSpinBox()
        self.trials.setRange(1_000, 1_000_000)
        self.trials.setSingleStep(10_000)
        self.trials.setValue(defaults.get("n_trials", 50_000))
        self.trials.setSuffix(" years")
        self.seed = defaults.get("seed", 42)
        run = QPushButton("Run")
        run.setProperty("primary", True)
        run.clicked.connect(lambda: self.run(use_cache=True))
        recalc = QPushButton("Recalculate")
        recalc.clicked.connect(lambda: self.run(use_cache=False))
        name = QPushButton("Name this run…")
        name.clicked.connect(self.name_run)
        self.edit_buttons.append(name)
        for w in (QLabel("Scope"), self.unit, QLabel("Method"), self.engine, self.trials, run, recalc, name):
            bar.addWidget(w)
        bar.addStretch()
        self.engine.currentIndexChanged.connect(lambda: self.trials.setVisible(self.engine.currentData() == "monte_carlo"))
        self.trials.setVisible(self.engine.currentData() == "monte_carlo")
        self.layout_.addLayout(bar)
        self.run_info = QLabel("Choose scope and method, then press Run.")
        self.run_info.setWordWrap(True)
        self.layout_.addWidget(self.run_info)
        self.uncounted = QLabel("")
        role(self.uncounted, "warning")
        self.uncounted.setWordWrap(True)
        self.uncounted.hide()
        self.layout_.addWidget(self.uncounted)
        self.checks = QLabel("")
        role(self.checks, "warning")
        self.checks.setWordWrap(True)
        self.checks.hide()
        self.layout_.addWidget(self.checks)
        self.appetite_info = QLabel("")
        self.appetite_info.setWordWrap(True)
        self.layout_.addWidget(self.appetite_info)
        self.insurance_info = QLabel("")
        self.insurance_info.setWordWrap(True)
        self.layout_.addWidget(self.insurance_info)
        self.margins = QLabel("")
        self.margins.setWordWrap(True)
        role(self.margins, "muted")
        self.layout_.addWidget(self.margins)

        split = QSplitter(Qt.Vertical)
        top = QWidget()
        top_l = QHBoxLayout(top)
        self.stats = Table(["Figure", "Without controls", "With controls", "Reduction"], numeric=[1, 2, 3])
        self.stats.setToolTip("P99 and TVaR 99 are an order of magnitude and a direction: few or no data reach that far, "
                              "so they follow from the shape chosen for the losses. Do not plan by them")
        top_l.addWidget(self.stats, 2)
        self.chart = QChartView()
        self.chart.setRenderHint(QPainter.Antialiasing)
        self.chart.setMinimumHeight(260)
        top_l.addWidget(self.chart, 3)
        split.addWidget(top)
        self.per_risk = Table(["Risk", "Expected", "P(loss)", "P80", "P90", "Rare years: P99", "Tail"],
                              numeric=[1, 2, 3, 4, 5])
        self.per_risk.setToolTip("Tail: what the losses above the estimate rest on. A fitted tail comes from observed "
                                 "losses; an assumed one only from the distribution chosen")
        split.addWidget(self.per_risk)
        hist = QWidget()
        hist_l = QVBoxLayout(hist)
        hist_bar = QHBoxLayout()
        hist_bar.addWidget(QLabel("<b>Run history</b> – stored results; while the data is unchanged they are reused"))
        hist_bar.addStretch()
        show = QPushButton("Show selected")
        show.clicked.connect(self.show_selected)
        check = QPushButton("Recalculate && compare")
        check.clicked.connect(self.reproduce_selected)
        card = QPushButton("Model card…")
        card.setToolTip("What the figures rest on, how far they are checked, and what they may be used for: of "
                        "the selected run, or with none selected, of the figures for the scope")
        card.clicked.connect(self.model_card)
        hist_bar.addWidget(show)
        hist_bar.addWidget(check)
        hist_bar.addWidget(card)
        hist_l.addLayout(hist_bar)
        self.history = Table(["#", "When", "By", "Method", "Scope", "Name", "Status"], numeric=[0])
        self.history.doubleClicked.connect(lambda *_: self.show_selected())
        hist_l.addWidget(self.history)
        split.addWidget(hist)
        self.layout_.addWidget(split, 1)
        self.current_run: Optional[Dict[str, Any]] = None

    def refresh(self) -> None:
        unit_filter_combo(self.svc, self.unit)
        names = unit_names(self.svc)
        runs = [r for r in self.svc.list_runs() if r["mode"] == "compare"]
        self.history.fill(
            [[r["number"], r["created_at"][:16].replace("T", " "), r["created_by"],
              "Analytic" if r["engine"] == "analytic" else f"Monte Carlo ({r['params'].get('n_trials', 0):,})",
              names.get(r["params"].get("unit_id"), "All") if r["params"].get("unit_id") else "All",
              r.get("label") or "", "data changed" if r["stale"] else "current"] for r in runs],
            keys=[r["id"] for r in runs])
        if self.current_run and not self.current_run.get("_historic"):
            self.run(use_cache=True)  # data may have changed: show the matching run

    def run(self, use_cache: bool) -> None:
        engine = self.engine.currentData()
        result = guarded(self, lambda: self.svc.run_analysis(
            "compare", engine, self.trials.value(), self.seed, unit_id=self.unit.currentData(), use_cache=use_cache))
        if result:
            self.show_report(result)
            self.refresh_history_only()

    def refresh_history_only(self) -> None:
        current = self.current_run
        self.current_run = None  # avoid re-running from refresh()
        self.refresh()
        self.current_run = current

    def show_report(self, report: Dict[str, Any], historic: bool = False) -> None:
        run = report["run"]
        self.current_run = {**run, "_historic": historic}
        status = "data has changed since" if run["stale"] else "matches current data"
        how = "stored result" if (historic or run.get("cached")) else "calculated now"
        label = f" – <b>{html.escape(run['label'])}</b>" if run.get("label") else ""
        self.run_info.setText(
            f"<b>Run #{run['number']}</b>{label} · {how}, {run['created_at'][:16].replace('T', ' ')} by "
            f"{html.escape(run['created_by'])} · {status} · fingerprint <code>{run['fingerprint'][:12]}</code>")
        inh, res = report["inherent"]["total"], report["residual"]["total"]
        # one estimate for before and after: the same figure does not say that the controls remove nothing
        uncounted = {r["risk_id"]: r["risk"] for r in self.svc.uncounted_controls()}
        names = [uncounted[r["id"]] for r in report["residual"]["risks"] if r["id"] in uncounted]
        self.uncounted.setText(f"What the controls remove is not in the figures of {len(names)} risks: "
                               f"{', '.join(names[:5])}. Choose Decisions > Before or after controls…" if names else "")
        self.uncounted.setVisible(bool(names))
        self.stats.fill([[label_, money(inh[k]), money(res[k]), "not counted" if names and abs(inh[k] - res[k]) < 0.5 else
                          money(inh[k] - res[k])] for k, label_ in self.STATS],
                        colors={(i, j): "#f1f5f9" for i, (k, _) in enumerate(self.STATS) if k in self.RARE
                                for j in range(4)})
        checks = report["checks"]
        self.checks.setText(checks_text(checks))
        self.checks.setVisible(bool(checks["warnings"]))
        basis = {r["id"]: r["basis"] for r in (checks["tail"] or {"risks": []})["risks"]}
        rows = [[r["name"], money(r["mean"]), f"{r['prob_any_loss'] * 100:.0f}%", money(r["p80"]), money(r["p90"]),
                 money(r["p99"]), basis.get(r["id"], "")]
                for r in report["residual"]["risks"]]
        cons = report["residual"].get("consequences") or {}
        extra = [[f"{label}: {c['name']}", money(c["mean"]), "", money(c["p80"]), money(c["p90"]), money(c["p99"]), ""]
                 for kind, label in (("customers", "↳ penalty"), ("services", "↳ own cost")) for c in cons.get(kind, [])]
        # outage consequences are already part of the risks above; listed to show who carries them
        self.per_risk.fill(rows + extra, colors={(len(rows) + i, 0): "#f1f5f9" for i in range(len(extra))})
        self.appetite_info.setText(appetite_summary(report["residual"]))
        self.insurance_info.setText(insurance_summary(report["residual"]))
        self.margins.setText("\n".join(t for t in (sampling_note(report["residual"]), tail_note(checks)) if t))
        self._draw_chart(report)

    def _draw_chart(self, report: Dict[str, Any]) -> None:
        chart = QChart()
        chart.setTitle("Loss exceedance: P(annual loss > amount)")
        x_axis = QLogValueAxis()
        x_axis.setLabelFormat("%.0g")
        x_axis.setTitleText("Annual loss")
        y_axis = QValueAxis()
        y_axis.setRange(0, 100)
        y_axis.setLabelFormat("%d%%")
        chart.addAxis(x_axis, Qt.AlignBottom)
        chart.addAxis(y_axis, Qt.AlignLeft)
        for key, name, color in (("inherent", "Without controls", theme.SERIES[3]), ("residual", "With controls", theme.ACCENT)):
            series = QLineSeries()
            series.setName(name)
            series.setPen(QPen(QColor(color), 2))
            for p in report[key]["loss_exceedance_curve"]:
                if p["loss"] > 0:
                    series.append(p["loss"], p["prob_exceed"] * 100)
            chart.addSeries(series)
            series.attachAxis(x_axis)
            series.attachAxis(y_axis)
        net = (report["residual"].get("insurance") or {}).get("total", {}).get("loss_exceedance_curve")
        if net:   # with controls, after the insurance in force
            series = QLineSeries()
            series.setName("Net of insurance")
            pen = QPen(QColor(theme.SERIES[1]), 2)
            pen.setStyle(Qt.DotLine)
            series.setPen(pen)
            for p in net:
                if p["loss"] > 0:
                    series.append(p["loss"], p["prob_exceed"] * 100)
            chart.addSeries(series)
            series.attachAxis(x_axis)
            series.attachAxis(y_axis)
        scope = self.unit.currentData()
        for a in report["residual"].get("appetite", []):
            if a["business_unit_id"] != scope:
                continue  # only the appetite for exactly this scope belongs on this curve
            series = QLineSeries()
            series.setName(f"Appetite: {a['name']}")
            pen = QPen(QColor(theme.DANGER), 2)
            pen.setStyle(Qt.DashLine)
            series.setPen(pen)
            for pt in a["points"]:
                series.append(pt["loss"], pt["tolerance"] * 100)
            chart.addSeries(series)
            series.attachAxis(x_axis)
            series.attachAxis(y_axis)
        self.chart.setChart(chart)

    def name_run(self) -> None:
        if not self.current_run:
            return
        text, ok = QInputDialog.getText(self, "Name this run", "Name (e.g. 'Board meeting 1 Dec 2026'):",
                                        text=self.current_run.get("label") or "")
        if ok and guarded(self, lambda: self.svc.label_run(self.current_run["id"], text)):
            self.current_run["label"] = text or None
            self.show_report(self.svc.get_run(self.current_run["id"]), self.current_run.get("_historic", False))
            self.refresh_history_only()

    def show_selected(self) -> None:
        rid = self.history.selected_key()
        if rid:
            self.show_report(self.svc.get_run(rid), historic=True)

    def model_card(self) -> None:
        rid = self.history.selected_key()
        ModelCardDialog(self.svc, None if rid else self.unit.currentData(), rid, parent=self).exec()

    def reproduce_selected(self) -> None:
        rid = self.history.selected_key()
        if not rid:
            return
        found = guarded(self, lambda: (self.svc.is_closing_run(rid),))
        if found is None:
            return
        if not found[0]:
            result = guarded(self, lambda: self.svc.reproduce_run(rid))
            if result:
                QMessageBox.information(self, "Recalculate", result["message"])
        elif not self.is_admin:
            QMessageBox.warning(self, "Recalculate", "Only an administrator can recalculate a closing run: "
                                "it is as heavy as preparing a closing.")
        else:
            self.background.start("Recalculate", functools.partial(self.svc.reproduce_closing_run, rid),
                                  self._reproduced)

    def _reproduced(self, work: Future[Any]) -> None:
        try:
            result = work.result()
        except PreparationStopped:
            return
        except (DomainError, ValueError, OSError) as e:
            show_error(self, e)
            return
        QMessageBox.information(self, "Recalculate", result["message"])


# ---------------------------------------------------------------------------

class AuditPage(Page):
    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Audit log"))
        bar = QHBoxLayout()
        verify = QPushButton("Verify integrity")
        verify.clicked.connect(self.verify)
        self.status = QLabel("")
        bar.addWidget(verify)
        bar.addWidget(self.status, 1)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["#", "Time", "User", "Action", "Entity", "Details", "Reason", "Source"], numeric=[0])
        self.table.itemSelectionChanged.connect(self.show_details)
        split.addWidget(self.table)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        split.addWidget(self.details)
        split.setSizes([500, 160])
        self.layout_.addWidget(split, 1)
        self.entries: Dict[str, Any] = {}

    def refresh(self) -> None:
        entries = self.svc.list_audit(limit=2000)
        self.entries = {e.id: e for e in entries}
        self.table.fill([[e.seq, e.timestamp[:19].replace("T", " "), e.user_id, title(e.action), title(e.entity_type),
                          e.details or "", e.reason or "", e.source] for e in entries], keys=[e.id for e in entries])

    def show_details(self) -> None:
        e = self.entries.get(self.table.selected_key())
        if not e:
            return
        lines = [f"{f}: {json.dumps(b, ensure_ascii=False)}  →  {json.dumps(a, ensure_ascii=False)}"
                 for f, (b, a) in (e.changes or {}).items()]
        lines += ["", f"source: {e.source}", f"entity: {e.entity_id}", f"state:  {e.state_hash}",
                  f"hash:   {e.hash}", f"prev:   {e.prev_hash}"]
        self.details.setPlainText("\n".join(lines))

    def verify(self) -> None:
        result = guarded(self, self.svc.verify_audit)
        if result is None:
            return
        warnings = [f"anchor #{w['seq']}: {w['warning']}" for w in result.get("anchor_warnings", [])]
        coverage = list(result.get("coverage_warnings", []))
        if result["ok"]:
            self.status.setText(f"<span style='color:#15803d'><b>Audit log intact</b></span> – {result['entries']} "
                                f"entries, head #{result['head_seq']} <code>{result['head_hash'][:16]}…</code>"
                                + (f" · <span style='color:#b45309'>{len(warnings)} anchor proofs not checked "
                                   "against trust kept outside the database</span>" if warnings else "")
                                + (" · <span style='color:#b45309'>the newest entries are not anchored</span>"
                                   if coverage else ""))
            self.status.setToolTip("\n\n".join(coverage))   # what the chain cannot show: no dialog each time
            if warnings:
                QMessageBox.information(self, "Audit log", "\n".join(warnings[:30]))
        else:
            problems = [f"#{e['seq']}: {e['error']}" for e in result["chain_errors"]]
            problems += [f"{e['entity_type']} {e['entity_id'][:8]}: {e['error']}" for e in result["data_errors"]]
            problems += [f"anchor #{e['seq']}: {e['error']}" for e in result.get("anchor_errors", [])]
            self.status.setText(f"<span style='color:#b91c1c'><b>{len(problems)} integrity problems</b></span>")
            QMessageBox.warning(self, "Audit log", "\n".join(problems[:30]))



# ---------------------------------------------------------------------------

class ReportsPage(Page):
    """Closed periods, development over time and the comparison of two periods."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.admin_buttons: list = []
        self.closing_key = ""  # while the figures are calculated (see close_period)
        self.layout_.addWidget(heading("Reports"))
        self.layout_.addWidget(QLabel("Closing a period freezes its figures; reports always show what was reported. "
                                      "Periods: 2026-11 (month), 2026-Q4 (quarter), 2026 (year)."))
        bar = QHBoxLayout()
        self.key = QLineEdit()
        self.key.setPlaceholderText("2026-Q4")
        self.key.setMaximumWidth(120)
        self.note = QLineEdit()
        self.note.setPlaceholderText("Note (optional)")
        close = QPushButton("Close period")
        close.setProperty("primary", True)
        close.clicked.connect(self.close_period)
        reopen = QPushButton("Reopen selected")
        reopen.clicked.connect(self.reopen_period)
        self.admin_buttons += [close, reopen]
        card = QPushButton("Model card…")
        card.setToolTip("What the selected period's figures rested on and the conditions for using them, as they "
                        "were when it was closed")
        card.clicked.connect(self.model_card)
        report = QPushButton("Management report…")
        report.setToolTip("What the figures say, for management and the board, as Word or PowerPoint")
        report.clicked.connect(lambda: ManagementReportDialog(self.svc, self).exec())
        register = QPushButton("Risk register…")
        register.setToolTip("The risks with owners, controls and figures, as Excel to read or send on")
        register.clicked.connect(lambda: RegisterDialog(self.svc, parent=self).exec())
        for w in (QLabel("Period"), self.key, self.note, close, reopen, card, report, register):
            bar.addWidget(w)
        bar.addStretch()
        self.layout_.addLayout(bar)

        split = QSplitter(Qt.Vertical)
        top = QWidget()
        top_l = QHBoxLayout(top)
        self.periods = Table(["Period", "Status", "Closed", "By", "Expected loss", "Method", "Anchored", "Note"],
                             numeric=[4])
        top_l.addWidget(self.periods, 3)
        self.trend = Table(["Period", "Expected loss", "P99", "After insurance", "P99 after insurance", "Risks",
                            "Actual losses", "Method"], numeric=[1, 2, 3, 4, 5, 6])
        top_l.addWidget(self.trend, 2)
        split.addWidget(top)

        cmp_w = QWidget()
        cmp_l = QVBoxLayout(cmp_w)
        cmp_bar = QHBoxLayout()
        self.a, self.b = QComboBox(), QComboBox()
        go = QPushButton("Compare the two")
        go.clicked.connect(self.compare)
        for w in (QLabel("<b>Compare two analyses</b>"), self.a, QLabel("→"), self.b, go):
            cmp_bar.addWidget(w)
        cmp_bar.addStretch()
        cmp_l.addLayout(cmp_bar)
        self.method_note = QLabel()
        self.method_note.setWordWrap(True)
        role(self.method_note, "warning")
        cmp_l.addWidget(self.method_note)
        row = QHBoxLayout()
        self.bridge = Table(["Bridge (expected loss after controls)", "Amount"], numeric=[1])
        self.changes = Table(["Risk", "Status", "Before", "After", "Change", "Heat map"], numeric=[2, 3, 4])
        row.addWidget(self.bridge, 2)
        row.addWidget(self.changes, 5)
        cmp_l.addLayout(row)
        split.addWidget(cmp_w)
        self.layout_.addWidget(split, 1)

    def refresh(self) -> None:
        periods = self.svc.list_periods()
        totals = {f.period_key: f for f in self.svc.period_facts(level="total")}
        details = self.svc.period_details()
        method = {}
        for k, d in details.items():
            notes = [d["method"] or "unknown", "uncertain figures accepted" if d["accepted"] else "",
                     f"{d['uncertain_count']} uncertain figures" if d["uncertain_count"] else
                     "uncertainty not known" if d["uncertain_count"] is None else ""]
            method[k] = ", ".join(n for n in notes if n)
        p99 = {r["period"]: {True: " (uncertain)", False: "", None: " (not known how certain)"}[r["uncertain"]]
               for r in self.svc.trend("p99")}
        self.periods.fill([[p.key, p.status, (p.closed_at or "")[:10], p.closed_by or "",
                            money(totals[p.key].eal_residual) if p.key in totals else "–", method.get(p.key, ""),
                            "yes" if p.anchor_id else "",
                            " · ".join([p.note] * bool(p.note) + details.get(p.key, {}).get("remarks", []))]
                           for p in periods],
                          keys=[p.key for p in periods])
        closed = sorted((p for p in periods if p.status == "closed"), key=lambda p: p.end)

        def net(value: Optional[float]) -> str:  # periods closed before closing-4 only have the figures before it
            return "–" if value is None else money(value)
        self.trend.fill([[p.key, money(totals[p.key].eal_residual),
                          money(totals[p.key].p99) + p99.get(p.key, ""),
                          net(totals[p.key].eal_net), net(totals[p.key].p99_net),
                          totals[p.key].risk_count, money(totals[p.key].actual_loss), method[p.key]]
                         for p in closed])
        for r, p in enumerate(periods):  # the reasons
            reasons = "\n".join(f"{a['by']}: {a['reason']}" for a in details.get(p.key, {"accepted": []})["accepted"])
            self.periods.item(r, 5).setToolTip(reasons)
        for combo, default in ((self.a, -2), (self.b, -1)):
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems([p.key for p in closed])
            if current and combo.findText(current) >= 0:
                combo.setCurrentText(current)
            elif len(closed) >= 2:
                combo.setCurrentIndex(len(closed) + default)
            combo.blockSignals(False)

    def compare(self) -> None:
        if not self.a.currentText() or not self.b.currentText():
            return
        c = guarded(self, lambda: self.svc.compare_periods(self.a.currentText(), self.b.currentText()))
        if not c:
            return
        b = c["bridge"]
        self.bridge.fill([[f"Expected loss {c['a']}", money(b["start"])], ["+ new risks", money(b["new_risks"])],
                          ["− removed risks", money(b["removed_risks"])],
                          ["± changed estimates", money(b["changed_estimates"])],
                          ["± controls", money(b["controls"])], [f"Expected loss {c['b']}", money(b["end"])]])
        split = c["total"].get("p99_split")
        note = c["method"]["note"] or ""
        if split:
            note += f" Total P99: {money(split['risk'])} from the risk, {money(split['method'])} from the method."
        certain = c["total"]["p99_uncertain"]
        for side in ("a", "b"):
            if certain[side] is not False:
                note += f" The total P99 of {c[side]} is uncertain." if certain[side] else \
                    f" It is not known how certain the total P99 of {c[side]} is."
        self.method_note.setText(note)

        def hm(v):
            return f"{v[0]}×{v[1]}" if v else "–"
        rows = [[r["name"], r["status"], money(r["eal_residual"]["a"]), money(r["eal_residual"]["b"]),
                 money(r["eal_residual"]["change"]), f"{hm(r['heatmap']['a'])} → {hm(r['heatmap']['b'])}"]
                for r in c["risks"]]
        colors = {(i, 1): {"new": "#fed7aa", "removed": "#bbf7d0", "changed": "#fef08a"}.get(r["status"], "")
                  for i, r in enumerate(c["risks"])}
        self.changes.fill(rows, colors={k: v for k, v in colors.items() if v})

    def close_period(self) -> None:
        key = self.key.text().strip()
        if not key:
            return
        if self.background.work is not None or \
                not guarded(self, lambda: (self.svc.check_period_can_close(key), True)[1]):
            return
        self.closing_key = key
        self.background.start(f"Close {key}", self.svc.prepare_closing, self._prepared)

    def _prepared(self, work: Future[Any]) -> None:
        try:
            work.result()
        except PreparationStopped:
            return
        except (DomainError, ValueError, OSError) as e:
            show_error(self, e)
            return
        self._close_prepared(self.closing_key)

    def _close_prepared(self, key: str, accept: Optional[Dict[str, Any]] = None) -> None:
        note = self.note.text().strip() or None
        try:
            period = self.svc.close_period(key, note, accept, prepare=False)
        except UncertainFigures as e:
            accept = self._ask_to_accept(key, e)
            if accept is not None:
                self._close_prepared(key, accept)
            return
        except (DomainError, ValueError, OSError) as e:
            show_error(self, e)
            return
        QMessageBox.information(self, "Period closed", f"{period.key} closed; figures frozen"
                                + (" and audit chain anchored." if period.anchor_id else "."))
        self.key.clear()
        self.note.clear()
        self.changed()

    def _ask_to_accept(self, key: str, e: UncertainFigures) -> Optional[Dict[str, Any]]:
        figures = "\n".join(describe_uncertain(f) for f in e.figures)
        reason, ok = QInputDialog.getMultiLineText(
            self, f"Close {key} with uncertain figures?",
            "These figures are too uncertain to close a period with, unless they are accepted:\n\n"
            f"{figures}\n\nTo accept exactly these figures, give a reason. It is recorded in the audit log. "
            "Otherwise press Cancel; nothing is closed.")
        if not ok:
            return None
        return {"run_id": e.run_id, "figures": [f["id"] for f in e.figures], "reason": reason}

    def model_card(self) -> None:
        key = self.periods.selected_key()
        if not key:
            QMessageBox.information(self, "Model card", "Select a closed period first.")
            return
        card = guarded(self, lambda: self.svc.period_model_card(key))
        if card:
            ModelCardDialog(self.svc, parent=self, card=card).exec()

    def reopen_period(self) -> None:
        key = self.periods.selected_key()
        if not key:
            return
        reason, ok = QInputDialog.getText(
            self, "Reopen", f"Reopen {key}? Its frozen figures are kept as an earlier version.\n\n"
            "Reason (required, recorded in the audit log):")
        if ok and reason.strip():
            if guarded(self, lambda: self.svc.reopen_period(key, reason)):
                self.changed()



# ---------------------------------------------------------------------------

VERDICT_WORDS = {"as_expected": "as expected", "more_than_expected": "MORE than expected",
                 "fewer_than_expected": "FEWER than expected"}
LEVEL_NAMES = ("Very Low", "Low", "Medium", "High", "Very High")


def describe_count_test(label: str, t: Optional[Dict[str, Any]]) -> str:
    """One line for a backtest's count test (domain/backtest.count_test)."""
    if t is None:
        return f"{label}: not tested"
    low, high = t["interval_90"]
    return (f"{label}: {t['observed']} of {t['risks']}, expected {t['expected']:.1f} (90%: {low}-{high}), "
            f"p = {t['p_value']:.2f}: {VERDICT_WORDS[t['verdict']]}"
            + (" - too few to find small errors" if t["power_note"] else ""))


class ForecastChecksPage(Page):
    """Did the forecasts hold (backtest), and how did the risks move between the heat-map levels?"""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Forecast checks"))
        intro = QLabel("From the frozen figures of closed periods. The backtest compares a period's forecast with the "
                       "incidents of the year after it; the transitions show how the risks moved between the levels "
                       "of the 5x5 heat map. Both only read.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        self.tabs = QTabWidget()
        self.layout_.addWidget(self.tabs, 1)

        # -- backtest
        bt = QWidget()
        bt_l = QVBoxLayout(bt)
        bar = QHBoxLayout()
        self.bt_period = QComboBox()
        self.bt_period.currentIndexChanged.connect(self.backtest)
        bar.addWidget(QLabel("Forecast of period"))
        bar.addWidget(self.bt_period)
        bar.addStretch()
        bt_l.addLayout(bar)
        self.bt_summary = QLabel()
        self.bt_summary.setWordWrap(True)
        self.bt_summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bt_l.addWidget(self.bt_summary)
        row = QHBoxLayout()
        self.bt_calibration = Table(["Forecast chance of an incident", "Risks", "Expected", "Had one"],
                                    numeric=[1, 2, 3])
        self.bt_risks = Table(["Risk", "Chance", "Incidents", "Loss", "Over", "From"], numeric=[1, 2, 3])
        row.addWidget(self.bt_calibration, 2)
        row.addWidget(self.bt_risks, 3)
        bt_l.addLayout(row, 1)
        self.tabs.addTab(bt, "Backtest")

        # -- transitions
        tr = QWidget()
        tr_l = QVBoxLayout(tr)
        bar = QHBoxLayout()
        self.tr_mode = QComboBox()
        for label, data in (("Two periods", None), ("Every year", "year"), ("Every quarter", "quarter"),
                            ("Every month", "month")):
            self.tr_mode.addItem(label, data)
        self.tr_a, self.tr_b = QComboBox(), QComboBox()
        self.tr_after = QComboBox()
        self.tr_after.addItem("After controls", "residual")
        self.tr_after.addItem("Before controls", "inherent")
        for w in (self.tr_mode, self.tr_a, self.tr_b, self.tr_after):
            w.currentIndexChanged.connect(self.transitions)
            bar.addWidget(w)
        bar.addStretch()
        tr_l.addLayout(bar)
        self.tr_summary = QLabel()
        self.tr_summary.setWordWrap(True)
        tr_l.addWidget(self.tr_summary)
        self.tr_matrix = Table(["From \\ to", *LEVEL_NAMES, "Removed"], numeric=[1, 2, 3, 4, 5, 6])
        tr_l.addWidget(self.tr_matrix, 1)
        row = QHBoxLayout()
        self.tr_moves = Table(["Periods", "Risk", "From", "To"])
        self.tr_unchanged = Table(["Same estimate in every period", "Level", "Periods"], numeric=[2])
        row.addWidget(self.tr_moves, 3)
        row.addWidget(self.tr_unchanged, 2)
        tr_l.addLayout(row, 1)
        self.tabs.addTab(tr, "Transitions")

    def refresh(self) -> None:
        closed = [p.key for p in sorted(self.svc.list_periods(), key=lambda p: p.end) if p.status == "closed"]
        for combo, default in ((self.bt_period, 0), (self.tr_a, -2), (self.tr_b, -1)):
            current = combo.currentText()
            with QSignalBlocker(combo):
                combo.clear()
                combo.addItems(closed)
                if current in closed:
                    combo.setCurrentText(current)
                elif closed:
                    combo.setCurrentIndex(max(0, len(closed) + default) if default < 0 else 0)
        self.backtest()
        self.transitions()

    def backtest(self) -> None:
        key = self.bt_period.currentText()
        if not key:
            self.bt_summary.setText("No closed periods yet.")
            self.bt_calibration.fill([])
            self.bt_risks.fill([])
            return
        b = guarded(self, lambda: self.svc.backtest(key))
        if not b:
            return
        year = b["test_year"]
        lines = [f"<b>Forecast of {b['period']}</b> (run #{b['run_number']}, {b['method']}, after controls) "
                 f"against the incidents of {year['start']} to {year['end']}."]
        if b["complete"]:
            lines += [html.escape(describe_count_test("Risks with an incident", b["frequency"])),
                      html.escape(describe_count_test("Risks with a loss over their P90", b["exceedance"]["p90"])),
                      html.escape(describe_count_test("Risks with a loss over their P99", b["exceedance"]["p99"]))]
            together = self.svc.backtest_all()
            if together["years"] > 1:
                lines += [f"<b>{together['years']} test years together</b> ({', '.join(together['periods'])}), which "
                          "find smaller errors than one:",
                          html.escape(describe_count_test("Risks with an incident", together["frequency"])),
                          html.escape(describe_count_test("Risks with a loss over their P90", together["p90"])),
                          html.escape(describe_count_test("Risks with a loss over their P99", together["p99"]))]
            if b["brier"] is not None:
                lines.append(f"Brier score {b['brier']:.3f} (0 is perfect; always guessing 50% gives 0.25).")
        t = b["total"]
        if t["actual_loss"] is not None:
            where = {"below_p50": "below P50", "p50_p90": "between P50 and P90", "p90_p99": "between P90 and P99",
                     "above_p99": "ABOVE P99", None: "so far"}[t["position"]]
            lines.append(f"Actual total loss {money(t['actual_loss']).strip()} ({where}; forecast P50 "
                         f"{money(t['p50'] or 0).strip()}, P99 {money(t['p99'] or 0).strip()}).")
        lines += [html.escape(n) for n in b["notes"]]
        lines.append("The tests assume independent risks; correlated risks make clusters of incidents more likely.")
        self.bt_summary.setText("<br>".join(lines))
        self.bt_calibration.fill([[f"{c['from']:.0%} - {c['to']:.0%}", c["risks"], f"{c['expected']:.1f}",
                                   c["observed"]] for c in b["calibration"] if c["risks"]] if b["complete"] else [])
        rows, colors = [], {}
        for i, r in enumerate(b["risks"]):
            over = "P99" if r["over_p99"] else "P90" if r["over_p90"] else ""
            rows.append([r["name"] or r["id"], f"{r['prob_any_loss']:.0%}", r["events"],
                         money(r["loss"]) if r["loss"] is not None else "-", over, backtest.sources(r)])
            if over:
                colors[(i, 4)] = "#fecaca" if over == "P99" else "#fef08a"
        for r in b["not_forecast"]:
            rows.append([r["name"] or r["id"], "not in forecast", r["events"], money(r["loss"]), "",
                         backtest.sources(r)])
            colors[(len(rows) - 1, 1)] = "#fed7aa"
        self.bt_risks.fill(rows, colors=colors)

    def transitions(self) -> None:
        mode = self.tr_mode.currentData()
        self.tr_a.setVisible(mode is None)
        self.tr_b.setVisible(mode is None)
        a, b = self.tr_a.currentText(), self.tr_b.currentText()
        if mode is None and (not a or not b or a == b):
            self.tr_summary.setText("Choose two different closed periods, or a period type.")
            for table in (self.tr_matrix, self.tr_moves, self.tr_unchanged):
                table.fill([])
            return
        basis = self.tr_after.currentData()
        try:
            t = self.svc.transitions(a, b, None, basis) if mode is None else \
                self.svc.transitions(period_type=mode, basis=basis)
        except DomainError as e:  # e.g. fewer than two closed periods of the type
            self.tr_summary.setText(html.escape(tr(str(e))))
            for table in (self.tr_matrix, self.tr_moves, self.tr_unchanged):
                table.fill([])
            return
        s = t["summary"]
        self.tr_summary.setText(f"Periods {', '.join(t['periods'])}: {s['moves']} moves, <b>{s['worse']} worse</b>, "
                                f"{s['better']} better, {s['same']} on the same level ({s['same_estimate']} with "
                                f"exactly the same estimate); {s['new']} new, {s['removed']} removed.")
        names = {"new": "New"}
        rows, colors = [], {}
        for i, r in enumerate(t["rows"]):
            rows.append([names.get(r, r)] + [t["counts"][r][c] or "" for c in t["columns"]])
            for j, c in enumerate(t["columns"], start=1):
                if not t["counts"][r][c] or r == "new" or c == "removed":
                    continue
                worse, better = LEVEL_NAMES.index(c) > LEVEL_NAMES.index(r), LEVEL_NAMES.index(c) < LEVEL_NAMES.index(r)
                colors[(i, j)] = "#fecaca" if worse else "#bbf7d0" if better else "#f1f5f9"
        self.tr_matrix.fill(rows, colors=colors)
        self.tr_matrix.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)  # a matrix: equal columns
        self.tr_matrix.setSortingEnabled(False)
        moves = [(p["from"], p["to"], m) for p in t["pairs"] for m in p["moves"]]
        self.tr_moves.fill([[f"{x} -> {y}", m["name"] or m["id"], m["from"] or "new", m["to"] or "removed"]
                            for x, y, m in moves],
                           colors={(i, 3): {"worse": "#fecaca", "better": "#bbf7d0"}.get(m["direction"], "#fed7aa")
                                   for i, (_, _, m) in enumerate(moves)})
        self.tr_unchanged.fill([[u["name"] or u["id"], u["level"], u["periods"]] for u in t["unchanged_throughout"]])


# ---------------------------------------------------------------------------

SEVERITY_COLORS = {"high": "#fecaca", "medium": "#fef08a", "low": "#e5e7eb"}


class ThirdPartyPage(Page):
    """Suppliers, the services we deliver and our customers; concentration and review findings."""

    TABS = ("Suppliers", "Services", "Customers")

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Third parties"))
        self.cards = {k: Card(k) for k in ("Suppliers", "Customers", "Contract value", "Regulated customers",
                                           "To look at")}
        row = QHBoxLayout()
        for c in self.cards.values():
            row.addWidget(c)
        self.layout_.addLayout(row)

        bar = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItems(self.TABS)
        self.kind.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.kind)
        bar.addStretch()
        self.stress_hours = QSpinBox()
        self.stress_hours.setRange(1, 24 * 30)
        self.stress_hours.setValue(24)
        self.stress_hours.setSuffix(" h")
        stress = QPushButton("Stress test selected")
        stress.setToolTip("What an outage of this length costs us and our customers")
        stress.clicked.connect(self.run_stress)
        concentration = QPushButton("Concentration")
        concentration.setToolTip("What each supplier puts at stake, with the redundancy that saves services and the "
                                 "single points of failure")
        concentration.clicked.connect(self.run_concentration)
        bar.addWidget(concentration)
        tolerance = QPushButton("Impact tolerance…")
        tolerance.setToolTip("Per service: how long it may be down, and the chance a year of an outage beyond it")
        tolerance.clicked.connect(lambda: ImpactToleranceDialog(self.svc, self).exec())
        bar.addWidget(tolerance)
        major = QPushButton("DORA major incidents…")
        major.setToolTip("Per risk: how often one incident would be a major ICT-related incident under DORA")
        major.clicked.connect(lambda: DoraMajorIncidentsDialog(self.svc, self).exec())
        bar.addWidget(major)
        reports = QPushButton("Assurance reports…")
        reports.setToolTip("Suppliers' ISAE 3402 and SOC 2 reports: read the PDF, review, import; and what a review "
                           "would ask about")
        reports.clicked.connect(lambda: AssuranceReportsDialog(self.svc, self, self.can_edit).exec())
        bar.addWidget(reports)
        customer = QPushButton("Customer report…")
        customer.setToolTip("For the selected customer: what it should know about our services, as Word or a page to "
                            "print")
        customer.clicked.connect(self.save_customer_report)
        bar.addWidget(customer)
        dora = QPushButton("DORA register extract…")
        dora.setToolTip("For the selected customer: what its DORA register of information needs from us")
        dora.clicked.connect(self.export_dora)
        bar.addWidget(dora)
        bar.addWidget(QLabel("Outage"))
        bar.addWidget(self.stress_hours)
        bar.addWidget(stress)
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)

        split = QSplitter(Qt.Vertical)
        self.table = Table(["Name"])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_exposure)
        self.filled_tab = self._tab()  # what the rows (and the selected key) in the table are
        split.addWidget(self.table)
        bottom = QWidget()
        bl = QHBoxLayout(bottom)
        self.exposure = QPlainTextEdit()
        self.exposure.setReadOnly(True)
        self.exposure.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.exposure.setPlaceholderText("Select a row to see what depends on it")
        bl.addWidget(self.exposure, 2)
        self.findings = Table(["To look at", "Name", "Type", "Severity"])
        bl.addWidget(self.findings, 3)
        split.addWidget(bottom)
        self.layout_.addWidget(split, 1)

    def _tab(self) -> str:
        return self.TABS[max(self.kind.currentIndex(), 0)]   # not its text, which can be translated

    def refresh(self) -> None:
        o = self.svc.third_party_overview()
        t = o["totals"]
        high = sum(1 for f in o["findings"] if f["severity"] == "high")
        self.cards["Suppliers"].set(str(t["suppliers"]), f"{t['services']} services")
        self.cards["Customers"].set(str(t["customers"]), f"{t['critical_function_customers']} critical function")
        self.cards["Contract value"].set(compact(t["contract_value"]), "per year")
        self.cards["Regulated customers"].set(str(t["regulated_customers"]), "NIS2, DORA, CER ...")
        self.cards["To look at"].set(str(len(o["findings"])), f"{high} high")
        tab = self._tab()
        regs = lambda d: ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in d.items())
        if tab == "Suppliers":
            by_id = {x.id: x for x in self.svc.list_suppliers()}
            headers = ["Supplier", "Tier", "Country", "Services", "Customers", "Contract value", "Regulation",
                       "Next review", "Exit plan"]
            rows = [[x["name"], title(x["tier"]), x["country"] or "", x["service_count"], x["customer_count"],
                     money(x["contract_value"]), regs(x["by_regulation"]), by_id[x["id"]].next_review or "",
                     "yes" if by_id[x["id"]].exit_plan else "no"] for x in o["suppliers"]]
            keys, numeric = [x["id"] for x in o["suppliers"]], [3, 4, 5]
        elif tab == "Services":
            headers = ["Service", "Criticality", "Suppliers (incl. 4th parties)", "Customers", "Contract value",
                       "Regulation", "Notify within"]
            rows = [[x["name"], title(x["criticality"]), x["supplier_count"], x["customer_count"],
                     money(x["contract_value"]), regs(x["by_regulation"]),
                     "" if x["shortest_notification_hours"] is None else f"{x['shortest_notification_hours']:g} h"]
                    for x in o["services"]]
            keys, numeric = [x["id"] for x in o["services"]], [2, 3, 4]
        else:
            customers = self.svc.list_customers()
            headers = ["Customer", "Sector", "Regulation", "Critical function", "Services", "Contract value",
                       "Notify within", "Audit rights", "Exit support"]
            rows = [[c.name, c.sector or "", ", ".join(r.replace("_", " ") for r in c.regulations),
                     "yes" if c.critical_function else "", len(c.service_ids), money(c.contract_value),
                     "" if c.notification_hours is None else f"{c.notification_hours:g} h",
                     "yes" if c.audit_rights else "no", "yes" if c.exit_support else "no"] for c in customers]
            keys, numeric = [c.id for c in customers], [4, 5]
        # Changing the rows and columns also changes the selection. Until the table is filled, its keys
        # belong to the tab before, so nothing may look them up.
        blocker = QSignalBlocker(self.table)
        if tab != self.filled_tab:
            self.table.setCurrentCell(-1, -1)
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.numeric = set(numeric)
        self.table.fill(rows, keys=keys)
        self.filled_tab = tab
        blocker.unblock()
        self.findings.fill([[f["finding"], f["name"], f["entity_type"], f["severity"]] for f in o["findings"]],
                           colors={(i, 3): SEVERITY_COLORS[f["severity"]] for i, f in enumerate(o["findings"])})
        self.exposure.clear()

    def show_exposure(self) -> None:
        key = self.table.selected_key()
        if not key:
            return
        tab = self._tab()
        lines = []
        if tab == "Customers":
            p = self.svc.customer_profile(key)
            lines.append(f"{p['customer']['name']} depends on:")
            lines += [f"  service   {s['name']} ({title(s['criticality'])})" for s in p["services"]]
            lines += [f"  supplier  {s['name']} ({'direct' if s['depth'] == 1 else 'fourth party'}, "
                      f"{s['country'] or '?'})" for s in p["suppliers"]]
            lines += [f"  risk      {r['name']} ({r['level']}, {money(r['expected_annual_loss']).strip()}/yr)"
                      for r in p["risks"]]
            lines += [f"  control   {c['name']} ({title(c['implementation_status'])})" for c in p["controls"]]
        else:
            e = self.svc.supplier_exposure(key) if tab == "Suppliers" else self.svc.service_exposure(key)
            name = (e.get("supplier") or e.get("service"))["name"]
            lines.append(f"If {name} fails: {e['customer_count']} customers, contract value "
                         f"{money(e['contract_value']).strip()}, {e['critical_function_customers']} with a "
                         "critical function")
            if e["shortest_notification_hours"] is not None:
                lines.append(f"Shortest notification deadline: {e['shortest_notification_hours']:g} hours")
            lines += [f"  via       {v['name']}" for v in e.get("via_suppliers", [])]
            lines += [f"  service   {s['name']} ({title(s['criticality'])})" for s in e.get("services", [])]
            lines += [f"  needs     {s['name']} ({'direct' if s['depth'] == 1 else 'level ' + str(s['depth'])})"
                      for s in e.get("suppliers", [])]
            lines += [f"  customer  {c['name']}  {', '.join(c['regulations'])}" for c in e["customers"]]
            lines += [f"  risk      {r['name']} ({r['level']})" for r in e["risks"]]
        self.exposure.setPlainText("\n".join(lines))

    def run_stress(self) -> None:
        key = self.table.selected_key()
        tab = self._tab()
        if not key or tab == "Customers":
            QMessageBox.information(self, "Stress test", "Select a supplier or a service first.")
            return
        hours = self.stress_hours.value()
        st = guarded(self, lambda: self.svc.stress_test(hours, **({"supplier_id": key} if tab == "Suppliers"
                                                                   else {"service_id": key})))
        if not st:
            return
        lines = [f"{st['source']['name']} down for {hours} hours costs {money(st['total']).strip()}",
                 f"  own cost {money(st['own_cost']).strip()}, customer penalties {money(st['penalties']).strip()}"]
        lines += [f"  {'own cost' if r['kind'] == 'service' else 'penalty':<9} {r['name'][:32]:<33}"
                  f"{money(r['loss']).strip():>12}" for r in st["costs"]]
        lines += [f"  {x['name']} fails over and is down {x['failover_hours']:g} hours" for x in st["failing_over"]]
        if st["total_if_failover_fails"] is not None:
            lines.append(f"If no failover works, it costs {money(st['total_if_failover_fails']).strip()}")
        if st["notify_within"]:
            lines.append("To be told, from when we find out: "
                         + ", ".join(tr(f"{x['customer']} within {x['hours']:g} hours") for x in st["notify_within"]))
        if st["customers_without_penalty_terms"]:
            lines.append("No penalty terms registered for: " + ", ".join(st["customers_without_penalty_terms"]))
        self.exposure.setPlainText("\n".join(lines))

    def run_concentration(self) -> None:
        hours = self.stress_hours.value()
        r = guarded(self, lambda: self.svc.supplier_concentration(hours))
        if not r:
            return
        lines = [f"What each supplier puts at stake (an outage of {hours} hours)"]
        for x in r["suppliers"]:
            share = f", {x['share_of_contract_value']:.0%} of the contract value" \
                if x["share_of_contract_value"] is not None else ""
            lines.append(f"{x['name']}{'' if x['direct'] else ' (fourth party)'}: {len(x['services_hit'])} services, "
                         f"{x['customer_count']} customers{share}; own expected loss "
                         f"{money(x['own_expected_loss']).strip()}, outage {money(x['outage_cost']).strip()}")
            if x["p99_of_its_risks"] is not None:
                lines.append(f"    the risks that start at it or hit what it carries: P99 "
                             f"{money(x['p99_of_its_risks']).strip()} a year ({len(x['risks'])} risks)")
            if x["exit_scenario"]:
                lines.append(f"    lost for good, until the exit is done ({x['exit_scenario']['hours'] / 168:g} weeks): "
                             f"up to {money(x['exit_scenario']['total']).strip()}")
            if x["saved_by_redundancy"]:
                lines.append(f"    saved by a backup: {', '.join(x['saved_by_redundancy'])}; "
                             f"{money(x['outage_cost_if_failover_fails']).strip()} if the failover fails")
        lines += [f"Single point of failure: {p['name']}: {'; '.join(tr(x) for x in p['why'])}"
                  for p in r["single_points_of_failure"]]
        lines += [f"Tier: {m['name']} is {m['note']}" for m in r["tier_mismatches"]]
        lines += [f"Shared subcontractor: {s['service']} is backed up by {' and '.join(s['backups'])}, but all "
                  f"depend on {s['subcontractor']}" for s in r["shared_subcontractors"]]
        for label, field in (("One group", "parent_company"), ("One country", "country")):
            for x in r["by_parent_company" if field == "parent_company" else "by_country"]:
                share = f", {x['share_of_contract_value']:.0%} of the contract value" \
                    if x["share_of_contract_value"] is not None else ""
                lines.append(f"{label}: {x[field]}: {', '.join(x['suppliers'])}; {len(x['services_hit'])} services{share}")
        lines += [f"Note: {n}" for n in r["notes"]]
        self.exposure.setPlainText("\n".join(lines))

    def save_customer_report(self) -> None:
        key = self.table.selected_key()
        if not key or self._tab() != "Customers":
            QMessageBox.information(self, "Customer report", "Select a customer first.")
            return
        CustomerReportDialog(self.svc, key, self).exec()

    def export_dora(self) -> None:
        key = self.table.selected_key()
        if not key or self._tab() != "Customers":
            QMessageBox.information(self, "DORA register extract", "Select a customer first.")
            return
        x = guarded(self, lambda: self.svc.dora_extract(key))
        if not x:
            return
        lines = [f"{x['customer']['name']}: providers in the chain behind its services"]
        lines += [f"  rank {r['rank']}  {r['provider'][:30]:<31}{r['lei'] or '':<22}serves {r['recipient']}"
                  for r in x["supply_chain"]]
        if x["gaps"]:
            lines += ["", "Still missing:"] + [f"  - {g}" for g in x["gaps"]]
        self.exposure.setPlainText("\n".join(lines))
        path, _ = QFileDialog.getSaveFileName(self, "Save DORA register extract",
                                              f"dora-{x['customer']['name']}.xlsx", "Excel workbook (*.xlsx)")
        if path:
            def write():
                with open(path, "wb") as f:
                    f.write(self.svc.export_dora_extract(key))
                return True
            guarded(self, write)

    def _dialog(self, entity=None):
        tab = self._tab()
        cls = {"Suppliers": SupplierDialog, "Services": ServiceDialog, "Customers": CustomerDialog}[tab]
        return cls(self.svc, entity, parent=self)

    def add(self):
        dialog = self._dialog()
        if dialog.exec():
            v = dialog.values()
            tab = self._tab()
            if tab == "Suppliers":
                fn = lambda: self.svc.create_supplier(v.pop("name"), **v)
            elif tab == "Services":
                fn = lambda: self.svc.create_service(v.pop("business_unit_id"), v.pop("name"), **v)
            else:
                fn = lambda: self.svc.create_customer(v.pop("name"), **v)
            if guarded(self, fn):
                self.changed()

    def _ops(self):
        return {"Suppliers": (self.svc.get_supplier, self.svc.update_supplier, self.svc.delete_supplier),
                "Services": (self.svc.get_service, self.svc.update_service, self.svc.delete_service),
                "Customers": (self.svc.get_customer, self.svc.update_customer, self.svc.delete_customer)}[self._tab()]

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        get, update, _ = self._ops()
        dialog = self._dialog(get(key))
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: update(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if not key:
            return
        get, _, remove = self._ops()
        entity = get(key)
        reason, ok = QInputDialog.getText(self, "Delete", f"Delete '{entity.name}'? Links to it are removed."
                                          "\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: remove(key)) is not None:
                    self.changed()


class PortfolioPage(Page):
    """Risk appetite (checked against the current figures) and correlations between risks."""

    CHECK_TRIALS = 20_000

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Appetite and correlation"))
        intro = QLabel("The appetite says how large losses the organisation accepts, and how often. Correlations "
                       "say which risks tend to have bad years together; they make the tail of the total "
                       "heavier without changing any single risk.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        split = QSplitter(Qt.Vertical)

        top = QWidget()
        tl = QVBoxLayout(top)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("<b>Risk appetite</b> – checked with controls"))
        self.check_info = QLabel("")
        role(self.check_info, "muted")
        self.check_info.setWordWrap(True)
        bar.addWidget(self.check_info, 1)
        self.full = DependenceBox(svc, self.refresh, purpose="reports")
        bar.addWidget(self.full)
        for text, slot in (("New", self.add_appetite), ("Edit", self.edit_appetite), ("Delete", self.delete_appetite)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        tl.addLayout(bar)
        self.appetites = Table(["Appetite", "Applies to", "Tolerance", "Status", "Worst point"])
        self.appetites.doubleClicked.connect(lambda *_: self.edit_appetite())
        tl.addWidget(self.appetites)
        split.addWidget(top)

        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("<b>Correlations</b> between risks"))
        bar.addStretch()
        for text, slot in (("New", self.add_correlation), ("Edit", self.edit_correlation),
                           ("Delete", self.delete_correlation)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        bl.addLayout(bar)
        self.correlations = Table(["Risk A", "Risk B", "Coefficient", "Loss correlation", "Rationale"],
                                  numeric=[2, 3])
        self.correlations.doubleClicked.connect(lambda *_: self.edit_correlation())
        bl.addWidget(self.correlations)
        split.addWidget(bottom)

        last = QWidget()
        wl = QVBoxLayout(last)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("<b>Shared weaknesses</b> between controls"))
        self.shared_info = QLabel("")
        role(self.shared_info, "muted")
        self.shared_info.setWordWrap(True)
        bar.addWidget(self.shared_info, 1)
        for text, slot in (("New", self.add_shared), ("Edit", self.edit_shared), ("Delete", self.delete_shared)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        wl.addLayout(bar)
        self.shared = Table(["Shared weakness", "Controls", "Degree", "Risk", "Loss a year", "If independent",
                             "If always together", "Reason"], numeric=[2, 4, 5, 6])
        self.shared.doubleClicked.connect(lambda *_: self.edit_shared())
        wl.addWidget(self.shared)
        self.failures = Table(["If all fail in a year", "Chance per year", "Risks hit", "Extra loss that year", "Mean",
                               "P90", "P99"], numeric=[1, 2, 3, 4, 5, 6])
        self.failures.setMaximumHeight(130)
        self.failures_info = QLabel("")
        role(self.failures_info, "muted")
        self.failures_info.setWordWrap(True)
        wl.addWidget(self.failures)
        wl.addWidget(self.failures_info)
        split.addWidget(last)
        self.layout_.addWidget(split, 1)

    def refresh_shared(self) -> None:
        r = guarded(self, self.svc.shared_weakness_report)
        if r is None:
            return
        rows, keys, tips = [], [], {}
        for w in r["weaknesses"]:
            for x in w["risks"] or [None]:
                if x and x["note"]:
                    tips[(len(rows), 3)] = x["note"]
                rows.append([w["name"], ", ".join(c["name"] for c in w["controls"]), f"{w['degree']:.2f}",
                             x["name"] if x else "no risk has two of them with an effect" if w["degree"] else "",
                             *([compact(x[k]) for k in ("loss", "loss_independent", "loss_together")] if x
                               else ["", "", ""]), w["reason"]])
                keys.append(w["id"])
        self.shared.fill(rows, keys=keys)
        for (i, j), text in tips.items():
            item = self.shared.item(i, j)
            if item is not None:
                item.setToolTip(text)
        t = r["total"]
        self.shared_info.setText("Controls are taken to fail independently of each other." if not rows else "" if not t else
                                 f"All risks lose {compact(t['stated']['mean'])} a year on average, with independent controls "
                                 f"{compact(t['independent']['mean'])}. The degree is a judgement.")

        self.refresh_failures(any(w["chance"] for w in r["weaknesses"]))

    def refresh_failures(self, stated: bool) -> None:
        """What the years when controls fail on several risks at once do to the total; hidden until a chance is given."""
        self.failures.setVisible(stated)
        self.failures_info.setVisible(stated)
        if not stated:
            return
        with busy():
            r = guarded(self, self.svc.common_failure_report)
        if r is None:
            return

        def figures(row: Optional[Dict[str, float]]) -> List[str]:
            return [compact(row[k]) for k in ("mean", "p90", "p99")] if row else ["", "", ""]
        rows = []
        if r["all"]:
            rows.append(["Without such years", "", "", "", *figures(r["all"]["without"])])
        for w in r["weaknesses"]:
            rows.append([w["name"], f"{w['chance']:.1%}", str(len(w["risks"])), compact(w["loss_when_failed"]),
                         *figures(w["with_only"])])
        if r["all"] and len(r["weaknesses"]) > 1:
            rows.append(["All of them", "", "", "", *figures(r["all"]["with"])])
        self.failures.fill(rows)
        self.failures_info.setText(r["note"])

    def add_shared(self):
        if not self.svc.list_controls():
            QMessageBox.information(self, "Shared weakness", "A shared weakness needs a control.")
            return
        dialog = SharedWeaknessDialog(self.svc, parent=self)
        if dialog.exec() and guarded(self, lambda: self.svc.create_shared_weakness(**dialog.values())):
            self.changed()

    def edit_shared(self):
        key = self.shared.selected_key()
        if not key:
            return
        dialog = SharedWeaknessDialog(self.svc, self.svc.get_shared_weakness(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_shared_weakness(key, **dialog.values())):
                    self.changed()

    def delete_shared(self):
        key = self.shared.selected_key()
        if key and QMessageBox.question(self, "Delete", "Delete this shared weakness?") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_shared_weakness(key)) is not None:
                self.changed()

    def refresh(self) -> None:
        self.refresh_shared()
        risks = {r.id: r.name for r in self.svc.list_risks()}
        units = unit_names(self.svc)
        corrs = self.svc.list_correlations()
        apps = self.svc.list_appetites()
        report = None
        if risks and (apps or corrs):   # Monte Carlo also measures the loss correlation each pair achieves
            engine, note, vary = self.svc.engine_for("interactive", full=self.full.isChecked())
            report = guarded(self, lambda: self.svc.simulation_report(self.CHECK_TRIALS, 42, engine=engine,
                                                                      vary_drivers=vary))
            how = (f"Monte Carlo, {self.CHECK_TRIALS:,} years" if engine == "monte_carlo" else "exact")
            self.check_info.setText(f"({how}{'. ' + note if note else ''})")
        else:
            self.check_info.setText("")
        checked = {a["id"]: a for a in (report or {}).get("appetite", [])}
        rows, colors = [], {}
        for i, a in enumerate(apps):
            c = checked.get(a.id)
            if c is None:
                status, worst = "–", ""
            else:
                status = "outside" if c["breached"] else "within"
                colors[(i, 3)] = "#fecaca" if c["breached"] else "#bbf7d0"
                w = max(c["points"], key=lambda p: p["ratio"] or 0)
                worst = f"> {compact(w['loss'])}: {w['actual']:.1%} (accepted {w['tolerance']:.1%})"
            rows.append([a.name, units.get(a.business_unit_id, "Whole organisation"), tolerance_text(a.points),
                         status, worst])
        self.appetites.fill(rows, keys=[a.id for a in apps], colors=colors)
        achieved = {(p["risk_a_id"], p["risk_b_id"]): p["achieved"]
                    for p in ((report or {}).get("correlation") or {}).get("pairs", [])}
        self.correlations.fill(
            [[risks.get(c.risk_a_id, "?"), risks.get(c.risk_b_id, "?"), f"{c.coefficient:.2f}",
              f"{achieved[(c.risk_a_id, c.risk_b_id)]:.2f}" if (c.risk_a_id, c.risk_b_id) in achieved else "",
              c.rationale or ""] for c in corrs], keys=[c.id for c in corrs])

    def add_appetite(self):
        dialog = AppetiteDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_appetite(v.pop("name"), v.pop("points"), **v)
            if guarded(self, create):
                self.changed()

    def edit_appetite(self):
        key = self.appetites.selected_key()
        if not key:
            return
        dialog = AppetiteDialog(self.svc, self.svc.get_appetite(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_appetite(key, **dialog.values())):
                    self.changed()

    def delete_appetite(self):
        key = self.appetites.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the appetite '{self.svc.get_appetite(key).name}'?") \
                == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_appetite(key)) is not None:
                self.changed()

    def add_correlation(self):
        if len(self.svc.list_risks()) < 2:
            QMessageBox.information(self, "Correlation", "A correlation needs at least two risks.")
            return
        dialog = CorrelationDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_correlation(v.pop("risk_a_id"), v.pop("risk_b_id"), v.pop("coefficient"), **v)
            if guarded(self, create):
                self.changed()

    def edit_correlation(self):
        key = self.correlations.selected_key()
        if not key:
            return
        dialog = CorrelationDialog(self.svc, self.svc.get_correlation(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_correlation(key, **dialog.values())):
                    self.changed()

    def delete_correlation(self):
        key = self.correlations.selected_key()
        if key and QMessageBox.question(self, "Delete", "Delete this correlation?") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_correlation(key)) is not None:
                self.changed()

DEADLINE_COLORS = {"overdue": "#fecaca", "due_soon": "#fef08a", "late": "#fed7aa", "sent": "#bbf7d0",
                   "not_sent": "#fecaca"}
DEADLINE_TEXT = {"overdue": "overdue", "due_soon": "due soon", "pending": "pending", "sent": "sent", "late": "sent late",
                 "no_deadline": "no deadline", "not_sent": "not sent"}


class IncidentsPage(Page):
    """Incidents and the clock they start: NIS2 reporting and each affected customer's notification deadline."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Incidents"))
        self.cards = {k: Card(k) for k in ("Open incidents", "Deadlines overdue", "Due within 12 h", "Not assessed")}
        row = QHBoxLayout()
        for c in self.cards.values():
            row.addWidget(c)
        self.layout_.addLayout(row)
        bar = QHBoxLayout()
        self.show_closed = QComboBox()
        self.show_closed.addItem("Open incidents", True)
        self.show_closed.addItem("All incidents", False)
        self.show_closed.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.show_closed)
        bar.addStretch()
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Detected", "Incident", "Status", "NIS2", "Customers", "Next deadline", "Overdue"],
                           numeric=[4, 6])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_deadlines)
        split.addWidget(self.table)
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        dbar = QHBoxLayout()
        self.affected = QLabel("Select an incident to see its deadlines")
        self.affected.setWordWrap(True)
        dbar.addWidget(self.affected, 1)
        sent = QPushButton("Mark sent now")
        sent.clicked.connect(lambda: self.mark(None))
        undo = QPushButton("Undo")
        undo.clicked.connect(lambda: self.mark(""))
        for b in (sent, undo):
            self.edit_buttons.append(b)
            dbar.addWidget(b)
        bl.addLayout(dbar)
        self.deadlines = Table(["Deadline", "To", "Due", "Status", "Time left", "Sent", "Note"])
        bl.addWidget(self.deadlines)
        split.addWidget(bottom)
        self.layout_.addWidget(split, 1)

    def refresh(self) -> None:
        o = self.svc.incident_overview()
        self.cards["Open incidents"].set(str(len(o["open"])))
        self.cards["Deadlines overdue"].set(str(o["overdue"]))
        self.cards["Due within 12 h"].set(str(sum(1 for d in o["deadlines"] if d["status"] == "due_soon")))
        self.cards["Not assessed"].set(str(o["unassessed"]), "NIS2 significance")
        by_id = {r["id"]: r for r in o["open"]}
        incidents = self.svc.list_incidents(open_only=self.show_closed.currentData())
        rows, colors = [], {}
        for n, i in enumerate(incidents):
            r = by_id.get(i.id, {})
            if r.get("overdue"):
                colors[(n, 6)] = "#fecaca"
            rows.append([i.detected_at.replace("T", " "), i.title, title(i.status),
                         {True: "significant", False: "no", None: "not assessed"}[i.nis2_significant],
                         r.get("customer_count", ""), (r.get("next_due") or "").replace("T", " "), r.get("overdue", "")])
        self.table.fill(rows, keys=[i.id for i in incidents], colors=colors)
        self.deadlines.fill([])
        self.affected.setText("Select an incident to see its deadlines")

    def show_deadlines(self) -> None:
        key = self.table.selected_key()
        if not key:
            return
        d = self.svc.incident_deadlines(key)
        services = ", ".join(html.escape(f"{s['name']} ({s['how']})") for s in d["services"]) or "none registered"
        self.affected.setText(f"<b>Services hit:</b> {services}<br><b>Customers:</b> "
                              + (", ".join(html.escape(c["name"]) for c in d["customers"]) or "none")
                              + ("" if d["nis2_assessed"] else "<br><span style='color:#b45309'>NIS2 significance not "
                                 "assessed yet: the reporting deadlines are not shown until it is.</span>"))
        rows = [[x["label"], x["to"], (x["due"] or "-").replace("T", " "), DEADLINE_TEXT[x["status"]],
                 "" if x["hours_left"] is None else f"{x['hours_left']:g} h",
                 (x["sent_at"] or "").replace("T", " "), x.get("note") or ""] for x in d["deadlines"]]
        self.deadlines.fill(rows, keys=[x["key"] for x in d["deadlines"]],
                            colors={(n, 3): DEADLINE_COLORS[x["status"]] for n, x in enumerate(d["deadlines"])
                                    if x["status"] in DEADLINE_COLORS})

    def mark(self, sent_at) -> None:
        inc, key = self.table.selected_key(), self.deadlines.selected_key()
        if not inc or not key:
            QMessageBox.information(self, "Incidents", "Select an incident and one of its deadlines first.")
            return
        if guarded(self, lambda: self.svc.record_notification(inc, key, sent_at)):
            self.changed()
            self._reselect(inc)
            self.show_deadlines()  # the refresh cleared them; the selection may not have changed

    def _reselect(self, incident_id: str) -> None:
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0) and self.table.item(r, 0).data(Qt.UserRole) == incident_id:
                self.table.selectRow(r)

    def add(self):
        dialog = IncidentDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_incident(v.pop("title"), v.pop("detected_at"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = IncidentDialog(self.svc, self.svc.get_incident(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_incident(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if not key:
            return
        reason, ok = QInputDialog.getText(self, "Delete", f"Delete the incident '{self.svc.get_incident(key).title}'?"
                                          "\n\nReason (recorded in the audit log):")
        if ok and guarded(self, lambda: self.svc.delete_incident(key)) is not None:
            self.changed()


class DriversPage(Page):
    """Common causes behind risks, how much each matters, and what changing one would do."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Drivers"))
        intro = QLabel("A driver is a common cause behind several risks. Its level scales them (1 = as estimated); "
                       "its bad-year multiplier makes them have bad years together (Monte Carlo). The swing columns "
                       "show the total with the driver 20% lower vs 20% higher: which causes matter most.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        for text, slot in (("New driver", self.add), ("Edit", self.edit), ("Delete", self.delete),
                           ("Add effect on a risk", self.add_effect)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        bar.addStretch()
        self.try_level = QDoubleSpinBox()
        self.try_level.setRange(0.05, 20)
        self.try_level.setSingleStep(0.1)
        self.try_level.setValue(0.8)
        try_btn = QPushButton("What if")
        try_btn.setToolTip("What would the selected driver at this level do?")
        try_btn.clicked.connect(self.what_if)
        bar.addWidget(QLabel("Try level"))
        bar.addWidget(self.try_level)
        bar.addWidget(try_btn)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Driver", "Level", "Bad year", "Risks", "Drives EAL", "EAL swing", "P99 swing", "Indicator"],
                           numeric=[1, 2, 3, 4, 5, 6])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_effects)
        split.addWidget(self.table)
        bottom = QWidget()
        bl = QHBoxLayout(bottom)
        self.effects = Table(["Risk", "Frequency", "Loss", "Rationale"], numeric=[1, 2])
        self.effects.doubleClicked.connect(lambda *_: self.edit_effect())
        bl.addWidget(self.effects, 2)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.result.setPlaceholderText("Select a driver, choose a level and press 'What if'")
        bl.addWidget(self.result, 3)
        split.addWidget(bottom)
        self.layout_.addWidget(split, 1)
        self._overview: Dict[str, Any] = {}

    def refresh(self) -> None:
        self._overview = o = self.svc.driver_overview()
        self.table.fill([[d["name"], f"{d['level']:g}", f"x{d['uncertainty']:g}", len(d["effects"]),
                          money(d["driven_eal"]), money(d["swing_mean"]), money(d["swing_p99"]), d["indicator"] or ""]
                         for d in o["drivers"]], keys=[d["id"] for d in o["drivers"]])
        self.effects.fill([])

    def show_effects(self) -> None:
        key = self.table.selected_key()
        d = next((d for d in self._overview.get("drivers", []) if d["id"] == key), None)
        if d:
            self.effects.fill([[e["risk"], f"{e['frequency_sensitivity']:g}", f"{e['impact_sensitivity']:g}",
                                e["rationale"] or ""] for e in d["effects"]], keys=[e["id"] for e in d["effects"]])
            self.try_level.setValue(round(d["level"] * 0.8, 2))

    def what_if(self) -> None:
        key = self.table.selected_key()
        if not key:
            QMessageBox.information(self, "Drivers", "Select a driver first.")
            return
        w = guarded(self, lambda: self.svc.driver_what_if({key: self.try_level.value()}))
        if not w:
            return
        lv = next(iter(w["levels"].values()))
        lines = [f"{lv['name']}: level {lv['from']:g} -> {lv['to']:g}", ""]
        lines += [f"  {r['name']:<30}{money(r['before'])} -> {money(r['after'])}" for r in w["risks"]]
        if "before" in w:
            b, a = w["before"], w["after"]
            lines += ["", f"Expected loss {money(b['mean']).strip()} -> {money(a['mean']).strip()}",
                      f"P99           {money(b['p99']).strip()} -> {money(a['p99']).strip()}"]
            for ob, oa in zip(b["objectives"], a["objectives"]):
                if ob["breached"] != oa["breached"]:
                    lines.append(f"Objective '{oa['name']}': {'back within' if not oa['breached'] else 'now outside'}"
                                 " tolerance")
            for ab, aa in zip(b["appetite"], a["appetite"]):
                if ab["breached"] != aa["breached"]:
                    lines.append(f"Appetite '{aa['name']}': {'kept' if not aa['breached'] else 'exceeded'}")
        lines += ["", "Levels only (analytic); to keep it, edit the driver's level."]
        self.result.setPlainText("\n".join(lines))

    def add(self):
        dialog = DriverDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_driver(v.pop("name"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = DriverDialog(self.svc, self.svc.get_driver(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_driver(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the driver '{self.svc.get_driver(key).name}' and "
                                        "its effects?") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_driver(key)) is not None:
                self.changed()

    def add_effect(self):
        if not self.svc.list_drivers():
            QMessageBox.information(self, "Drivers", "Create a driver first.")
            return
        dialog = DriverEffectDialog(self.svc, driver_id=self.table.selected_key(), parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_driver_effect(v.pop("driver_id"), v.pop("risk_id"), **v)
            if guarded(self, create):
                self.changed()

    def edit_effect(self):
        key = self.effects.selected_key()
        if not key:
            return
        effect = next(e for e in self.svc.list_driver_effects() if e.id == key)
        dialog = DriverEffectDialog(self.svc, effect, parent=self)
        if dialog.exec():
            v = dialog.values()
            v.pop("driver_id"), v.pop("risk_id")
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_driver_effect(key, **v)):
                    self.changed()


class DecisionsPage(Page):
    """What each control is worth, and which planned controls to fund within a budget."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Decisions"))
        intro = QLabel("A control's value is the expected loss it removes from its risks, against its cost per year "
                       "(annual cost + implementation cost spread over its lifetime). Pays if it happens: how often its "
                       "risks must happen without it, at the least, for it to pay for itself. For a rare and large "
                       "event that is easier to judge than how likely it is. Give controls a cost and an effect in the control form.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        self.budget = QSpinBox()
        self.budget.setRange(0, 1_000_000_000)
        self.budget.setSingleStep(50_000)
        self.budget.setValue(400_000)
        self.budget.setGroupSeparatorShown(True)
        plan = QPushButton("Plan within budget")
        plan.clicked.connect(self.run_plan)
        implement = QPushButton("Implement selected")
        implement.setToolTip("Mark the planned control implemented and build its effect into its risks")
        implement.clicked.connect(self.implement)
        self.edit_buttons.append(implement)
        one = QPushButton("Before or after controls…")
        one.setToolTip("For risks with one estimate: say whether it is the loss before the controls or with them in "
                       "place, so that their effect is counted once")
        one.clicked.connect(self.one_estimate)
        self.edit_buttons.append(one)
        explain = QPushButton("Explain an estimate")
        explain.setToolTip("Say why a risk's estimate after controls stands although its controls contradict it")
        explain.clicked.connect(self.explain)
        self.edit_buttons.append(explain)
        self.contradicted: List[Dict[str, Any]] = []
        self.warning = QLabel("")
        role(self.warning, "warning")
        self.warning.setWordWrap(True)
        self.for_appetite = QCheckBox("Also for the appetite")
        self.for_appetite.setToolTip("When the controls that pay for themselves leave an appetite breached, spend the "
                                     "rest of the budget on what brings the risks closest to it, even at a net cost")
        bar.addWidget(QLabel("First-year budget"))
        bar.addWidget(self.budget)
        bar.addWidget(self.for_appetite)
        self.with_insurance = QCheckBox("Also insurance")
        self.with_insurance.setToolTip("The proposed policies can be chosen too. Savings and appetites are then net of "
                                       "insurance: a control does not save what the insurer would have paid")
        bar.addWidget(self.with_insurance)
        bar.addWidget(plan)
        bar.addStretch()
        needed = QPushButton("How often must it happen?")
        needed.setToolTip("How often an event must happen before a cost a year pays for itself, also for a risk that "
                          "nobody can say how likely is")
        needed.clicked.connect(lambda: NeededFrequencyDialog(self.svc, self).exec())
        bar.addWidget(needed)
        best = QPushButton("Best sets…")
        best.setToolTip("For each first-year cost, the set of planned controls that saves the most a year")
        best.clicked.connect(self.show_best_sets)
        bar.addWidget(best)
        bar.addWidget(one)
        bar.addWidget(explain)
        bar.addWidget(implement)
        self.layout_.addLayout(bar)
        self.layout_.addWidget(self.warning)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Control", "Status", "Loss removed /yr", "Cost /yr", "Net /yr", "Return",
                            "Pays if it happens", "Estimated", "P99 effect"], numeric=[2, 3, 4, 5, 6, 7, 8])
        split.addWidget(self.table)
        # insurance as the alternative to a control: what it recovers and takes off the tail, for its premium
        self.insurance = Table(["Insurance", "Status", "Recovers /yr", "Premium /yr", "Net /yr", "Loss ratio",
                                "P99 effect", "Cost per P99"], numeric=[2, 3, 4, 5, 6, 7])
        self.insurance.setToolTip("Cost per P99: what each krone off the total's P99 costs a year, net of what it "
                                  "saves or recovers on average")
        split.addWidget(self.insurance)
        self.plan = QPlainTextEdit()
        self.plan.setReadOnly(True)
        self.plan.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.plan.setPlaceholderText("Choose a budget and press 'Plan within budget'")
        split.addWidget(self.plan)
        self.layout_.addWidget(split, 1)

    def show_best_sets(self) -> None:
        from .dialogs import BestSetsDialog
        dialog = guarded(self, lambda: BestSetsDialog(self.svc, False, parent=self))
        if dialog:
            dialog.exec()

    def refresh(self) -> None:
        v = self.svc.control_values()
        rows, colors = [], {}
        for i, c in enumerate(v["controls"]):
            colors[(i, 4)] = "#bbf7d0" if c["net_benefit"] > 0 else "#fecaca"
            rows.append([c["name"], title(c["status"]), money(c["benefit"]), money(c["annualised_cost"]),
                         money(c["net_benefit"]), "" if c["rosi"] is None else f"{c['rosi']:+.0%}",
                         often(c["needed_frequency"]) if c["priced"] else "no price", often(c["frequency_without"]),
                         money(c.get("p99_without", 0) - c.get("p99_with", 0))])
        self.table.fill(rows, keys=[c["id"] for c in v["controls"]], colors=colors)
        self.contradicted = v["contradicted_residuals"]
        names = [r["risk"] for r in self.contradicted]
        uncounted = [r["risk"] for r in v["uncounted"]]
        said = [f"The implemented controls contradict the estimate after controls of {len(names)} risks, "
                f"and nobody has explained it. The figures rest on them: {', '.join(names[:5])}"] if names else []
        if uncounted:
            said.append(f"The effect of the controls is not in the figures of {len(uncounted)} risks, until you say whether "
                        f"their estimate is from before or after controls: {', '.join(uncounted[:5])}")
        said += effectiveness.warnings(self.svc.unproven_effects(totals=False))
        self.warning.setText("\n".join(tr(x) for x in said))
        self.warning.setVisible(bool(said))
        limited = [c["name"] for c in v["controls"] if c.get("limit_note")]
        bound = [c["name"] for c in v["controls"] if c.get("probability_note")]
        self.table.setToolTip("\n".join(x for x in (
            "Limited to what the estimate after controls removes: " + ", ".join(limited) if limited else "",
            "A lower bound, as a probability cannot exceed 100%: " + ", ".join(bound) if bound else "") if x))
        policies = (v.get("insurance") or {}).get("policies", [])
        self.insurance.setVisible(bool(policies))
        self.insurance.fill([[p["name"], title(p["status"]), money(p["expected_recovery"]), money(p["premium"]),
                              money(p["net_benefit"]),
                              "" if p["expected_loss_ratio"] is None else f"{p['expected_loss_ratio']:.0%}",
                              money(p["p99_reduction"]), per_p99(p["cost_per_p99_reduction"])] for p in policies],
                            keys=[p["id"] for p in policies])
        insured = [f"{c['name']} ({money(c['net_after_insurance']).strip()})" for c in v["controls"]
                   if c["net_benefit"] > 0 >= c["net_after_insurance"]]
        if insured and not self.plan.toPlainText():
            self.plan.setPlainText("These do not pay for themselves after the insurance in force (net a year): "
                                   + ", ".join(insured))
        missing = [f"{m['name']} ({tr('missing')} {', '.join(tr(x) for x in m['missing'])})" for m in v["not_quantified"]]
        if missing and not self.plan.toPlainText():
            self.plan.setPlaceholderText("Not quantified yet: " + "; ".join(missing))

    def run_plan(self) -> None:
        p = guarded(self, lambda: self.svc.investment_plan(float(self.budget.value()),
                                                           for_appetite=self.for_appetite.isChecked(),
                                                           include_insurance=self.with_insurance.isChecked()))
        if not p:
            return
        lines = [f"Budget {money(p['budget']).strip()}, used {money(p['spent']).strip()} (first-year cost)"]
        lines += [f"  + {s['name']:<40}{money(s['first_year_cost'])}   "
                  + tr(f"saves {money(s['net_benefit']).strip()}/yr net")
                  + "".join(f"   ({tr(x)})" for x in (
                      "for the appetite" if s.get("reason") == "appetite" else "",
                      f"pays for itself at {s['break_even']:.0%} of its effect" if s.get("break_even") else "",
                      f"replaces {', '.join(s['replaces'])}" if s.get("replaces") else "") if x)
                  for s in p["chosen"]] or ["  (nothing within the budget saves more than it costs)"]
        if "before" in p:
            b, a = p["before"], p["after"]
            lines += ["", f"Expected loss {money(b['mean']).strip()} -> {money(a['mean']).strip()}   "
                          f"P99 {money(b['p99']).strip()} -> {money(a['p99']).strip()}"]
            for ob, oa in zip(b["objectives"], a["objectives"]):
                if ob["breached"] != oa["breached"]:
                    lines.append(f"Objective '{oa['name']}': {'back within' if not oa['breached'] else 'now outside'}"
                                 " tolerance")
            for ab, aa in zip(b["appetite"], a["appetite"]):
                if ab["breached"] != aa["breached"]:
                    lines.append(f"Appetite '{aa['name']}': {'kept' if not aa['breached'] else 'exceeded'}")
        if p.get("half_effect"):
            h = p["half_effect"]
            lines += ["", f"If the controls do only half of what is stated: {money(h['net_benefit']).strip()} a year net, "
                          + ("within the appetite." if h["within_appetite"] else "outside the appetite.")]
            if h["no_longer_pays"]:
                lines += ["No longer paying for themselves then: " + ", ".join(h["no_longer_pays"])]
        if "within_appetite_after" in p:
            unsure = ", ".join(f"{a['name']} ({a['share_breached']:.0%})" for a in p["uncertain_after"])
            if not p["within_appetite_after"]:
                lines += ["", "Still outside after the plan: " + ", ".join(p["still_breached"])]
            elif not unsure:
                lines += ["", "Within the appetite after the plan."]
            if unsure:
                lines += ["", "Kept at the estimates after the plan, but uncertain (breached in this share of what they "
                              f"allow): {unsure}"]
            if a.get("p99_dependent") is not None:
                lines += [f"With the dependence between the risks: P99 {money(b['p99_dependent']).strip()} -> "
                          f"{money(a['p99_dependent']).strip()}"]
        if p.get("insurance"):
            i = p["insurance"]
            lines += ["", f"With the insurance in force (premium {money(i['premium']).strip()} a year): net expected "
                          f"loss {money(i['before']['net']['mean']).strip()} -> {money(i['after']['net']['mean']).strip()}"
                          f"   net P99 {money(i['before']['net']['p99']).strip()} -> "
                          f"{money(i['after']['net']['p99']).strip()}"]
            lines += [f"Alternative: {x['name']} for {money(x['premium']).strip()} a year takes "
                      f"{money(x['p99_reduction']).strip()} off the net P99" for x in i["alternatives"]]
        if p.get("appetite_budget") and not p["within_appetite_after"]:
            least = p["appetite_budget"]
            lines += [f"The least that keeps the appetite: {money(least['budget']).strip()} for "
                      f"{', '.join(least['names'])} ({money(least['net_benefit']).strip()} a year net)."]
        if p.get("over_budget_but_worth_it"):
            lines += [danish_amounts(p["over_budget_but_worth_it"])]
        if p["left_out"]:
            lines += ["", "Not funded:"] + [f"  - {c['name']}: {c['reason']}" for c in p["left_out"]]
        lines += ["", p["note"]]
        self.plan.setPlainText("\n".join(lines))

    def one_estimate(self) -> None:
        if not any(not r["said"] for r in self.svc.uncounted_controls()):
            QMessageBox.information(self, "Decisions", "Every implemented control with an effect is counted, or its risk's "
                                                       "estimate was made with it in place.")
        elif ask_one_estimate(self, self.svc):
            self.changed()

    def explain(self) -> None:
        rows = {f"{r['risk']} ({money(r['after_controls']).strip()} / {money(r['implied_by_controls']).strip()})": r
                for r in self.contradicted}
        if not rows:
            QMessageBox.information(self, "Decisions", "No estimate after controls is contradicted by the controls.")
            return
        choice, ok = QInputDialog.getItem(self, "Explain an estimate", "Risk (estimate / what the controls imply)",
                                          list(rows), 0, False)
        if not ok:
            return
        why, ok = QInputDialog.getMultiLineText(self, "Explain an estimate", rows[choice]["explanation"]
                                                + "\n\nWhy does the estimate stand?")
        if ok and guarded(self, lambda: self.svc.explain_residual(rows[choice]["risk_id"], why)):
            self.changed()

    def implement(self) -> None:
        key = self.table.selected_key()
        if not key:
            QMessageBox.information(self, "Decisions", "Select a planned control first.")
            return
        c = self.svc.get_control(key)
        owner = self.svc.status_kept_elsewhere()
        question = (f"{owner} says that '{c.name}' is implemented. Build its effect into the residual estimates of its "
                    "risks? Only if they do not include it already." if owner and c.implementation_status == "IMPLEMENTED"
                    else f"Mark '{c.name}' implemented and build its effect into the residual estimates of its risks?")
        if QMessageBox.question(self, "Implement", question) != QMessageBox.Yes:
            return
        if guarded(self, lambda: self.svc.implement_control(key)):
            self.changed()


def per_p99(value: Optional[float]) -> str:
    """What a krone off the total's P99 costs a year (empty when it does not lower the P99)."""
    return "" if value is None else f"{value:.3f}"


class InsurancePage(Page):
    """Insurance policies on the risks, and the total gross and net of them."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Insurance"))
        intro = QLabel("A policy in force transfers part of its risks' losses: of each event the loss above the "
                       "deductible up to the limit, and of a year at most the annual limit above the annual "
                       "deductible. Every analysis shows the total gross and net of it. A proposed policy is an "
                       "alternative to a control, compared on the Decisions page.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        self.info = QLabel("")
        role(self.info, "muted")
        self.info.setWordWrap(True)
        bar.addWidget(self.info, 1)
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Policy", "Status", "Insurer", "Risks", "Deductible", "Limit", "Annual deductible",
                            "Annual limit", "Premium /yr", "Recovers /yr", "P99 effect"],
                           numeric=[3, 4, 5, 6, 7, 8, 9, 10])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        split.addWidget(self.table)
        self.totals = Table(["Whole organisation", "Gross", "Net", "Net plus premium"], numeric=[1, 2, 3])
        split.addWidget(self.totals)
        self.layout_.addWidget(split, 1)

    def refresh(self) -> None:
        policies = self.svc.list_policies()
        values: Dict[str, Any] = {}
        self.info.setText("")
        if policies:
            try:
                values = self.svc.insurance_values()
            except (DomainError, ValueError) as e:
                self.info.setText(str(e))
        by_id = {x["id"]: x for x in values.get("policies", [])}
        risks = {r.id: r.name for r in self.svc.list_risks()}
        rows = []
        for p in policies:
            v = by_id.get(p.id, {})
            rows.append([p.name, title(p.status), p.insurer or "", len(p.risk_ids),
                         money(p.deductible) if p.deductible else "", money(p.limit) if p.limit is not None else "",
                         money(p.aggregate_deductible) if p.aggregate_deductible else "",
                         money(p.aggregate_limit) if p.aggregate_limit is not None else "",
                         money(p.premium), money(v.get("expected_recovery")), money(v.get("p99_reduction"))])
        self.table.fill(rows, keys=[p.id for p in policies])
        for row, p in enumerate(policies):
            item = self.table.item(row, 3)
            if item is not None:
                item.setToolTip("\n".join(risks.get(r, r) for r in p.risk_ids))
        if values:
            g, n, premium = values["gross"], values["net"], values["premium"]
            self.totals.fill([[label, money(g[k]), money(n[k]), money(n[k] + premium)]
                              for k, label in (("mean", "Expected annual loss"), ("p99", "Value at Risk (P99)"),
                                               ("tvar99", "Expected shortfall (TVaR 99)"))]
                             + [["Premium", "", "", money(premium)]])
            if not self.info.text():
                self.info.setText(values["note"])
        else:
            self.totals.fill([])

    def add(self):
        dialog = PolicyDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_policy(v.pop("name"), v.pop("risk_ids"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = PolicyDialog(self.svc, self.svc.get_policy(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_policy(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the policy '{self.svc.get_policy(key).name}'?"
                                        ) == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_policy(key)) is not None:
                self.changed()


ACCEPTANCE_STATUS = {"VALID": "Valid", "LOSS_HIGHER": "Loss has risen: decide again",
                     "TAIL_HIGHER": "The worst years are worse: decide again",
                     "EXPIRED": "Expired: decide again", "REPLACED": "Replaced by a later one", "WITHDRAWN": "Withdrawn"}
ACCEPTANCE_PARTY = {"INTERNAL": "Us", "CUSTOMER": "A customer", "REGULATOR": "A regulator"}


class AcceptancesPage(Page):
    """Who has accepted which risks, whether it still holds, and what someone must decide on."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Acceptances"))
        intro = QLabel("A risk is accepted when someone has decided to live with it. We, a customer and a regulator "
                       "accept apart: none stands for another. RiskMesh never accepts or renews anything itself, and "
                       "no figure depends on it.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        self.info = QLabel("")
        role(self.info, "muted")
        self.info.setWordWrap(True)
        bar.addWidget(self.info, 1)
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Withdraw", self.withdraw),
                           ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        self.table = Table(["Risk", "Status", "Accepted by", "Name", "Accepted on", "Recorded", "Valid until",
                            "Loss /yr then", "Loss /yr now", "Worst 1% then", "Worst 1% now", "Reference", "Scope"],
                           numeric=[7, 8, 9, 10])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.layout_.addWidget(self.table, 1)
        self.layout_.addWidget(QLabel("Risks to accept that nobody here has accepted (double-click to record it)"))
        self.missing = Table(["Risk", "Expected loss / year"], numeric=[1])
        self.missing.doubleClicked.connect(lambda *_: self.add(self.missing.selected_key()))
        self.layout_.addWidget(self.missing)

    def refresh(self) -> None:
        rows = self.svc.list_acceptances()
        reviews = self.svc.acceptance_reviews()
        self.table.fill([[a["risk"], tr(ACCEPTANCE_STATUS[a["status"]]),
                          a["customer"] or tr(ACCEPTANCE_PARTY[a["party"]]), a["accepted_by"], a["accepted_on"],
                          a["recorded_on"] or "", a["valid_until"] or "",
                          *(money(a[k]) if a[k] is not None else ""
                            for k in ("accepted_loss", "loss_now", "accepted_tail", "tail_now")),
                          a["reference"] or "", a["scope"] or ""]
                         for a in rows], keys=[a["id"] for a in rows])
        for i, a in enumerate(rows):
            item = self.table.item(i, 0)
            if item is not None:
                item.setToolTip(a["justification"])
        nobody = [r for r in reviews if r["problem"] == "NOT_ACCEPTED"]
        lost = {r.id: self.svc.risk_scores(r)["residual"]["expected_annual_loss"]
                for r in (self.svc.get_risk(x["risk_id"]) for x in nobody)}
        self.missing.fill([[r["risk"], money(lost[r["risk_id"]])] for r in nobody], keys=[r["risk_id"] for r in nobody])
        self.info.setText(f"{len(reviews)} to decide on" if reviews else "Nothing to decide on")

    def add(self, risk_id: Optional[str] = None):
        dialog = AcceptanceDialog(self.svc, parent=self, risk_id=risk_id or None)
        if dialog.exec():
            def create():
                v = {k: x for k, x in dialog.values().items() if x is not None}
                return self.svc.create_acceptance(v.pop("risk_id", ""), v.pop("justification"), **v)
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, create):
                    self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = AcceptanceDialog(self.svc, self.svc.get_acceptance(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_acceptance(key, **dialog.values())):
                    self.changed()

    def withdraw(self):
        key = self.table.selected_key()
        if not key or self.svc.get_acceptance(key).withdrawn_on:
            return
        reason, ok = QInputDialog.getText(self, "Withdraw the acceptance", "It is kept, but no longer holds from "
                                          "today.\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.update_acceptance(key, withdrawn_on=date.today().isoformat())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if not key:
            return
        reason, ok = QInputDialog.getText(self, "Delete", "Delete this acceptance? Only for one recorded by mistake; "
                                          "withdraw one that no longer holds.\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.delete_acceptance(key)) is not None:
                    self.changed()


DECISION_STATUS = {
    "DECIDE_AGAIN": "To be decided again", "SIGNAL_RED": "A signal has turned red",
    "LOSS_HIGHER": "Loss has risen", "TAIL_HIGHER": "The worst years are worse",
    "REVIEW_DUE": "To be looked at again", "OVERDUE": "Overdue: decide", "OPEN": "To be decided", "STANDS": "Stands",
    "REPLACED": "Replaced by a later one", "WITHDRAWN": "Withdrawn"}
SIGNAL = {"green": "green", "amber": "amber", "red": "red", "none": "no limits", "no data": "no data"}


class DecisionLogPage(Page):
    """What is to be decided and what was, on which assumptions, and what has changed since."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Decision log"))
        intro = QLabel("What was decided, between which options, by whom, why and on which assumptions. A decision is "
                       "marked when the figures it was based on have become worse, when an early signal turns red, or "
                       "when its date has come. To live with a risk is also an acceptance: record that on its own page.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        self.info = QLabel("")
        role(self.info, "muted")
        bar.addWidget(self.info, 1)
        self.buttons: Dict[str, QPushButton] = {}
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Decide", self.decide), ("Look back", self.review),
                           ("Decide again", self.again), ("Withdraw", self.withdraw), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.buttons[text] = b
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["To decide", "Status", "Chosen", "Decided by", "Decided on", "Look again on",
                            "Followed up by"])
        self.table.itemSelectionChanged.connect(self.show_chosen)
        self.table.doubleClicked.connect(lambda *_: self.edit())
        split.addWidget(self.table)
        self.detail = Table(["", "Then", "Now"])
        split.addWidget(self.detail)
        split.setSizes([320, 260])
        self.layout_.addWidget(split, 1)
        self.rows: Dict[str, Dict[str, Any]] = {}

    def refresh(self) -> None:
        rows = self.svc.list_decisions()
        self.rows = {d["id"]: d for d in rows}
        self.table.fill([[d["name"], tr(DECISION_STATUS[d["status"]]), d["chosen"] or "", d["decided_by"] or "",
                          d["decided_on"] or "", d["review_on"] or d["due_on"] or "", d["owner"] or ""] for d in rows],
                        keys=[d["id"] for d in rows])
        look = sum(d["status"] in LOOK for d in rows)
        self.info.setText(f"{look} to look at" if look else "Nothing to look at")
        if rows and not self.table.selected_key():
            self.table.selectRow(0)
        self.show_chosen()

    def show_chosen(self) -> None:
        d = self.rows.get(self.table.selected_key() or "")
        self.detail.fill(self._details(d) if d else [])

    @staticmethod
    def _details(d: Dict[str, Any]) -> List[List[str]]:
        """The decision's own words, and what has changed since it was taken."""
        out: List[List[str]] = []
        for c in d["compared"]:
            if "kri_id" in c:
                out.append([f"{tr('KRI')}: {c['item']}", *(tr(SIGNAL.get(c[k], c[k])) for k in ("signal_then",
                                                                                              "signal_now"))])
                continue
            for what, key in (("Expected loss a year", "loss"), ("Worst 1% of years", "tail")):
                then, now = c[f"{key}_then"], c[f"{key}_now"]
                out.append([f"{tr(what)}: {c['item']}", *("" if v is None else money(v) for v in (then, now))])
        for o in d["options"]:
            cost = "" if o["cost"] is None else f" ({money(o['cost'])} {tr('a year')})"
            out.append([f"{tr('Option')}: {o['name']}{cost}" + (f". {o['note']}" if o["note"] else ""), "", ""])
        for text, value in (("Why", d["reason"]), *(("Assumption", a) for a in d["assumptions"]),
                            ("What could go wrong", d["premortem"]), ("Reference", d["reference"]),
                            ("Replaces", d["replaces"]), ("Replaced by", d["replaced_by"]),
                            ("Description", d["description"])):
            if value:
                out.append([f"{tr(text)}: {value}", "", ""])
        for c in d["controls"]:
            out.append([f"{tr('Control')}: {c['name']}", "", tr(title(c["status"]))])
        for r in d["reviews"]:
            out.append([f"{tr('Looked back')} {r['on']}, {r['by']}: {r['note']}", "",
                        tr("It stands" if r["outcome"] == "STANDS" else "It must be decided again")])
        return out

    def _chosen(self, decided: Optional[bool] = None):
        """The chosen decision; with `decided`, only one that is (or is not) taken and holds, else a word about it."""
        key = self.table.selected_key()
        if not key:
            return None
        d = self.svc.get_decision(key)
        if decided is not None and (bool(d.decided_on) != decided or d.withdrawn_on
                                    or self.rows[key]["status"] == "REPLACED"):
            QMessageBox.information(self, "Decision log", "Choose a decision that has been taken and still holds."
                                    if decided else "Choose a decision that is still open.")
            return None
        return d

    def _run(self, dialog, action) -> None:
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: action(**dialog.values())):
                    self.changed()

    def add(self):
        self._run(DecisionDialog(self.svc, parent=self), self.svc.create_decision)

    def edit(self):
        d = self._chosen()
        if d:
            self._run(DecisionDialog(self.svc, d, parent=self), lambda **v: self.svc.update_decision(d.id, **v))

    def decide(self):
        d = self._chosen(decided=False)
        if d:
            self._run(DecideDialog(self.svc, d, parent=self), lambda **v: self.svc.decide_decision(d.id, **v))

    def review(self):
        d = self._chosen(decided=True)
        if d:
            self._run(DecisionReviewDialog(self.svc, self.rows[d.id], parent=self),
                      lambda **v: self.svc.review_decision(d.id, **v))

    def again(self):
        d = self._chosen(decided=True)
        if d:
            self._run(DecisionDialog(self.svc, parent=self, replaces=d), self.svc.create_decision)

    def withdraw(self):
        d = self._chosen()
        if not d or d.withdrawn_on:
            return
        reason, ok = QInputDialog.getText(self, "Withdraw the decision", "It is kept, but no longer holds from "
                                          "today.\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.update_decision(d.id, withdrawn_on=date.today().isoformat())):
                    self.changed()

    def delete(self):
        d = self._chosen()
        if not d:
            return
        reason, ok = QInputDialog.getText(self, "Delete", "Delete this decision? Only for one recorded by mistake; "
                                          "withdraw one that no longer holds.\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.delete_decision(d.id)) is not None:
                    self.changed()


DEPENDENCY_KIND = {
    "control": "Control", "supplier": "Supplier", "service": "Service", "customer": "Customer", "risk": "Risk",
    "objective": "Objective", "asset": "Asset", "finding": "Finding", "incident": "Incident",
    "assurance_report": "Assurance report", "threat": "Threat", "weakness": "Weakness",
    "threat_actor": "Threat actor", "driver": "Driver", "kri": "KRI", "risk_event": "Risk event",
    "risk_acceptance": "Acceptance", "insurance_policy": "Insurance policy", "decision": "Decision"}
DEPENDENCY_ATTENTION = {
    "TEST_FAILED": "Latest test failed", "TEST_PARTIAL": "Latest test passed in part",
    "NOT_IMPLEMENTED": "Not implemented", "SERIOUS_FINDING": "Open high or critical finding",
    "REPORT_OPINION": "Report without a clean opinion", "OPEN": "Open"}


class DependenciesPage(Page):
    """What an item touches and what stands behind it, with the way there; first, what is known to have failed."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.item_id: Optional[str] = None
        self.earlier: List[str] = []             # the items looked at before this one, for Back
        self.layout_.addWidget(heading("Dependencies"))
        intro = QLabel("Follows the links already registered between controls, risks, services, suppliers, customers "
                       "and findings. A link says that two items are connected, not that one causes the other, and "
                       "no figure depends on it.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        self.tabs = QTabWidget()
        self.layout_.addWidget(self.tabs, 1)
        self._build_failed()
        self._build_links()

    def _build_failed(self) -> None:
        tab = QWidget()
        box = QVBoxLayout(tab)
        box.addWidget(QLabel("Controls and suppliers known to have failed at something (double-click to follow one)"))
        self.failed = Table(["Item", "Kind", "Why", "Risks", "Services", "Customers", "Loss /yr of those risks"],
                            numeric=[3, 4, 5, 6])
        self.failed.doubleClicked.connect(self._follow_failed)
        box.addWidget(self.failed, 2)
        box.addWidget(QLabel("Risks that no implemented control reduces"))
        self.bare = Table(["Risk", "Expected loss / year"], numeric=[1])
        self.bare.doubleClicked.connect(self._follow_bare)
        box.addWidget(self.bare, 1)
        self.tabs.addTab(tab, "What failed")

    def _build_links(self) -> None:
        tab = QWidget()
        box = QVBoxLayout(tab)
        bar = QHBoxLayout()
        self.kind = QComboBox()
        for kind, text in DEPENDENCY_KIND.items():
            self.kind.addItem(tr(text), kind)
        self.kind.currentIndexChanged.connect(self._fill_items)
        self.choice = QComboBox()
        self.choice.setMinimumWidth(320)
        self.choice.activated.connect(self._chosen)
        self.back = QPushButton("Back")
        self.back.clicked.connect(self.go_back)
        self.direct = QCheckBox("Only direct links")
        self.direct.toggled.connect(self._show_item)
        bar.addWidget(self.kind)
        bar.addWidget(self.choice, 1)
        bar.addWidget(self.direct)
        bar.addWidget(self.back)
        box.addLayout(bar)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        role(self.state, "muted")
        box.addWidget(self.state)
        self.views = QTabWidget()
        box.addWidget(self.views, 1)
        lists = QWidget()
        inner = QVBoxLayout(lists)
        columns = ["Item", "Kind", "Steps", "State", "Loss /yr", "Linked through"]
        inner.addWidget(QLabel("What it touches (double-click to follow an item)"))
        self.affects = Table(columns, numeric=[2, 4])
        self.affects.doubleClicked.connect(self._follow_affects)
        inner.addWidget(self.affects, 1)
        inner.addWidget(QLabel("What stands behind it"))
        self.behind = Table(columns, numeric=[2, 4])
        self.behind.doubleClicked.connect(self._follow_behind)
        inner.addWidget(self.behind, 1)
        self.views.addTab(lists, "Lists")
        self.views.addTab(self._build_drawing(), "Drawing")
        self.tabs.addTab(tab, "Follow the links")

    def _build_drawing(self) -> QWidget:
        tab = QWidget()
        box = QVBoxLayout(tab)
        bar = QHBoxLayout()
        hint = QLabel("The chosen item is in the middle: what stands behind it to the left, what it touches to the "
                      "right, one column per step. Red: failed; orange: needs attention; dashed: covered by a "
                      "backup supplier. Double-click an item to follow it; Ctrl and the wheel zoom.")
        hint.setWordWrap(True)
        role(hint, "muted")
        bar.addWidget(hint, 1)
        whole = QPushButton("Whole drawing")
        bar.addWidget(whole)
        box.addLayout(bar)
        self.drawing = RelationView(DEPENDENCY_KIND, DEPENDENCY_ATTENTION)
        self.drawing.followed.connect(self.follow)
        whole.clicked.connect(self.drawing.fit)
        box.addWidget(self.drawing, 1)
        return tab

    @staticmethod
    def _why(codes: List[str]) -> str:
        return ", ".join(tr(DEPENDENCY_ATTENTION[c]) for c in codes)

    def refresh(self) -> None:
        found = self.svc.dependency_troubles()
        self.failed.fill([[t["name"], tr(DEPENDENCY_KIND[t["kind"]]), self._why(t["attention"]), t["risks"],
                           t["services"], t["customers"], money(t["expected_annual_loss"])]
                          for t in found["troubles"]], keys=[t["id"] for t in found["troubles"]])
        bare = found["risks_without_control"]
        self.bare.fill([[r["name"], money(r["expected_annual_loss"])] for r in bare], keys=[r["id"] for r in bare])
        self._fill_items()

    def _fill_items(self, *_: Any) -> None:
        """The items of the chosen kind; the one looked at stays chosen while it exists."""
        items = self.svc.dependency_items(self.kind.currentData())
        self.choice.blockSignals(True)
        self.choice.clear()
        for i in items:
            self.choice.addItem(i["name"], i["id"])
        at = self.choice.findData(self.item_id)
        self.choice.setCurrentIndex(max(0, at) if items else -1)
        self.choice.blockSignals(False)
        self.item_id = self.choice.currentData()
        self._show_item()

    def _chosen(self, *_: Any) -> None:
        if self.choice.currentData() != self.item_id:
            self._remember()
            self.item_id = self.choice.currentData()
            self._show_item()

    def _remember(self) -> None:
        if self.item_id:
            self.earlier.append(self.item_id)

    def follow(self, item_id: Optional[str], remember: bool = True) -> None:
        """Shows an item's links, whatever its kind."""
        kinds = {i["id"]: i["kind"] for i in self.svc.dependency_items()}
        if not item_id or item_id not in kinds:
            return
        if remember and item_id != self.item_id:
            self._remember()
        self.item_id = item_id
        self.kind.blockSignals(True)
        self.kind.setCurrentIndex(self.kind.findData(kinds[item_id]))
        self.kind.blockSignals(False)
        self._fill_items()
        self.tabs.setCurrentIndex(1)

    def go_back(self) -> None:
        there = {i["id"] for i in self.svc.dependency_items()}
        while self.earlier:
            item_id = self.earlier.pop()
            if item_id in there:                 # not deleted since
                self.follow(item_id, remember=False)
                break
        self.back.setEnabled(bool(self.earlier))

    def _follow_failed(self, *_: Any) -> None:
        self.follow(self.failed.selected_key())

    def _follow_bare(self, *_: Any) -> None:
        self.follow(self.bare.selected_key())

    def _follow_affects(self, *_: Any) -> None:
        self.follow(self.affects.selected_key())

    def _follow_behind(self, *_: Any) -> None:
        self.follow(self.behind.selected_key())

    def _show_item(self, *_: Any) -> None:
        self.back.setEnabled(bool(self.earlier))
        if not self.item_id:
            self.affects.fill([])
            self.behind.fill([])
            self.drawing.draw(None)
            self.state.setText("")
            return
        found = self.svc.dependencies(self.item_id, 1 if self.direct.isChecked() else None)
        self.state.setText(self._why(found["item"]["attention"]))
        for table, rows in ((self.affects, found["affects"]), (self.behind, found["behind"])):
            table.fill([self._row(r) for r in rows], keys=[r["id"] for r in rows])
        self.drawing.draw(found)

    def _row(self, r: Dict[str, Any]) -> List[Any]:
        state = [self._why(r["attention"])] if r["attention"] else []
        if r["backed_up"]:
            state.append(tr("Covered by a backup supplier"))
        way = "; ".join(f"{s['from']} {tr(s['words'])} {s['to']}" for s in r["path"])
        loss = r["expected_annual_loss"]
        return [r["name"], tr(DEPENDENCY_KIND[r["kind"]]), r["distance"], ", ".join(state),
                money(loss) if loss is not None else "", way]


class ObjectivesPage(Page):
    """What we must achieve, the risks that threaten it and the risk to each objective."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Objectives"))
        intro = QLabel("A risk threatens an objective when it is mapped to it, or when it can disrupt a service the "
                       "objective is delivered through (also through a supplier). The risk to an objective is the "
                       "annual loss of those risks together, with controls.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        self.check_info = QLabel("")
        role(self.check_info, "muted")
        self.check_info.setWordWrap(True)
        bar.addWidget(self.check_info, 1)
        self.full = DependenceBox(svc, self.refresh, purpose="reports")
        bar.addWidget(self.full)
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Objective", "Criticality", "Risks", "Expected loss", "P90", "P99", "Tolerance"],
                           numeric=[2, 3, 4, 5])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        bottom = QWidget()
        bl = QHBoxLayout(bottom)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        bl.addWidget(self.detail, 3)
        self.findings = Table(["Finding", "Objective", "Severity"])
        bl.addWidget(self.findings, 2)
        split.addWidget(bottom)
        self.layout_.addWidget(split, 1)
        self._overview: Dict[str, Any] = {}

    def refresh(self) -> None:
        self._overview = o = self.svc.objective_overview(full=self.full.isChecked())
        how = "Monte Carlo" if o.get("engine") == "monte_carlo" else "exact"
        self.check_info.setText(f"({how}{'. ' + o['note'] if o.get('note') else ''})" if o.get("engine") else "")
        rows, colors = [], {}
        for i, x in enumerate(o["objectives"]):
            f = x["figures"] or {}
            tol = f.get("tolerance")
            if tol:
                colors[(i, 6)] = "#fecaca" if tol["breached"] else "#bbf7d0"
            if x["criticality"] == "MISSION_CRITICAL":
                colors[(i, 1)] = "#fde68a"
            rows.append([x["name"], title(x["criticality"]), len(x["threats"]), money(f.get("mean")),
                         money(f.get("p90")), money(f.get("p99")),
                         "" if not tol else f"{tol['actual']:.1%} > {compact(tol['loss'])} (max {tol['probability']:.1%})"])
        self.table.fill(rows, keys=[x["id"] for x in o["objectives"]], colors=colors)
        self.findings.fill([[f["finding"], f["objective"], f["severity"]] for f in o["findings"]],
                           colors={(i, 2): SEVERITY_COLORS[f["severity"]] for i, f in enumerate(o["findings"])})
        unmapped = ", ".join(r["name"] for r in o["unmapped_risks"])
        self.detail.setPlainText(f"Risks that threaten no objective: {unmapped}" if unmapped else "")

    def show_detail(self) -> None:
        key = self.table.selected_key()
        x = next((x for x in self._overview.get("objectives", []) if x["id"] == key), None)
        if not x:
            return
        lines = [x["name"], f"KPI: {x['kpi'] or '-'}    target date: {x['target_date'] or '-'}", "", "Threatened by:"]
        lines += [f"  {t['name']:<32} {tr(t['via'])}" for t in x["threats"]] or ["  (no risks mapped)"]
        self.detail.setPlainText("\n".join(lines))

    def add(self):
        dialog = ObjectiveDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_objective(v.pop("name"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = ObjectiveDialog(self.svc, self.svc.get_objective(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_objective(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the objective '{self.svc.get_objective(key).name}'?"
                                        " Risks are unlinked from it.") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_objective(key)) is not None:
                self.changed()


class EvidencePage(Page):
    """Observed events and public benchmarks, and what they say about the estimates."""

    TABS = ("Calibration", "To review", "Observations", "Benchmarks")

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Data and calibration"))
        intro = QLabel("Observed events (with their level: group, unit or supplier) and public benchmarks check the "
                       "estimates. Nothing changes until you apply a suggestion. To review lists the risks whose "
                       "observed events disagree with their estimate. Import many rows at once through the "
                       "Excel workbook (sheets Observations and Benchmarks).")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItems(self.TABS)
        self.kind.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.kind)
        self.expert = QSpinBox()
        self.expert.setRange(1, 20)
        self.expert.setValue(2)
        self.expert.setSuffix(" years")
        self.expert.setToolTip("How much the current estimate counts, in years of data")
        self.expert.valueChanged.connect(self.refresh)
        bar.addWidget(QLabel("Estimate worth"))
        bar.addWidget(self.expert)
        bar.addStretch()
        self.apply_btn = QPushButton("Apply suggestion")
        self.apply_btn.clicked.connect(self.apply)
        self.edit_buttons.append(self.apply_btn)
        bar.addWidget(self.apply_btn)
        compare = QPushButton("Compare suppliers and units…")
        compare.setToolTip("How often something happens at each supplier or unit, sharing what is known of them all")
        compare.clicked.connect(self.show_comparison)
        bar.addWidget(compare)
        self.tail_btn = QPushButton("Apply with fitted tail")
        self.tail_btn.setToolTip("The loss becomes the calibrated lognormal below the threshold and the fitted "
                                 "generalised Pareto tail above it (needs 30 losses above the threshold, unless riskmesh.toml says otherwise)")
        self.tail_btn.clicked.connect(lambda: self.apply(tail=True))
        self.tail_btn.setEnabled(False)  # only for a risk with a fitted tail, and for editors (show_detail)
        bar.addWidget(self.tail_btn)
        self.review_btn = QPushButton("Review…")
        self.review_btn.setToolTip("The calibrated value and its interval, and the decision: apply it or keep the "
                                   "estimate, with a reason")
        self.review_btn.clicked.connect(self.review)
        bar.addWidget(self.review_btn)
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)  # the main action, in the accent colour
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Name"])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        split.addWidget(self.detail)
        self.layout_.addWidget(split, 1)

    def show_comparison(self) -> None:
        from .dialogs import CompareRatesDialog
        dialog = guarded(self, lambda: CompareRatesDialog(self.svc, "supplier", parent=self))
        if dialog:
            dialog.exec()

    def _tab(self) -> str:
        # by position: the shown text is translated
        return self.TABS[max(self.kind.currentIndex(), 0)]

    def refresh(self) -> None:
        tab = self._tab()
        self.apply_btn.setVisible(tab == "Calibration")
        self.tail_btn.setVisible(tab == "Calibration")
        self.tail_btn.setEnabled(False)
        self.review_btn.setVisible(tab in ("Calibration", "To review"))
        units = unit_names(self.svc)
        sups = {s.id: s.name for s in self.svc.list_suppliers()}
        risks = {r.id: r.name for r in self.svc.list_risks()}
        if tab == "To review":
            from .calibration import status_text
            checks = self.svc.calibration_reviews(float(self.expert.value()), include_kept=True)
            headers = ["Risk", "Status", "Events", "Years", "Estimate /yr", "Calibrated /yr", "90% interval",
                       "Decided"]
            rows = [[r["risk"], status_text(r), r["events"], f"{r['years']:.1f}", f"{r['current_rate']:.3f}",
                     f"{r['calibrated_rate']:.3f}", f"{r['interval'][0]:.3f} – {r['interval'][1]:.3f}",
                     (r["review"] or {}).get("date", "") if not r["needs_review"] else ""] for r in checks]
            keys, numeric = [r["risk_id"] for r in checks], [2, 3, 4, 5]
            colors = {(i, 1): "#fecaca" if r["needs_review"] else "#f1f5f9" for i, r in enumerate(checks)}
        elif tab == "Calibration":
            rows_ = self.svc.calibration_overview(float(self.expert.value()))
            headers = ["Risk", "Events", "Years", "Benchmarks", "Estimate /yr", "Data /yr", "Suggested /yr", "Change",
                       "Loss median"]
            pct = lambda v: "" if v is None else f"{v:+.0%}"
            rows = [[r["name"], r["events"], f"{r['years']:.1f}", r["benchmarks"], f"{r['current_rate']:.3f}",
                     "" if r["observed_rate"] is None else f"{r['observed_rate']:.3f}", f"{r['calibrated_rate']:.3f}",
                     pct(r["rate_change"]), pct(r["impact_change"])] for r in rows_]
            keys, numeric = [r["id"] for r in rows_], [1, 2, 3, 4, 5, 6]
            colors = {(i, 7): "#fecaca" if (r["rate_change"] or 0) > 0.25 else "#bbf7d0" if (r["rate_change"] or 0) < -0.25
                      else "#f1f5f9" for i, r in enumerate(rows_)}
        elif tab == "Observations":
            obs = self.svc.list_observations()
            headers = ["Date", "Category", "Count", "Loss", "Level", "Risk", "Source"]
            rows = [[o.date, o.category, o.count, money(o.loss) if o.loss is not None else "",
                     f"{tr('supplier')} {sups.get(o.supplier_id, '?')}" if o.supplier_id else
                     f"{tr('unit')} {units.get(o.business_unit_id, '?')}" if o.business_unit_id else "group",
                     risks.get(o.risk_id, "") if o.risk_id else "", o.source or ""] for o in obs]
            keys, numeric, colors = [o.id for o in obs], [2, 3], {}
        else:
            bms = self.svc.list_benchmarks()
            headers = ["Benchmark", "Category", "Events /yr", "Loss P10", "Loss P90", "Weight", "Year", "Source"]
            rows = [[b.name, b.category, "" if b.events_per_year is None else f"{b.events_per_year:g}",
                     money(b.loss_p10) if b.loss_p10 else "", money(b.loss_p90) if b.loss_p90 else "",
                     f"{b.weight:g}", b.year or "", b.source or ""] for b in bms]
            keys, numeric, colors = [b.id for b in bms], [2, 3, 4, 5], {}
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.numeric = set(numeric)
        self.table.fill(rows, keys=keys, colors=colors)
        self.detail.clear()

    def show_detail(self) -> None:
        key = self.table.selected_key()
        if key and self._tab() == "To review":
            check = self.svc.calibration_check(key, float(self.expert.value()))
            from .calibration import REASONS, STATUS
            lines = [check["risk"], STATUS[check["status"]], *[REASONS.get(r["kind"], r["text"])
                                                               for r in check["reasons"]]]
            if check["review"]:
                rv = check["review"]
                lines.append(f"Last decision: {rv.get('decision')} {rv.get('date')} – {rv.get('reason') or '-'}")
            self.detail.setPlainText("\n".join(lines))
            return
        if not key or self._tab() != "Calibration":
            return
        c = self.svc.calibrate_risk(key, float(self.expert.value()))
        f = c["frequency"]
        lines = [f"{c['risk']['name']} - evidence categories: {', '.join(c['risk']['evidence_categories']) or '-'}",
                 f"Data since {c['since'] or '-'} ({c['years']:g} years): {f['events']} events; "
                 f"{len(c['benchmarks'])} benchmarks",
                 f"{c['frequency_field']}: {f['current_rate']:.3f}/year -> {f['calibrated_rate']:.3f}/year "
                 f"(90% {f['interval'][0]:.3f}-{f['interval'][1]:.3f})"]
        if c["impact"]:
            i = c["impact"]
            lines.append(f"{c['impact_field']}: P10-P90 {money(i['current']['p10']).strip()} - "
                         f"{money(i['current']['p90']).strip()} -> {money(i['suggested']['p10']).strip()} - "
                         f"{money(i['suggested']['p90']).strip()} ({i['observed']['count']} observed losses)")
        else:
            lines.append(c["impact_note"])
        if c["prior_note"]:
            lines.append(c["prior_note"])
        if c.get("pooled_note"):
            lines.append(c["pooled_note"])
        lines += [n for n in (c.get("left_out_note"), *((c.get("outage") or {}).get(k) for k in
                                                       ("share_note", "pooled_note"))) if n]
        lines += tail_fit_lines(c["tail"])
        self.tail_btn.setEnabled(bool(c["tail"].get("suggested")) and self.can_edit)
        lines += [""] + [f"  {o['date']}  {o['category']:<18} x{o['count']:<4} {money(o['loss']) if o['loss'] else '':>14}"
                         f"  {tr(o['level'])}" for o in c["observations"]]
        lines += [f"  benchmark  {b['name']} (weight {b['weight']:g})" for b in c["benchmarks"]]
        self.detail.setPlainText("\n".join(lines))

    def apply(self, tail: bool = False) -> None:
        key = self.table.selected_key()
        if not key or self._tab() != "Calibration":
            QMessageBox.information(self, "Calibration", "Select a risk in the Calibration list first.")
            return
        name = self.svc.get_risk(key).name
        what = "the suggestion with the fitted tail of the loss" if tail else "the suggestion"
        if QMessageBox.question(self, "Apply suggestion", f"Replace the estimate of '{name}' with {what}?\n\n"
                                "It is recorded in the audit log with the data it is based on.") != QMessageBox.Yes:
            return
        if guarded(self, lambda: self.svc.apply_calibration(key, expert_years=float(self.expert.value()), tail=tail)):
            self.changed()

    def review(self) -> None:
        key = self.table.selected_key()
        if not key or self._tab() not in ("Calibration", "To review"):
            QMessageBox.information(self, "Calibration", "Select a risk in the Calibration or To review list first.")
            return
        from .calibration import CalibrationReviewDialog
        dialog = CalibrationReviewDialog(self.svc, key, self.can_edit, float(self.expert.value()), parent=self)
        if dialog.exec():
            self.changed()

    def _ops(self):
        if self._tab() == "Observations":
            return (ObservationDialog, self.svc.get_observation, self.svc.update_observation,
                    self.svc.delete_observation,
                    lambda v: self.svc.create_observation(v.pop("date"), v.pop("category"), **v))
        return (BenchmarkDialog, self.svc.get_benchmark, self.svc.update_benchmark, self.svc.delete_benchmark,
                lambda v: self.svc.create_benchmark(v.pop("name"), v.pop("category"), **v))

    def add(self):
        if self._tab() in ("Calibration", "To review"):
            self.kind.setCurrentIndex(self.TABS.index("Observations"))
        dialog_cls, _, _, _, create = self._ops()
        dialog = dialog_cls(self.svc, parent=self)
        if dialog.exec() and guarded(self, lambda: create(dialog.values())):
            self.changed()

    def edit(self):
        key = self.table.selected_key()
        if key and self._tab() == "To review":
            self.review()
            return
        if not key or self._tab() == "Calibration":
            return
        dialog_cls, get, update, _, _ = self._ops()
        dialog = dialog_cls(self.svc, get(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: update(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if not key or self._tab() in ("Calibration", "To review"):
            return
        _, _, _, remove, _ = self._ops()
        if QMessageBox.question(self, "Delete", "Delete the selected row?") == QMessageBox.Yes:
            if guarded(self, lambda: remove(key)) is not None:
                self.changed()


def tail_fit_lines(t: Dict[str, Any]) -> list:
    """The GPD fitted to the largest observed losses (domain/calibration.fit_tail), as lines of text."""
    if t["status"] != "fitted":
        return [f"Loss tail: not fitted ({t['count']} observed losses; at least {t['min_losses']} are needed)"]
    interval = (f" (90% {t['xi_interval'][0]:.2f} to {t['xi_interval'][1]:.2f})" if t["xi_interval"] else "")
    lines = [f"Loss tail: GPD over {money(t['threshold']).strip()} fitted to the largest {t['exceedances']} of "
             f"{t['count']} losses: xi {t['xi']:.2f}{interval}"]
    for q in ("p99", "p99.9"):
        fitted, current = t["gpd"].get(q), (t["current"] or {}).get(q)
        lines.append(f"  {q.upper()} per event: fitted {money(fitted).strip() if fitted is not None else '-'}"
                     + (f", current estimate {money(current).strip()}" if current is not None else ""))
    u = t["tail_uncertainty"]
    lines.append(f"  P99 per event, 90% interval: {money(u['p99_low']).strip()} to {money(u['p99_high']).strip()}"
                 if u["p99_high"] is not None else
                 f"  P99 per event, 90% interval: from {money(u['p99_low']).strip()}, with no upper end")
    if t["verdict"]:
        lines.append("  The losses are too few to tell the observed tail from the current estimate."
                     if t["verdict"] == "undecided" else
                     "  The observed tail is similar to the current estimate." if t["verdict"] == "similar" else
                     f"  The observed tail is {t['verdict']} than the current estimate.")
    lines += [f"  Warning: {w}" for w in t["warnings"]]
    return lines


class RiskEventsPage(Page):
    """The register of what happened on the risks: incidents, near misses and audit findings."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Risk events"))
        intro = QLabel("What happened on each risk: incidents with their loss, near misses and audit findings. The "
                       "incidents are tested against the forecasts of closed periods (Forecast checks).")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        self.cards = {k: Card(k) for k in ("Open", "Incidents, last 12 months", "Loss, last 12 months",
                                           "Near misses, last 12 months")}
        row = QHBoxLayout()
        for c in self.cards.values():
            row.addWidget(c)
        self.layout_.addLayout(row)
        bar = QHBoxLayout()
        self.type_filter = QComboBox()
        self.type_filter.addItem("All types", None)
        for t in RISK_EVENT_TYPES:
            self.type_filter.addItem(title(t), t)
        self.status_filter = QComboBox()
        self.status_filter.addItem("Open and closed", None)
        self.status_filter.addItem("Not closed", "open")
        self.risk_filter = QComboBox()
        for combo in (self.type_filter, self.status_filter, self.risk_filter):
            combo.currentIndexChanged.connect(self.fill)
            bar.addWidget(combo)
        bar.addStretch()
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Date", "Event", "Risk", "Type", "Status", "Loss"], numeric=[5])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("Select an event to see its description")
        split.addWidget(self.detail)
        split.setSizes([500, 160])
        self.layout_.addWidget(split, 1)
        self._events: List[Any] = []
        self._names: Dict[str, str] = {}

    def refresh(self) -> None:
        from datetime import date, timedelta
        risks = sorted(self.svc.list_risks(), key=lambda r: r.name)
        self._names = {r.id: r.name for r in risks}
        chosen = self.risk_filter.currentData()
        self.risk_filter.blockSignals(True)
        self.risk_filter.clear()
        self.risk_filter.addItem("All risks", None)
        for r in risks:
            self.risk_filter.addItem(r.name, r.id)
        self.risk_filter.setCurrentIndex(max(0, self.risk_filter.findData(chosen)))
        self.risk_filter.blockSignals(False)
        self._events = self.svc.list_risk_events()
        since = (date.today() - timedelta(days=365)).isoformat()
        recent = [e for e in self._events if e.date[:10] >= since]
        incidents = [e for e in recent if e.event_type == "INCIDENT"]
        self.cards["Open"].set(str(sum(1 for e in self._events if e.status != "CLOSED")))
        self.cards["Incidents, last 12 months"].set(str(len(incidents)))
        unknown = sum(1 for e in incidents if e.financial_impact is None)
        self.cards["Loss, last 12 months"].set(money(sum(e.financial_impact or 0 for e in incidents)).strip(),
                                               f"{unknown} without an amount" if unknown else "")
        self.cards["Near misses, last 12 months"].set(str(sum(1 for e in recent if e.event_type == "NEAR_MISS")))
        self.fill()

    def fill(self) -> None:
        kind, status, risk = (self.type_filter.currentData(), self.status_filter.currentData(),
                              self.risk_filter.currentData())
        shown = [e for e in self._events if (kind is None or e.event_type == kind)
                 and (status is None or e.status != "CLOSED") and (risk is None or e.risk_id == risk)]
        rows, colors = [], {}
        for n, e in enumerate(shown):
            rows.append([e.date, e.name, self._names.get(e.risk_id, e.risk_id), title(e.event_type), title(e.status),
                         money(e.financial_impact) if e.financial_impact is not None else ""])
            if e.event_type == "INCIDENT":
                colors[(n, 3)] = "#fecaca"
            elif e.event_type == "NEAR_MISS":
                colors[(n, 3)] = "#fef08a"
        self.table.fill(rows, keys=[e.id for e in shown], colors=colors)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)  # the event's name gets the spare width
        self.detail.clear()

    def show_detail(self) -> None:
        key = self.table.selected_key()
        e = next((e for e in self._events if e.id == key), None)
        if e is None:
            return
        lines = [f"{e.name} ({title(e.event_type).lower()}, {e.date}) on {self._names.get(e.risk_id, e.risk_id)}"]
        if e.financial_impact is not None:
            lines.append(f"Loss: {money(e.financial_impact).strip()}")
        if e.impact_description:
            lines.append(f"Consequence: {e.impact_description}")
        if e.description:
            lines += ["", e.description]
        self.detail.setPlainText("\n".join(lines))

    def add(self):
        if not self.svc.list_risks():
            QMessageBox.information(self, "Risk events", "Create a risk first.")
            return
        dialog = RiskEventDialog(self.svc, risk_id=self.risk_filter.currentData(), parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_risk_event(v.pop("risk_id"), v.pop("name"), v.pop("date"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = RiskEventDialog(self.svc, self.svc.get_risk_event(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_risk_event(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the risk event '{self.svc.get_risk_event(key).name}'?"
                                        ) == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_risk_event(key)) is not None:
                self.changed()


class ScenariosPage(Page):
    """What if the world turns: every scenario next to today, and what one does in detail."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Scenarios"))
        intro = QLabel("A scenario puts drivers at other levels, hits chosen risks harder and can add an outage of a "
                       "supplier or service. Each is compared with today on the total, the appetite and the "
                       "objectives (analytic engine). Nothing changes in the register.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        for text, slot in (("New scenario", self.add), ("Edit", self.edit), ("Copy", self.copy),
                           ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        bar.addStretch()
        self.layout_.addLayout(bar)
        self.today = QLabel()
        self.today.setWordWrap(True)
        self.layout_.addWidget(self.today)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Scenario", "Likelihood", "Expected loss", "P90", "P99", "Outage", "Now outside",
                            "Back within"], numeric=[2, 3, 4, 5])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        bottom = QWidget()
        bl = QHBoxLayout(bottom)
        self.risks = Table(["Risk", "Today", "In the scenario"], numeric=[1, 2])
        bl.addWidget(self.risks, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.detail.setPlaceholderText("Select a scenario to see what it does")
        bl.addWidget(self.detail, 3)
        split.addWidget(bottom)
        self.layout_.addWidget(split, 1)

    def refresh(self) -> None:
        o = guarded(self, self.svc.scenario_overview) or {"today": None, "scenarios": []}
        t = o["today"]
        self.today.setText(f"Today: expected loss {money(t['mean']).strip()}, P90 {money(t['p90']).strip()}, "
                           f"P99 {money(t['p99']).strip()}." if t else
                           "No scenarios yet. A scenario is a 'what if': press New scenario.")
        rows, colors = [], {}
        for i, s in enumerate(o["scenarios"]):
            rows.append([s["name"], s["likelihood"] or "", money(s["mean"]), money(s["p90"]), money(s["p99"]),
                         money(s["outage_cost"]) if s["outage_cost"] else "", ", ".join(s["newly_breached"]),
                         ", ".join(s["resolved"])])
            if s["newly_breached"]:
                colors[(i, 6)] = "#fecaca"
            if s["resolved"]:
                colors[(i, 7)] = "#bbf7d0"
        self.table.fill(rows, keys=[s["id"] for s in o["scenarios"]], colors=colors)
        self.risks.fill([])
        self.detail.clear()

    def show_detail(self) -> None:
        key = self.table.selected_key()
        if not key:
            return
        r = guarded(self, lambda: self.svc.evaluate_scenario(key))
        if not r:
            return
        self.risks.fill([[x["name"], money(x["before"]), money(x["after"])] for x in r["risks"]])
        b, a = r["before"], r["after"]
        sc = r["scenario"]
        lines = [sc["name"]]
        if sc.get("description"):
            lines.append(sc["description"])
        lines.append("")
        for d in r["drivers"]:
            lines.append(f"Driver {d['name']}: level {d['from']:g} -> {d['to']:g}")
        if r["outage"]:
            o = r["outage"]
            lines.append(f"Outage of {o['source']} for {o['hours']:g} hours: {money(o['cost']).strip()} "
                         f"(own cost {money(o['own_cost']).strip()}, penalties {money(o['penalties']).strip()})")
            if o["notify_within"]:
                lines.append("  ""To be told, from when we find out: "
                             + ", ".join(tr(f"{x['customer']} within {x['hours']:g} hours") for x in o["notify_within"]))
        lines += ["", f"{'':<16}{tr('Today'):>20}{tr('Scenario'):>20}"]
        for label, k in (("Expected loss", "mean"), ("P90", "p90"), ("P99", "p99")):
            lines.append(f"{tr(label):<16}{money(b[k]).strip():>20}{money(a[k]).strip():>20}")
        changes = []
        for x, y in zip(b["objectives"] + b["appetite"], a["objectives"] + a["appetite"]):
            if x["breached"] != y["breached"]:
                changes.append(f"  {y['name']}: {'now outside' if y['breached'] else 'back within'}")
        if changes:
            lines += ["", "Appetite and objectives:"] + changes
        if r["missing"]:
            lines += ["", "No longer in the register, so left out: " + ", ".join(r["missing"])]
        lines += ["", r["note"]]
        self.detail.setPlainText("\n".join(lines))

    def _save(self, dialog: ScenarioDialog, key: Optional[str] = None) -> None:
        def save():
            v = dialog.values()
            if key:
                return self.svc.update_scenario(key, **v)
            return self.svc.create_scenario(v.pop("name"), **v)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, save):
                    self.changed()

    def add(self):
        self._save(ScenarioDialog(self.svc, parent=self))

    def edit(self):
        key = self.table.selected_key()
        if key:
            self._save(ScenarioDialog(self.svc, self.svc.get_scenario(key), parent=self), key)

    def copy(self):
        key = self.table.selected_key()
        if not key:
            QMessageBox.information(self, "Scenarios", "Select a scenario to copy first.")
            return
        dialog = ScenarioDialog(self.svc, self.svc.get_scenario(key), parent=self)
        dialog.setWindowTitle("New scenario (copy)")
        dialog.editing = False
        dialog.name.setText(dialog.name.text() + " (copy)")
        self._save(dialog)

    def delete(self):
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the scenario '{self.svc.get_scenario(key).name}'?"
                                        ) == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_scenario(key)) is not None:
                self.changed()


KRI_STATUS_COLORS = {"green": "#bbf7d0", "amber": "#fde68a", "red": "#fecaca"}
FINDING_COLORS = {"CRITICAL": "#fecaca", "HIGH": "#fed7aa", "MEDIUM": "#fef08a", "LOW": "#e5e7eb", "INFO": "#e5e7eb"}


def _kri_value(value: Optional[float], unit: Optional[str]) -> str:
    if value is None:
        return "–"
    text = f"{round(value, 1):g}"
    if unit == "%":
        return f"{text}%"
    return f"{text} {unit}" if unit and unit != "count" else text


class KrisPage(Page):
    """Key risk indicators: their value now against the thresholds, the trend, and the driver levels they suggest."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("KRIs"))
        intro = QLabel("Key risk indicators, measured from the vulnerability scans and the findings, or by hand. "
                       "Each has a green and a red threshold and a trend over 12 months. A KRI linked to a driver "
                       "suggests the driver's level, which can be applied here.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        self.cards = {k: Card(k) for k in ("Red", "Amber", "Green", "Driver suggestions")}
        row = QHBoxLayout()
        for c in self.cards.values():
            row.addWidget(c)
        self.layout_.addLayout(row)
        bar = QHBoxLayout()
        bar.addStretch()
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete),
                           ("Apply driver level", self.apply_driver)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        exploited = QPushButton("Exploited vulnerabilities…")
        exploited.setToolTip("Open vulnerabilities in CISA's catalogue of known exploited ones, or likely to be "
                             "exploited by FIRST's EPSS scores (uploaded as reference data)")
        exploited.clicked.connect(self.show_exploitable)
        bar.insertWidget(0, exploited)
        outlook = QPushButton("Trend and forecast…")
        outlook.setToolTip("Where a KRI may be in some months, how sure that is, and whether incidents follow it")
        outlook.clicked.connect(self.show_outlook)
        bar.insertWidget(0, outlook)
        closing = QPushButton("Time to close…")
        closing.setToolTip("How large a share is closed within 14, 30 and 90 days, with those still open counted")
        closing.clicked.connect(self.show_time_to_close)
        bar.insertWidget(0, closing)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["KRI", "Measures", "Value", "Change", "Green", "Red", "Status", "Driver"],
                           numeric=[2, 3, 4, 5])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        bottom = QWidget()
        bottom_l = QHBoxLayout(bottom)
        bottom_l.setContentsMargins(0, 0, 0, 0)
        self.chart = QChartView()
        self.chart.setRenderHint(QPainter.Antialiasing)
        self.chart.setMinimumHeight(220)
        bottom_l.addWidget(self.chart, 3)
        readings = QWidget()
        readings_l = QVBoxLayout(readings)
        readings_l.setContentsMargins(0, 0, 0, 0)
        self.readings_label = QLabel("Select a KRI to see its trend")
        self.readings_label.setWordWrap(True)
        readings_l.addWidget(self.readings_label)
        self.readings = Table(["Date", "Value", "Note"], numeric=[1])
        self.readings.doubleClicked.connect(lambda *_: self.edit_reading())
        readings_l.addWidget(self.readings, 1)
        reading_bar = QHBoxLayout()
        self.reading_buttons = []
        for text, slot in (("New reading", self.add_reading), ("Edit reading", self.edit_reading),
                           ("Delete reading", self.delete_reading)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            self.reading_buttons.append(b)
            reading_bar.addWidget(b)
        readings_l.addLayout(reading_bar)
        bottom_l.addWidget(readings, 2)
        split.addWidget(bottom)
        split.setSizes([360, 260])
        self.layout_.addWidget(split, 1)
        self._overview: Dict[str, Any] = {"kris": [], "driver_suggestions": []}

    def _row(self, key: Optional[str]) -> Optional[Dict[str, Any]]:
        return next((x for x in self._overview["kris"] if x["id"] == key), None)

    def show_time_to_close(self) -> None:
        from .dialogs import TimeToCloseDialog
        dialog = guarded(self, lambda: TimeToCloseDialog(self.svc, "vulnerabilities", parent=self))
        if dialog:
            dialog.exec()

    def show_outlook(self) -> None:
        from .dialogs import KriOutlookDialog
        dialog = guarded(self, lambda: KriOutlookDialog(self.svc, self.table.selected_key(), parent=self))
        if dialog:
            dialog.exec()

    def show_exploitable(self) -> None:
        from .dialogs import ExploitableDialog
        dialog = guarded(self, lambda: ExploitableDialog(self.svc, parent=self))
        if dialog:
            dialog.exec()

    def refresh(self) -> None:
        chosen = self.table.selected_key()
        self._overview = self.svc.kri_overview(months=12)
        kris = self._overview["kris"]
        for name, status in (("Red", "red"), ("Amber", "amber"), ("Green", "green")):
            self.cards[name].set(str(sum(1 for x in kris if x["status"] == status)))
        self.cards["Driver suggestions"].set(str(len(self._overview["driver_suggestions"])))
        rows, colors = [], {}
        for n, x in enumerate(kris):
            change = "" if x["change"] is None else f"{x['change']:+.1f}"
            driver = ""
            if x["driver"]:
                d = x["driver"]
                driver = d["name"] if d["suggested"] is None else \
                    f"{d['name']}: {d['level']:g} -> {d['suggested']:g}"
            rows.append([x["name"], x["label"], _kri_value(x["value"], x["unit"]), change,
                         _kri_value(x["green"], x["unit"]) if x["green"] is not None else "",
                         _kri_value(x["red"], x["unit"]) if x["red"] is not None else "",
                         title(x["status"]), driver])
            if x["status"] in KRI_STATUS_COLORS:
                colors[(n, 6)] = KRI_STATUS_COLORS[x["status"]]
        self.table.fill(rows, keys=[x["id"] for x in kris], colors=colors)
        if chosen:
            for i in range(self.table.rowCount()):
                if self.table.item(i, 0).data(Qt.UserRole) == chosen:
                    self.table.selectRow(i)
                    break
        self.show_detail()

    def show_detail(self) -> None:
        x = self._row(self.table.selected_key())
        manual = bool(x and x["metric"] == "manual")
        for b in self.reading_buttons:
            b.setEnabled(manual and self.can_edit)
        if x is None:
            self.readings_label.setText("Select a KRI to see its trend")
            self.readings.fill([])
            self.chart.setChart(QChart())
            return
        if manual:
            self.readings_label.setText(f"<b>Readings</b> of {html.escape(x['name'])}")
            readings = self.svc.list_kri_readings(x["id"])
            self.readings.fill([[r.date, _kri_value(r.value, x["unit"]), r.note or ""] for r in reversed(readings)],
                               keys=[r.id for r in reversed(readings)])
        else:
            self.readings_label.setText(f"<b>{html.escape(tr(x['why']))}</b>" if x["why"] else
                                        f"{html.escape(x['label'])}: computed from the data, so it has no readings.")
            self.readings.fill([])
        self._draw_trend(x)

    def _draw_trend(self, x: Dict[str, Any]) -> None:
        from PySide6.QtCharts import QDateTimeAxis
        from PySide6.QtCore import QDate, QDateTime, QTime
        chart = QChart()
        chart.setTitle(f"{x['name']}, month by month")
        chart.legend().setVisible(False)
        x_axis = QDateTimeAxis()
        x_axis.setFormat("MMM yy")
        y_axis = QValueAxis()
        chart.addAxis(x_axis, Qt.AlignBottom)
        chart.addAxis(y_axis, Qt.AlignLeft)

        def ms(day: str) -> float:
            return float(QDateTime(QDate.fromString(day, "yyyy-MM-dd"), QTime(0, 0)).toMSecsSinceEpoch())
        points = [(ms(p["date"]), p["value"]) for p in x["trend"] if p["value"] is not None]
        values = [v for _, v in points] + [v for v in (x["green"], x["red"]) if v is not None]
        if x["trend"]:
            x_axis.setRange(QDateTime.fromMSecsSinceEpoch(int(ms(x["trend"][0]["date"]))),
                            QDateTime.fromMSecsSinceEpoch(int(ms(x["trend"][-1]["date"]))))
        if values:
            lo, hi = min(values + [0.0]), max(values)
            y_axis.setRange(lo, hi + (hi - lo) * 0.1 or 1.0)
        series = QLineSeries()
        series.setPen(QPen(QColor(theme.ACCENT), 2))
        for t, v in points:
            series.append(t, v)
        chart.addSeries(series)
        series.attachAxis(x_axis)
        series.attachAxis(y_axis)
        if x["trend"]:
            first, last = ms(x["trend"][0]["date"]), ms(x["trend"][-1]["date"])
            for threshold, color in ((x["green"], theme.SUCCESS), (x["red"], theme.DANGER)):
                if threshold is None:
                    continue
                line = QLineSeries()
                pen = QPen(QColor(color), 1.5)
                pen.setStyle(Qt.DashLine)
                line.setPen(pen)
                line.append(first, threshold)
                line.append(last, threshold)
                chart.addSeries(line)
                line.attachAxis(x_axis)
                line.attachAxis(y_axis)
        self.chart.setChart(chart)

    def add(self):
        dialog = KriDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_kri(v.pop("name"), v.pop("metric"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = KriDialog(self.svc, self.svc.get_kri(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_kri(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the KRI '{self.svc.get_kri(key).name}' and its "
                                        "readings?") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_kri(key)) is not None:
                self.changed()

    def apply_driver(self):
        x = self._row(self.table.selected_key())
        if x is None:
            return
        s = next((s for s in self._overview["driver_suggestions"]
                  if x["driver"] and s["driver_id"] == x["driver"]["id"]), None)
        if s is None:
            QMessageBox.information(self, "Apply driver level", "This KRI does not suggest a driver level: it needs "
                                    "a driver, levels at green and red, and a value.")
            return
        if QMessageBox.question(self, "Apply driver level",
                                f"Set the driver '{s['name']}' from level {s['level']:g} to {s['suggested']:g}, as "
                                f"suggested by {', '.join(s['kris'])}?"
                                + (f"\n\n{s['note']}" if s["note"] else "")) == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.apply_kri_suggestion(s["driver_id"])):
                self.changed()

    def add_reading(self):
        x = self._row(self.table.selected_key())
        if x is None or x["metric"] != "manual":
            return
        dialog = KriReadingDialog(self.svc, self.svc.get_kri(x["id"]), parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_kri_reading(x["id"], v.pop("date"), v.pop("value"), **v)
            if guarded(self, create):
                self.changed()

    def edit_reading(self):
        x = self._row(self.table.selected_key())
        key = self.readings.selected_key()
        if x is None or not key:
            return
        reading = next(r for r in self.svc.list_kri_readings(x["id"]) if r.id == key)
        dialog = KriReadingDialog(self.svc, self.svc.get_kri(x["id"]), reading, parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_kri_reading(key, **dialog.values())):
                    self.changed()

    def delete_reading(self):
        key = self.readings.selected_key()
        if key and QMessageBox.question(self, "Delete", "Delete the selected reading?") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_kri_reading(key)) is not None:
                self.changed()


class FindingsPage(Page):
    """Findings from audits, ISAE 3402 reports, penetration tests and supplier reviews."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Findings"))
        intro = QLabel("Findings from audits, ISAE 3402 reports, penetration tests and supplier reviews. What is missing "
                       "in the data about suppliers and services is on Third parties. A finding "
                       "mapped to a control counts in that control's failure rate (Data), and the findings feed the "
                       "KRIs.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        self.cards = {k: Card(k) for k in ("Open", "Overdue", "Open critical and high", "Not mapped to a control")}
        row = QHBoxLayout()
        for c in self.cards.values():
            row.addWidget(c)
        self.layout_.addLayout(row)
        bar = QHBoxLayout()
        self.status_filter = QComboBox()
        self.status_filter.addItem("All statuses", None)
        self.status_filter.addItem("Not closed", "not_closed")
        for s in FINDING_STATUSES:
            self.status_filter.addItem(title(s), s)
        self.source_filter = QComboBox()
        self.source_filter.addItem("All sources", None)
        for s in FINDING_SOURCES:
            self.source_filter.addItem(title(s), s)
        self.severity_filter = QComboBox()
        self.severity_filter.addItem("All severities", None)
        for s in SEVERITIES:
            self.severity_filter.addItem(title(s), s)
        for combo in (self.status_filter, self.source_filter, self.severity_filter):
            combo.currentIndexChanged.connect(self.fill)
            bar.addWidget(combo)
        bar.addStretch()
        closing = QPushButton("Time to close…")
        closing.setToolTip("How large a share is closed within 14, 30 and 90 days, with those still open counted")
        closing.clicked.connect(self.show_time_to_close)
        bar.addWidget(closing)
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete),
                           ("Import list...", self.import_list)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Found", "Finding", "Source", "Severity", "Status", "Due", "Control", "Owner"])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_detail)
        split.addWidget(self.table)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("Select a finding to see its description")
        split.addWidget(self.detail)
        split.setSizes([500, 160])
        self.layout_.addWidget(split, 1)
        self._findings: List[Any] = []
        self._controls: Dict[str, str] = {}
        self._people: Dict[str, str] = {}

    def show_time_to_close(self) -> None:
        from .dialogs import TimeToCloseDialog
        dialog = guarded(self, lambda: TimeToCloseDialog(self.svc, "findings", parent=self))
        if dialog:
            dialog.exec()

    def refresh(self) -> None:
        self._findings = self.svc.list_findings()
        self._controls = {c.id: c.name for c in self.svc.list_controls()}
        self._people = {p.id: p.name for p in self.svc.list_persons()}
        s = self.svc.finding_summary()
        self.cards["Open"].set(str(s["open"]))
        self.cards["Overdue"].set(str(s["overdue"]))
        self.cards["Open critical and high"].set(str(s["open_by_severity"]["CRITICAL"] + s["open_by_severity"]["HIGH"]))
        self.cards["Not mapped to a control"].set(str(s["unmapped"]), "no control and no ISO reference")
        self.fill()

    @staticmethod
    def _open(f: Any) -> bool:
        return f.status in ("OPEN", "IN_PROGRESS")

    def fill(self) -> None:
        from datetime import date
        today = date.today().isoformat()
        status, source, severity = (self.status_filter.currentData(), self.source_filter.currentData(),
                                    self.severity_filter.currentData())
        shown = [f for f in self._findings
                 if (status is None or (self._open(f) if status == "not_closed" else f.status == status))
                 and (source is None or f.source_type == source) and (severity is None or f.severity == severity)]
        rows, colors = [], {}
        for n, f in enumerate(shown):
            control = self._controls.get(f.control_id or "", "") or f.iso_control or ""
            rows.append([f.found_at, f.title, title(f.source_type), title(f.severity), title(f.status),
                         f.due_at or "", control, self._people.get(f.owner_id or "", "") or f.owner_name or ""])
            colors[(n, 3)] = FINDING_COLORS.get(f.severity, "")
            if self._open(f) and f.due_at and f.due_at < today:
                colors[(n, 5)] = "#fecaca"
        self.table.fill(rows, keys=[f.id for f in shown], colors=colors)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)  # the finding's title gets the spare width
        self.detail.clear()

    def show_detail(self) -> None:
        key = self.table.selected_key()
        f = next((f for f in self._findings if f.id == key), None)
        if f is None:
            return
        head = f"{f.title} ({tr(title(f.severity).lower())}, {tr(title(f.source_type))}"
        lines = [head + (f", {f.reference})" if f.reference else ")")]
        lines.append(f"Found {f.found_at}" + (f", due {f.due_at}" if f.due_at else "")
                     + (f", closed {f.closed_at}" if f.closed_at else ""))
        if f.control_id or f.iso_control:
            lines.append("Control: " + ", ".join(x for x in (self._controls.get(f.control_id or ""), f.iso_control)
                                                 if x))
        if f.supplier_id:
            supplier = next((s.name for s in self.svc.list_suppliers() if s.id == f.supplier_id), f.supplier_id)
            lines.append(f"Supplier: {supplier}")
        if f.description:
            lines += ["", f.description]
        self.detail.setPlainText("\n".join(lines))

    def add(self):
        dialog = FindingDialog(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return self.svc.create_finding(v.pop("title"), v.pop("found_at"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = FindingDialog(self.svc, self.svc.get_finding(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_finding(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self.table.selected_key()
        if not key:
            return
        reason, ok = QInputDialog.getText(self, "Delete", f"Delete the finding '{self.svc.get_finding(key).title}'?"
                                          "\n\nReason (recorded in the audit log):")
        if ok:
            with self.svc.context(reason=reason or None):
                if guarded(self, lambda: self.svc.delete_finding(key)) is not None:
                    self.changed()

    def import_list(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import a findings list", "", "Findings list (*.csv *.xlsx)")
        if not path:
            return
        content = guarded(self, lambda: files.read_at_most(path, files.MAX_UPLOAD_BYTES))
        if content is None:
            return
        dialog = guarded(self, lambda: FindingsImportDialog(self.svc, content, os.path.basename(path), parent=self))
        if not dialog or not dialog.exec():
            return
        v = dialog.values()
        result = guarded(self, lambda: self.svc.import_findings(content, os.path.basename(path), **v))
        if result:
            QMessageBox.information(self, "Import a findings list",
                                    f"{result['rows']} rows read: {result['created']} new, {result['updated']} "
                                    f"changed, {result['unchanged']} unchanged. The file is kept in the raw "
                                    "archive.")
            self.changed()


class ReferenceDataPage(Page):
    """External figures, catalogues and structures, kept as versions: what each has and what changed."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Reference data"))
        intro = QLabel("External figures, the KEV catalogue, scenarios, control areas, overlap and scoring scales. "
                       "A file is checked before it is stored, and each new one is kept as a version. Reference data "
                       "is shown with the risks (their scenarios and overlaps); it changes no calculation.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        bar = QHBoxLayout()
        bar.addStretch()
        fetch = QPushButton("Fetch EPSS and KEV")
        fetch.setToolTip("Fetch the newest EPSS scores and KEV catalogue (from where [reference] in riskmesh.toml "
                         "says) and store them when they have changed")
        fetch.clicked.connect(self.fetch)
        self.edit_buttons.append(fetch)
        bar.addWidget(fetch)
        upload = QPushButton("Check and store a file...")
        upload.setProperty("primary", True)
        upload.clicked.connect(self.upload)
        self.edit_buttons.append(upload)
        bar.addWidget(upload)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Type", "Name", "Current version", "Date of the data", "Rows", "Source", "Versions"],
                           numeric=[2, 4, 6])
        self.table.itemSelectionChanged.connect(self.show_versions)
        split.addWidget(self.table)
        bottom = QWidget()
        bl = QHBoxLayout(bottom)
        self.versions = Table(["Version", "Date of the data", "Stored", "Rows", "File"], numeric=[0, 3])
        self.versions.itemSelectionChanged.connect(self.show_detail)
        bl.addWidget(self.versions, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.detail.setPlaceholderText("Select a version to see what it has and what changed")
        bl.addWidget(self.detail, 3)
        split.addWidget(bottom)
        self.layout_.addWidget(split, 1)
        self._sets: List[Dict[str, Any]] = []

    def refresh(self) -> None:
        self._sets = guarded(self, self.svc.list_reference_data) or []
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.fill([[s["type_label"], s["name"], s["number"], s["date"], s["rows"], s["source"] or "",
                          len(s["versions"])] for s in self._sets], keys=[s["id"] for s in self._sets])
        self.table.blockSignals(False)
        self.versions.fill([])
        self.detail.clear()

    def show_versions(self) -> None:
        key = self.table.selected_key()
        s = next((s for s in self._sets if s["id"] == key), None)
        if s is None:
            return
        self.versions.fill([[v["number"], v["date"], (v["uploaded_at"] or "")[:10], v["rows"],
                             v["filename"] + (" (current)" if v["current"] else "")] for v in s["versions"]],
                           keys=[v["id"] for v in s["versions"]])
        self.versions.selectRow(0)
        self.show_detail()

    def show_detail(self) -> None:
        key = self.versions.selected_key()
        if not key:
            return
        d = guarded(self, lambda: self.svc.get_reference_data(key))
        if not d:
            return
        head = [f"{d['type_label']}: {d['name']}, version {d['number']} of {d['date']}"
                + (" (current)" if d["current"] else ""),
                f"File {d['filename']}, {d['rows'] or 0} rows, SHA-256 {d['sha256']}", ""]
        self.detail.setPlainText("\n".join(head + reference_lines(d)))

    def fetch(self) -> None:
        lines = []
        for kind in ("kev", "epss"):
            try:
                got = self.svc.fetch_reference_data(kind)
            except DomainError as bad:
                lines.append(f"{kind.upper()}: {bad}")
                continue
            lines.append(f"{kind.upper()}: unchanged since the last fetch ({got['date']})" if got["status"] == "unchanged"
                         else f"{kind.upper()}: stored version {got['number']} of {got['date']}")
        QMessageBox.information(self, "Fetch EPSS and KEV", "\n".join(lines))
        self.changed()

    def upload(self):
        path, _ = QFileDialog.getOpenFileName(self, "Check and store reference data", "",
                                              "Reference data (*.json);;Control framework sheet (*.xlsx *.csv);;"
                                              "EPSS scores from FIRST (*.csv *.gz)")
        if not path:
            return
        content = guarded(self, lambda: files.read_at_most(path, files.MAX_UPLOAD_BYTES))
        if content is None:
            return
        filename, name = os.path.basename(path), None
        while True:
            preview = guarded(self, functools.partial(self.svc.preview_reference_data, content, filename, name))
            if not preview:
                return
            dialog = ReferencePreviewDialog(self.svc, preview, parent=self)
            if not dialog.exec():
                return
            v = dialog.values()
            if v["name"] and v["name"] != preview["name"]:
                name = v["name"]  # check it again under the new name: a new version or separate data
                continue
            stored = guarded(self, functools.partial(self.svc.import_reference_data, content, filename,
                                                     preview["name"], v["source"], v["data_date"],
                                                     sha256=preview["sha256"]))
            if stored:
                QMessageBox.information(self, "Reference data", f"Stored as version {stored['number']} of "
                                        f"'{stored['name']}'. The file is kept in the raw archive.")
                self.changed()
            return


class UsersPage(Page):
    """Who can sign in to this workspace, with which role, and their API tokens. For administrators."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Users"))
        self.intro = QLabel()
        self.intro.setWordWrap(True)
        self.layout_.addWidget(self.intro)
        bar = QHBoxLayout()
        bar.addStretch()
        self.admin_buttons: list = []
        for text, slot in (("New user", self.add), ("Edit", self.edit), ("Set password", self.set_password),
                           ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.admin_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.table = Table(["Username", "Name", "Email", "Role", "Signs in", "With", "Working API tokens"],
                           numeric=[6])
        self.table.doubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(self.show_tokens)
        split.addWidget(self.table)
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        tbar = QHBoxLayout()
        tbar.addWidget(QLabel("Sessions and API tokens of the selected user"))
        tbar.addStretch()
        revoke = QPushButton("Revoke")
        revoke.clicked.connect(self.revoke)
        self.admin_buttons.append(revoke)
        tbar.addWidget(revoke)
        bl.addLayout(tbar)
        self.tokens = Table(["Kind", "Name", "Created", "Expires", "Last used", "State"])
        bl.addWidget(self.tokens)
        split.addWidget(bottom)
        self.layout_.addWidget(split, 1)

    def _managed_here(self) -> bool:
        return not getattr(self.svc, "is_sandbox", False)

    def refresh(self) -> None:
        if not self.is_admin:
            self.intro.setText("Only administrators manage users.")
            self.table.fill([])
            self.tokens.fill([])
            return
        if not self._managed_here():
            self.intro.setText("This is a sandbox: it has the users of its workspace, which are managed there.")
            self.table.fill([])
            self.tokens.fill([])
            for b in self.admin_buttons:
                b.setEnabled(False)
            return
        self.intro.setText("Each workspace has its own users. Viewers can look, editors can also change the data, "
                           "and administrators can also manage users, close periods and replace data. With login "
                           "enabled in the configuration the desktop application asks for a user with a password; "
                           "it decides who is recorded in the audit log and what the window allows, but does not "
                           "protect a database file that can be opened directly.")
        users = self.svc.list_users()
        now = datetime.now(timezone.utc).isoformat()
        rows = []
        for u in users:
            working = sum(1 for t in self.svc.list_tokens(u.id) if t.token_type == "api" and not t.revoked
                          and not (t.expires_at and t.expires_at < now))
            rows.append([u.username, u.display_name or "", u.email or "", u.role, "yes" if u.active else "no",
                         "single sign-on" if u.auth_source != "local" else "password", working])
        self.table.fill(rows, keys=[u.id for u in users],
                        colors={(i, 4): "#fecaca" for i, u in enumerate(users) if not u.active})
        self.tokens.fill([])

    def show_tokens(self) -> None:
        key = self.table.selected_key()
        if not key:
            return
        now = datetime.now(timezone.utc).isoformat()
        tokens = self.svc.list_tokens(key)
        self.tokens.fill([["API token" if t.token_type == "api" else "Session", t.name or "",
                           (t.created_at or "")[:16].replace("T", " "), (t.expires_at or "never")[:16].replace("T", " "),
                           (t.last_used_at or "")[:16].replace("T", " "),
                           "revoked" if t.revoked else "expired" if t.expires_at and t.expires_at < now else "working"]
                          for t in tokens], keys=[t.id for t in tokens])

    def add(self):
        dialog = UserDialog(self.svc, parent=self)
        if dialog.exec():
            v = dialog.values()
            if v.pop("password") != v.pop("repeat"):
                QMessageBox.warning(self, "New user", "The two passwords are not the same; nothing was created.")
                return
            password = dialog.password.text()
            if guarded(self, lambda: self.svc.create_user(v.pop("username"), password=password, **v)):
                self.changed()

    def edit(self):
        key = self.table.selected_key()
        if not key:
            return
        dialog = UserDialog(self.svc, self.svc.get_user(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_user(key, **dialog.values())):
                    self.changed()

    def set_password(self):
        key = self.table.selected_key()
        if not key:
            QMessageBox.information(self, "Users", "Select a user first.")
            return
        user = self.svc.get_user(key)
        if user.auth_source != "local":
            QMessageBox.information(self, "Users", "This user signs in with single sign-on and has no RiskMesh "
                                    "password.")
            return
        dialog = PasswordDialog(self.svc, user, parent=self)
        if dialog.exec():
            v = dialog.values()
            if v["password"] != v["repeat"]:
                QMessageBox.warning(self, "Set password", "The two passwords are not the same; nothing was changed.")
                return
            left = guarded(self, lambda: self.svc.set_password(key, v["password"], v["revoke_api_tokens"]))
            if left is not None:
                QMessageBox.information(self, "Set password", f"Password changed and the sessions ended. "
                                        f"{left} API tokens still work.")
                self.changed()

    def delete(self):
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", f"Delete the user '{self.svc.get_user(key).username}' and "
                                        "their sessions and API tokens? To keep the history of who did what, "
                                        "make the user unable to sign in instead (Edit).") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_user(key)) is not None:
                self.changed()

    def revoke(self):
        key = self.tokens.selected_key()
        if not key:
            QMessageBox.information(self, "Users", "Select a session or API token first.")
            return
        if QMessageBox.question(self, "Revoke", "Revoke this session or API token? It stops working at once.") \
                == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.revoke_token(key)) is not None:
                self.show_tokens()


class SandboxesPage(Page):
    """The workspace's sandboxes: temporary analyses in storage of their own, and moving results back."""

    def __init__(self, svc, on_change, settings=None, open_sandbox: Optional[Callable[[str], None]] = None):
        super().__init__(svc, on_change)
        self.settings = settings
        self.open_sandbox = open_sandbox
        self.role: Optional[str] = None  # the signed-in user's role; None without login
        self.layout_.addWidget(heading("Sandboxes"))
        self.intro = QLabel()
        self.intro.setWordWrap(True)
        self.layout_.addWidget(self.intro)
        bar = QHBoxLayout()
        self.show_deleted = QCheckBox("Show deleted")
        self.show_deleted.toggled.connect(self.refresh)
        bar.addWidget(self.show_deleted)
        bar.addStretch()
        open_btn = QPushButton("Open")
        open_btn.setToolTip("Open the sandbox in a window of its own")
        open_btn.clicked.connect(self.open_selected)
        bar.addWidget(open_btn)
        for text, slot in (("New sandbox", self.add), ("Move results here...", self.promote),
                           ("Extend", self.extend), ("Archive", self.archive), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        self.table = Table(["Sandbox", "Title", "State", "Expires", "Owner", "Starts as", "Purpose"])
        self.table.doubleClicked.connect(lambda *_: self.open_selected())
        self.layout_.addWidget(self.table, 1)

    def _here(self) -> bool:
        return not getattr(self.svc, "is_sandbox", False) and self.settings is not None

    def refresh(self) -> None:
        if not self._here():
            self.intro.setText("This is a sandbox. Its workspace makes, extends, archives and deletes sandboxes and "
                               "moves results back from them." if getattr(self.svc, "is_sandbox", False) else
                               "Sandboxes are not available here.")
            self.table.fill([])
            return
        self.intro.setText(f"A sandbox is a temporary analysis of workspace '{self.settings.workspace}' in storage "
                           "of its own: nothing done in it affects the workspace's figures, and every report and "
                           "file from it is marked. Chosen results can be moved back after a preview. Its owner or "
                           "an administrator can extend, archive or delete it.")
        records = self.svc.list_sandboxes(include_deleted=self.show_deleted.isChecked())
        rows, colors = [], {}
        for i, r in enumerate(records):
            view = self.svc.sandbox_view(r)
            rows.append([f"{self.settings.workspace}~{r.slug}", r.title, view["state"], r.expires_on, r.owner,
                         {"empty": "empty", "copy": "a copy", "units": "chosen units"}.get(r.source, r.source),
                         r.purpose or ""])
            if view["state"] == "expired":
                colors[(i, 2)] = "#fef08a"
            elif view["state"] == "deleted":
                colors[(i, 2)] = "#e5e7eb"
        self.table.fill(rows, keys=[r.slug for r in records], colors=colors)

    def _selected(self) -> Optional[str]:
        slug = self.table.selected_key()
        if not slug:
            QMessageBox.information(self, "Sandboxes", "Select a sandbox first.")
        return slug

    def open_selected(self) -> None:
        slug = self.table.selected_key()
        if slug and self.open_sandbox is not None:
            self.open_sandbox(slug)

    def add(self):
        from .. import bootstrap
        if not self._here():
            return
        dialog = SandboxDialog(self.svc, parent=self)
        if dialog.exec():
            v = dialog.values()
            record = guarded(self, lambda: bootstrap.create_sandbox(self.svc, self.settings, v["title"],
                                                                    v["expires_on"], v["purpose"], v["source"],
                                                                    v["unit_ids"]))
            if record:
                QMessageBox.information(self, "New sandbox", f"Sandbox '{record.title}' made; it expires "
                                        f"{record.expires_on}. Open it to work in it.")
                self.changed()

    def extend(self):
        from .. import bootstrap
        slug = self._selected()
        if not slug:
            return
        record = self.svc.get_sandbox(slug)
        day, ok = QInputDialog.getText(self, "Extend", f"New expiry date for '{record.title}' (YYYY-MM-DD):",
                                       text=record.expires_on)
        if ok and guarded(self, lambda: bootstrap.extend_sandbox(self.svc, self.settings, slug, day.strip(),
                                                                 self.role)):
            self.changed()

    def archive(self):
        from .. import bootstrap
        slug = self._selected()
        if slug and QMessageBox.question(self, "Archive", f"Archive sandbox '{slug}'? It becomes read-only for "
                                         "good; its data is kept.") == QMessageBox.Yes:
            if guarded(self, lambda: bootstrap.archive_sandbox(self.svc, self.settings, slug, self.role)):
                self.changed()

    def delete(self):
        from .. import bootstrap
        slug = self._selected()
        if not slug or QMessageBox.question(
                self, "Delete", f"Delete sandbox '{slug}'? Its data is removed for good and cannot be brought "
                "back; the register keeps who deleted it, when, and the fingerprint of its last export.") \
                != QMessageBox.Yes:
            return
        result = guarded(self, lambda: bootstrap.delete_sandbox(self.svc, self.settings, slug, self.role))
        if result:
            record, error = result
            if error:
                QMessageBox.warning(self, "Delete", f"Sandbox '{slug}' is deleted, but its file could not be "
                                    f"removed: {error}")
            self.changed()

    def promote(self):
        from .. import bootstrap
        slug = self._selected()
        if not slug:
            return
        actor = self.svc.actor
        sandbox = guarded(self, lambda: bootstrap.open_sandbox(self.svc, self.settings, slug, actor, "gui"))
        if sandbox is None:
            return
        try:
            dialog = guarded(self, lambda: PromoteDialog(self.svc, sandbox, parent=self))
            if dialog is not None and dialog.exec() and dialog.moved:
                QMessageBox.information(self, "Move results", f"Moved {dialog.moved['moved']} to the workspace "
                                        f"(sandbox export {dialog.moved['fingerprint'][:16]}).")
                self.changed()
        finally:
            sandbox.repo.close()


COVERAGE_COLORS = {"gap": "#fecaca", "partly": "#fef08a", "covered": "#bbf7d0"}
COVERAGE_TEXT = {"gap": "Gap", "partly": "Partly", "covered": "Covered"}


class ThreatsPage(Page):
    """Threat actors, threats with MITRE ATT&CK techniques, weaknesses, and what the controls cover."""

    TABS = ("Threats", "Threat actors", "Weaknesses", "Coverage")

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Threats"))
        intro = QLabel("Who could attack (actors), what could happen (threats, with the MITRE ATT&CK techniques they "
                       "use) and what would let it succeed here (weaknesses). Link them to risks in the risk dialog "
                       "and ATT&CK mitigations to controls in the control dialog. It describes only: no figure "
                       "changes. MITRE ATT&CK is a trademark of The MITRE Corporation.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        self.cards = {k: Card(k) for k in ("Threats", "Techniques in use", "Gaps", "Cyber risks without a threat")}
        row = QHBoxLayout()
        for c in self.cards.values():
            row.addWidget(c)
        self.layout_.addLayout(row)
        bar = QHBoxLayout()
        bar.addStretch()
        for text, slot in (("New", self.add), ("Edit", self.edit), ("Delete", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            bar.addWidget(b)
        self.layout_.addLayout(bar)

        self.tabs = QTabWidget()
        self.tables = {
            "Threats": Table(["Threat", "Actors", "ATT&CK techniques", "Risks"]),
            "Threat actors": Table(["Actor", "Type", "Motivation", "Capability", "ATT&CK group", "Threats"]),
            "Weaknesses": Table(["Weakness", "Type", "Assets", "CVEs", "Open scan hosts", "Risks"]),
        }
        for name, table in self.tables.items():
            table.doubleClicked.connect(lambda *_: self.edit())
            self.tabs.addTab(table, name)

        cov = QWidget()
        cl = QVBoxLayout(cov)
        cl.setContentsMargins(0, 6, 0, 0)
        filters = QHBoxLayout()
        self.unit_filter = QComboBox()
        self.category_filter = QComboBox()
        for combo in (self.unit_filter, self.category_filter):
            combo.currentIndexChanged.connect(self.fill_coverage)
            filters.addWidget(combo)
        filters.addStretch()
        navigator = QPushButton("Export ATT&CK Navigator layer...")
        navigator.setToolTip("A layer for MITRE's ATT&CK Navigator: green covered, yellow partly, red gaps")
        navigator.clicked.connect(self.export_navigator)
        filters.addWidget(navigator)
        cl.addLayout(filters)
        split = QSplitter(Qt.Vertical)
        self.coverage = Table(["Technique", "Name", "Tactic", "Coverage", "Expected loss of its risks", "Controls"],
                              numeric=[4])
        self.coverage.itemSelectionChanged.connect(self.show_technique)
        split.addWidget(self.coverage)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("Select a technique to see its risks, threats and controls")
        split.addWidget(self.detail)
        split.setSizes([420, 200])
        cl.addWidget(split, 1)
        self.tabs.addTab(cov, "Coverage")
        self.layout_.addWidget(self.tabs, 1)
        self._register: Dict[str, Any] = {}
        self._coverage: Dict[str, Any] = {}

    def _tab(self) -> str:
        return self.TABS[self.tabs.currentIndex()]

    def refresh(self) -> None:
        reg = self.svc.threat_register()
        self._register = reg
        names = reg["technique_names"]
        self.tables["Threats"].fill(
            [[t["name"], ", ".join(t["actors"]),
              ", ".join(f"{i} {names[i]}" if i in names else i for i in t["technique_ids"]),
              ", ".join(r["name"] for r in t["risks"])] for t in reg["threats"]],
            keys=[t["id"] for t in reg["threats"]])
        self.tables["Threat actors"].fill(
            [[a["name"], title(a["actor_type"]), a["motivation"] or "", a["capability"] or "",
              (a["attack_group_id"] or "") + (f" {reg['group_names'][a['attack_group_id']]}"
                                             if a["attack_group_id"] in reg["group_names"] else ""),
              ", ".join(a["threats"])] for a in reg["actors"]],
            keys=[a["id"] for a in reg["actors"]])
        assets = {a.id: a.name for a in self.svc.list_assets()}
        self.tables["Weaknesses"].fill(
            [[w["name"], title(w["weakness_type"]), ", ".join(assets.get(i, i) for i in w["asset_ids"]),
              ", ".join(w["cves"]), ", ".join(sorted({h for x in w["open_vulnerabilities"] for h in x["hosts"]})),
              ", ".join(r["name"] for r in w["risks"])] for w in reg["weaknesses"]],
            keys=[w["id"] for w in reg["weaknesses"]])
        with QSignalBlocker(self.unit_filter), QSignalBlocker(self.category_filter):
            unit_filter_combo(self.svc, self.unit_filter)
            current = self.category_filter.currentData()
            self.category_filter.clear()
            self.category_filter.addItem("All risk types", None)
            for c in sorted({r.category for r in self.svc.list_risks() if r.category}, key=str.lower):
                self.category_filter.addItem(c, c)
            self.category_filter.setCurrentIndex(max(0, self.category_filter.findData(current)))
        self.cards["Threats"].set(str(len(reg["threats"])), f"{len(reg['actors'])} actors, "
                                                            f"{len(reg['weaknesses'])} weaknesses")
        self.cards["Cyber risks without a threat"].set(str(len(reg["unlinked_risks"])),
                                                        ", ".join(r["name"] for r in reg["unlinked_risks"][:3]))
        self.fill_coverage()

    def fill_coverage(self) -> None:
        cov = guarded(self, lambda: self.svc.threat_coverage(self.unit_filter.currentData(),
                                                             self.category_filter.currentData()))
        if cov is None:
            return
        self._coverage = cov
        tactic_names = {t["tactic"]: t["name"] for t in cov["tactics"]}
        rows, colors = [], {}
        for n, r in enumerate(cov["techniques"]):
            controls = ", ".join(c["name"] + ("" if c["stops"] >= 1 else f" ({c['stops']:.0%})")
                                 for c in r["controls"])
            rows.append([r["id"], r["name"] or "", ", ".join(tactic_names.get(t, t) for t in r["tactics"]),
                         COVERAGE_TEXT[r["coverage"]], money(r["expected_loss"]), controls])
            colors[(n, 3)] = COVERAGE_COLORS[r["coverage"]]
        self.coverage.fill(rows, keys=[r["id"] for r in cov["techniques"]], colors=colors)
        self.coverage.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.coverage.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        s = cov["summary"]
        self.cards["Techniques in use"].set(str(s["techniques"]), f"{s['covered']} covered, {s['partly']} partly")
        self.cards["Gaps"].set(str(s["gaps"]), f"in {s['risks_with_gaps']} risks with {money(s['gap_expected_loss'])} "
                               "expected loss a year in all" if s["gaps"] else "")
        lines = list(cov["notes"])
        if cov["idle_controls"]:
            lines.append("Controls whose ATT&CK techniques no threat here uses: "
                         + ", ".join(c["name"] for c in cov["idle_controls"]))
        for g in cov["group_techniques"]:
            lines.append(f"{g['actor']} is {g['group']} {g['group_name'] or ''}: that group also uses "
                         f"{len(g['techniques'])} techniques none of its threats here include ("
                         + ", ".join(x["id"] for x in g["techniques"][:10])
                         + (" ..." if len(g["techniques"]) > 10 else "") + "). To consider, not an error.")
        self.detail.setPlainText("\n\n".join(lines))

    def show_technique(self) -> None:
        key = self.coverage.selected_key()
        r = next((x for x in self._coverage.get("techniques", []) if x["id"] == key), None)
        if r is None:
            return
        lines = [f"{r['id']} {r['name'] or ''}: {COVERAGE_TEXT[r['coverage']].lower()}",
                 "Risks: " + ", ".join(x["name"] for x in r["risks"]),
                 "Threats: " + ", ".join(r["threats"])]
        if r["controls"]:
            lines.append("Controls:")
            lines += [f"  {c['name']} ({title(c['status']).lower()}, {c['in_place']:.0%} in place, {c['how']})"
                      for c in r["controls"]]
        else:
            lines.append("No control in place stops it.")
        self.detail.setPlainText("\n".join(lines))

    def export_navigator(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export ATT&CK Navigator layer", "riskmesh-attack-coverage.json",
                                              "Navigator layer (*.json)")
        if not path:
            return
        def write():
            layer = self.svc.threat_coverage_navigator(self.unit_filter.currentData(),
                                                        self.category_filter.currentData())
            with open(path, "w", encoding="utf-8") as f:
                json.dump(layer, f, indent=1)
            return True
        if guarded(self, write):
            QMessageBox.information(self, "ATT&CK Navigator", f"Saved {os.path.basename(path)}. Open it in MITRE's "
                                    "ATT&CK Navigator with 'Open Existing Layer'.")

    # -- editing -----------------------------------------------------------------------------------------

    KINDS = {"Threats": ("threat", ThreatDialog), "Threat actors": ("threat_actor", ThreatActorDialog),
             "Weaknesses": ("weakness", WeaknessDialog)}

    def _kind(self):
        tab = self._tab()
        if tab not in self.KINDS:
            QMessageBox.information(self, "Threats", "The coverage follows from the threats and the controls. "
                                    "Edit them on the other tabs and on the Controls page.")
            return None, None, None
        kind, cls = self.KINDS[tab]
        return tab, kind, cls

    def add(self):
        tab, kind, cls = self._kind()
        if cls is None:
            return
        dialog = cls(self.svc, parent=self)
        if dialog.exec():
            def create():
                v = dialog.values()
                return getattr(self.svc, f"create_{kind}")(v.pop("name"), **v)
            if guarded(self, create):
                self.changed()

    def edit(self):
        tab, kind, cls = self._kind()
        key = self.tables[tab].selected_key() if tab else None
        if not key:
            return
        dialog = cls(self.svc, getattr(self.svc, f"get_{kind}")(key), parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: getattr(self.svc, f"update_{kind}")(key, **dialog.values())):
                    self.changed()

    def delete(self):
        tab, kind, cls = self._kind()
        key = self.tables[tab].selected_key() if tab else None
        if not key:
            return
        name = getattr(self.svc, f"get_{kind}")(key).name
        if QMessageBox.question(self, "Delete", f"Delete '{name}'? Its links from risks and threats are removed."
                                ) == QMessageBox.Yes:
            if guarded(self, lambda: getattr(self.svc, f"delete_{kind}")(key)) is not None:
                self.changed()


class MatrixPage(Page):
    """The risk across the line organisation, per value of a dimension (product, project, geography ...)."""

    COLUMNS = ["Value", "Risks", "Expected loss", "P80", "P99", "Own risks", "Own expected loss"]

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self.layout_.addWidget(heading("Matrix"))
        intro = QLabel("The risk seen across the line organisation: per value of a dimension, with everything "
                       "below it. A risk that several values share counts in each of them, but only once in every "
                       "row above and in the total. Units choose their values in the unit dialog; a value they do "
                       "not have is inherited from the nearest unit above.")
        intro.setWordWrap(True)
        self.layout_.addWidget(intro)
        self.cards = {k: Card(k) for k in ("Expected loss", "P99", "Shared risks", "Not assigned")}
        row = QHBoxLayout()
        for c in self.cards.values():
            row.addWidget(c)
        self.layout_.addLayout(row)
        bar = QHBoxLayout()
        self.dimension = QComboBox()
        self.dimension.currentIndexChanged.connect(self.fill)
        self.residual = QCheckBox("After controls")
        self.residual.setChecked(True)
        self.residual.toggled.connect(self.fill)
        self.dependence = QComboBox()
        for text, value in (("Dependence when there is any", "auto"), ("Risks independent (exact)", "independent"),
                            ("Simulate with dependence", "simulated")):
            self.dependence.addItem(text, value)
        self.dependence.setToolTip("With dependence, every value's figures come from the same simulated years "
                                   "with the correlations and the drivers' variation")
        self.dependence.currentIndexChanged.connect(self.fill)
        for w in (QLabel("Dimension"), self.dimension, self.residual, self.dependence):
            bar.addWidget(w)
        bar.addStretch()
        self.layout_.addLayout(bar)
        edit_bar = QHBoxLayout()
        for text, slot in (("New dimension", self.add_dimension), ("Edit dimension", self.edit_dimension),
                           ("Delete dimension", self.delete_dimension), ("New value", self.add),
                           ("New value below", self.add_child), ("Edit value", self.edit),
                           ("Delete value", self.delete)):
            b = QPushButton(text)
            b.setProperty("primary", slot == self.add)
            b.clicked.connect(slot)
            self.edit_buttons.append(b)
            edit_bar.addWidget(b)
        edit_bar.addStretch()
        self.layout_.addLayout(edit_bar)
        split = QSplitter(Qt.Vertical)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.header().setStretchLastSection(False)
        self.tree.itemSelectionChanged.connect(self.show_detail)
        self.tree.itemDoubleClicked.connect(lambda *_: self.edit())
        split.addWidget(self.tree)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlaceholderText("Select a value to see its units and the risks placed there")
        split.addWidget(self.detail)
        split.setSizes([420, 160])
        self.layout_.addWidget(split, 1)
        self.note = QLabel()
        self.note.setWordWrap(True)
        role(self.note, "muted")
        self.layout_.addWidget(self.note)
        self._overview: Dict[str, Any] = {}

    def refresh(self) -> None:
        with QSignalBlocker(self.dimension):
            current = self.dimension.currentData()
            self.dimension.clear()
            for d in self.svc.list_org_dimensions():
                self.dimension.addItem(d.name, d.id)
            self.dimension.setCurrentIndex(max(0, self.dimension.findData(current)))
        self.fill()

    def _selected_node(self) -> Optional[str]:
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item is not None else None

    def fill(self) -> None:
        self.tree.clear()
        self.detail.clear()
        dim = self.dimension.currentData()
        if not dim:
            self._overview = {}
            self.note.setText("No dimensions yet. Add one, e.g. Product or Geography, and its values; then choose "
                              "the values of each unit in the unit dialog (Organisation).")
            for c in self.cards.values():
                c.set("–")
            return
        o = guarded(self, lambda: self.svc.dimension_overview(dim, self.residual.isChecked(),
                                                              self.dependence.currentData()))
        if o is None:
            return
        self._overview = o

        def cells(name: str, f: Dict[str, Any], own: Optional[Dict[str, Any]] = None) -> List[str]:
            out = [name, str(f["risk_count"]), money(f["mean"]), money(f["p80"]), money(f["p99"])]
            return out + ([str(own["risk_count"]), money(own["mean"])] if own else ["", ""])

        items: Dict[str, QTreeWidgetItem] = {}
        pending = list(o["nodes"])
        while pending:  # parents before their children
            rest = []
            for n in pending:
                if n["parent_id"] and n["parent_id"] not in items:
                    rest.append(n)
                    continue
                item = QTreeWidgetItem(cells(n["name"], n["rolled_up"], n["own"]))
                item.setData(0, Qt.UserRole, n["id"])
                for col in range(1, len(self.COLUMNS)):
                    item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
                (items[n["parent_id"]].addChild(item) if n["parent_id"] else self.tree.addTopLevelItem(item))
                items[n["id"]] = item
            if len(rest) == len(pending):
                break
            pending = rest
        for label, f in (("Not assigned", o["unassigned"]), ("Total", o["total"])):
            item = QTreeWidgetItem(cells(label, f))
            font = item.font(0)
            font.setBold(label == "Total")
            for col in range(len(self.COLUMNS)):
                item.setFont(col, font)
                if col:
                    item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
            self.tree.addTopLevelItem(item)
        self.tree.expandAll()
        for col in range(len(self.COLUMNS)):
            self.tree.resizeColumnToContents(col)
        self.cards["Expected loss"].set(money(o["total"]["mean"]), f"{o['total']['risk_count']} risks, a year")
        self.cards["P99"].set(money(o["total"]["p99"]), "with dependence" if o["dependence"]["simulated"]
                              else "risks independent")
        self.cards["Shared risks"].set(str(o["shared_risks"]), f"{o['placed_risks']} placed in the dimension")
        self.cards["Not assigned"].set(str(len(o["unassigned_units"])), "units without a value")
        self.note.setText(o["note"])

    def show_detail(self) -> None:
        key = self._selected_node()
        n = next((x for x in self._overview.get("nodes", []) if x["id"] == key), None)
        if n is None:
            self.detail.clear()
            return
        lines = [n["name"] + (f" ({n['code']})" if n["code"] else "")]
        if n["units"]:
            lines.append("Units: " + ", ".join(u["name"] + (" (inherited)" if u["inherited"] else "")
                                               for u in n["units"]))
        else:
            lines.append("No unit has this value.")
        if n["placed_risks"]:
            lines.append("Risks placed here: " + ", ".join(r["name"] for r in n["placed_risks"]))
        if n["description"]:
            lines += ["", n["description"]]
        self.detail.setPlainText("\n".join(lines))

    # -- editing ------------------------------------------------------------------------------------------

    def add_dimension(self):
        dialog = DimensionDialog(self.svc, parent=self)
        if dialog.exec():
            v = dialog.values()
            made = guarded(self, lambda: self.svc.create_org_dimension(v.pop("name"), **v))
            if made:
                self.changed()
                self.dimension.setCurrentIndex(max(0, self.dimension.findData(made.id)))

    def edit_dimension(self):
        dim = self.dimension.currentData()
        if not dim:
            return
        d = next(x for x in self.svc.list_org_dimensions() if x.id == dim)
        dialog = DimensionDialog(self.svc, d, parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_org_dimension(dim, **dialog.values())):
                    self.changed()

    def delete_dimension(self):
        dim = self.dimension.currentData()
        if dim and QMessageBox.question(self, "Delete", f"Delete the dimension '{self.dimension.currentText()}'? "
                                        "It must have no values left.") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_org_dimension(dim)) is not None:
                self.changed()

    def _add(self, parent_id: Optional[str]):
        dim = self.dimension.currentData()
        if not dim:
            QMessageBox.information(self, "Matrix", "Add a dimension first.")
            return
        dialog = NodeDialog(self.svc, dimension_id=dim, parent_id=parent_id, parent=self)
        if dialog.exec():
            v = dialog.values()
            if guarded(self, lambda: self.svc.create_org_node(dim, v.pop("name"), **v)):
                self.changed()

    def add(self):
        self._add(None)

    def add_child(self):
        key = self._selected_node()
        if key:
            self._add(key)

    def edit(self):
        key = self._selected_node()
        if not key:
            return
        node = next(x for x in self.svc.list_org_nodes() if x.id == key)
        dialog = NodeDialog(self.svc, node, parent=self)
        if dialog.exec():
            with self.svc.context(reason=dialog.change_reason()):
                if guarded(self, lambda: self.svc.update_org_node(key, **dialog.values())):
                    self.changed()

    def delete(self):
        key = self._selected_node()
        if not key:
            return
        name = next(x.name for x in self.svc.list_org_nodes() if x.id == key)
        if QMessageBox.question(self, "Delete", f"Delete the value '{name}'? Units no longer belong to it, "
                                "which is recorded in their history.") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_org_node(key)) is not None:
                self.changed()


def _admin_only(method):
    """Only administrators manage users."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if not self.is_admin:
            QMessageBox.information(self, "RiskMesh", "Only administrators can do this.")
            return None
        return method(self, *args, **kwargs)
    return wrapper


for _name in ("add", "edit", "set_password", "delete", "revoke"):
    setattr(UsersPage, _name, _admin_only(getattr(UsersPage, _name)))


def _editor_only(method):
    """Viewers can open pages but not change anything (double-clicks included)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        if not self.can_edit:
            QMessageBox.information(self, "RiskMesh", "Your role is 'viewer': you can look, but not change data.")
            return None
        return method(self, *args, **kwargs)
    return wrapper


for _cls, _names in ((OrganisationPage, ("add", "add_child", "edit", "delete", "add_asset", "edit_asset",
                                         "delete_asset")),
                     (RisksPage, ("add", "edit", "delete", "import_sheet")),
                     (ControlsPage, ("add", "edit", "delete", "add_test", "edit_test", "delete_test",
                                     "use_failure_rate")),
                     (AnalysisPage, ("name_run",)), (ThirdPartyPage, ("add", "edit", "delete")),
                     (IncidentsPage, ("add", "edit", "delete", "mark")),
                     (EvidencePage, ("add", "edit", "delete", "apply")),
                     (ObjectivesPage, ("add", "edit", "delete")),
                     (InsurancePage, ("add", "edit", "delete")),
                     (AcceptancesPage, ("add", "edit", "withdraw", "delete")),
                     (DecisionsPage, ("implement",)),
                     (DriversPage, ("add", "edit", "delete", "add_effect", "edit_effect")),
                     (ScenariosPage, ("add", "edit", "copy", "delete")),
                     (RiskEventsPage, ("add", "edit", "delete")),
                     (ReferenceDataPage, ("upload",)),
                     (SandboxesPage, ("add", "extend", "archive", "delete", "promote")),
                     (KrisPage, ("add", "edit", "delete", "apply_driver", "add_reading", "edit_reading",
                                 "delete_reading")),
                     (FindingsPage, ("add", "edit", "delete", "import_list")),
                     (ThreatsPage, ("add", "edit", "delete")),
                     (MatrixPage, ("add_dimension", "edit_dimension", "delete_dimension", "add", "add_child", "edit",
                                   "delete")),
                     (PortfolioPage, ("add_appetite", "edit_appetite", "delete_appetite", "add_correlation",
                                      "edit_correlation", "delete_correlation"))):
    for _name in _names:
        setattr(_cls, _name, _editor_only(getattr(_cls, _name)))
