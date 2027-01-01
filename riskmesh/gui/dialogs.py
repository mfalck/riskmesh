"""
Edit dialogs. They only collect values; the service validates and saves.

Connect signals to methods, not to lambdas that use `self`: Qt keeps the lambda, and the lambda
keeps the dialog, so it is never freed (a method does not keep its object alive). A dialog
without a parent then lives until Python shuts down, where deleting it can crash the process.
"""

import html
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..domain import risk_model
from ..domain.errors import DomainError, ValidationError
from ..domain.kri import METRIC_INFO
from ..domain.methods import QUANTITATIVE
from ..domain.models import (
    CONTROL_EVENT_STATUSES,
    CONTROL_EVENT_TYPES,
    CONTROL_TYPES,
    FINDING_SOURCES,
    FINDING_STATUSES,
    IMPLEMENTATION_STATUSES,
    INCIDENT_STATUSES,
    KRI_METRICS,
    OBJECTIVE_CRITICALITIES,
    ORGANIZATION_TYPES,
    REGULATIONS,
    RISK_EVENT_STATUSES,
    RISK_EVENT_TYPES,
    ROLES,
    SERVICE_CRITICALITIES,
    SEVERITIES,
    SUPPLIER_TIERS,
    THREAT_ACTOR_TYPES,
    WEAKNESS_TYPES,
    Appetite,
    Asset,
    Benchmark,
    BusinessUnit,
    Control,
    ControlEvent,
    Correlation,
    Customer,
    Decision,
    Driver,
    DriverEffect,
    Finding,
    Incident,
    InsurancePolicy,
    Kri,
    KriReading,
    Objective,
    Observation,
    OrgDimension,
    OrgNode,
    Risk,
    RiskAcceptance,
    RiskEvent,
    Scenario,
    Service,
    SharedWeakness,
    Supplier,
    Threat,
    ThreatActor,
    User,
    Weakness,
)
from ..services import RiskService
from .i18n import tr
from .theme import role
from .widgets import LEVEL_COLORS, FrequencyEditor, ImpactEditor, money, often, title

RISK_CATEGORIES = ["strategic", "operational", "financial", "compliance", "reputation", "cyber", "hazard"]


def _unit_combo(svc: RiskService, selected: Optional[str], allow_none: bool = False) -> QComboBox:
    combo = QComboBox()
    if allow_none:
        combo.addItem("(none - top level)", None)
    for u in svc.list_business_units():
        combo.addItem(f"{u.name} ({u.code})" if u.code else u.name, u.id)
    if selected:
        combo.setCurrentIndex(max(0, combo.findData(selected)))
    return combo


def _person_combo(svc: RiskService, selected: Optional[str]) -> QComboBox:
    combo = QComboBox()
    combo.addItem("(no owner)", None)
    for p in svc.list_persons():
        combo.addItem(f"{p.name} – {p.title}" if p.title else p.name, p.id)
    if selected:
        combo.setCurrentIndex(max(0, combo.findData(selected)))
    return combo


class BaseDialog(QDialog):
    """Form + optional 'reason for change' + OK/Cancel."""

    def __init__(self, title_text: str, editing: bool, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle(title_text)
        self.setMinimumWidth(520)
        self.layout_ = QVBoxLayout(self)
        self.form = QFormLayout()
        self.layout_.addLayout(self.form)
        self.reason = QLineEdit()
        self.reason.setPlaceholderText("Recorded in the audit log, e.g. annual review")
        self.editing = editing

    def finish(self) -> None:
        if self.editing:
            box = QFormLayout()
            box.addRow("Reason for change", self.reason)
            self.layout_.addLayout(box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.layout_.addWidget(buttons)

    def change_reason(self) -> Optional[str]:
        return self.reason.text().strip() or None


class UnitDialog(BaseDialog):
    def __init__(self, svc: RiskService, unit: Optional[BusinessUnit] = None, parent_id: Optional[str] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Edit organisation unit" if unit else "New organisation unit", unit is not None, parent)
        self.name = QLineEdit(unit.name if unit else "")
        self.code = QLineEdit((unit.code or "") if unit else "")
        self.kind = QComboBox()
        for t in ORGANIZATION_TYPES:
            self.kind.addItem(title(t), t)
        self.kind.setCurrentIndex(self.kind.findData(unit.organization_type if unit else "DEPARTMENT"))
        self.parent_unit = _unit_combo(svc, unit.parent_id if unit else parent_id, allow_none=True)
        self.owner = _person_combo(svc, unit.risk_owner_id if unit else None)
        self.description = QPlainTextEdit((unit.description or "") if unit else "")
        self.description.setFixedHeight(60)
        self.lei = QLineEdit((unit.lei or "") if unit else "")
        self.lei.setPlaceholderText("Legal Entity Identifier, for a company (customers' DORA registers)")
        self.country = QLineEdit((unit.country or "") if unit else "")
        self.country.setPlaceholderText("e.g. DK")
        self.effective = QLineEdit()
        self.effective.setPlaceholderText("YYYY-MM-DD, if earlier than today")
        self.nodes = None
        dims = {x.id: x.name for x in svc.list_org_dimensions()}
        if dims:
            self.nodes = _check_list(svc.list_org_nodes(), unit.dimension_node_ids if unit else [],
                                     lambda n: f"{dims[n.dimension_id]}: {n.name}", 90)
        if unit:
            self.form.addRow("Number", QLabel(unit.number or "-"))
        self.code.setPlaceholderText("Your own number, e.g. from SAP")
        for label, w in (("Name", self.name), ("Org. number", self.code), ("Type", self.kind),
                         ("Part of", self.parent_unit), ("Risk owner", self.owner), ("LEI", self.lei),
                         ("Country", self.country), ("Also belongs to", self.nodes),
                         ("Description", self.description),
                         ("In effect from", self.effective)):
            if w is not None:
                self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "code": self.code.text().strip() or None,
                "organization_type": self.kind.currentData(), "parent_id": self.parent_unit.currentData(),
                "risk_owner_id": self.owner.currentData(), "lei": self.lei.text().strip() or None,
                "country": self.country.text().strip() or None,
                **({"dimension_node_ids": _checked(self.nodes)} if self.nodes is not None else {}),
                "description": self.description.toPlainText().strip() or None,
                "effective_date": self.effective.text().strip() or None}


class RiskDialog(BaseDialog):
    def __init__(self, svc: RiskService, risk: Optional[Risk] = None, unit_id: Optional[str] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Edit risk" if risk else "New risk", risk is not None, parent)
        self.svc = svc
        self.name = QLineEdit(risk.name if risk else "")
        self.unit = _unit_combo(svc, risk.business_unit_id if risk else unit_id)
        self.category = QComboBox()
        self.category.setEditable(True)
        self.category.addItem("")
        self.category.addItems(RISK_CATEGORIES)
        self.category.setCurrentText((risk.category or "") if risk else "")
        self.owner = _person_combo(svc, risk.owner_id if risk else None)
        self.description = QPlainTextEdit((risk.description or "") if risk else "")
        self.description.setFixedHeight(50)
        self.evidence = QLineEdit(_csv(risk.evidence_categories) if risk else "")
        self.evidence.setPlaceholderText("observed event categories that count for this risk, e.g. data breach")
        self.scenarios = QLineEdit(_csv(risk.scenario_ids) if risk else "")
        self.scenarios.setPlaceholderText("ids of the scenarios it describes, in the reference data, e.g. AA-1")
        self.source = QComboBox()
        self.source.addItem("(not given: counted as judgement)", None)
        for value, text in (("data", "Data (own incidents, loss data)"),
                            ("elicitation", "Structured expert judgement (calibrated experts)"),
                            ("judgement", "Judgement")):
            self.source.addItem(text, value)
        self.source.setCurrentIndex(max(0, self.source.findData(risk.estimate_source if risk else None)))
        self.source.setToolTip("Where the estimates come from. It sets how uncertain they are when the figures "
                               "are shown as ranges (data ×1.5, structured judgement ×2, judgement ×3).")
        own = (risk.estimate_uncertainty or {}) if risk else {}
        self.freq_unc, self.loss_unc = (_uncertainty_spin(own.get("frequency")), _uncertainty_spin(own.get("loss")))
        unc = QHBoxLayout()
        for text, w in (("Frequency ×", self.freq_unc), ("Loss ×", self.loss_unc)):
            unc.addWidget(QLabel(text))
            unc.addWidget(w)
        unc.addStretch(1)
        self.basis = QLineEdit(risk.estimate_basis or "" if risk else "")
        self.basis.setPlaceholderText("e.g. IT security workshop 2026, or DBIR 2026")
        self.basis.setToolTip("The expert, workshop or benchmark the estimates come from. Risks with the same "
                              "basis are wrong together when it is wrong, which widens the range of the total.")
        for label, w in (("Name", self.name), ("Organisation", self.unit), ("Risk type", self.category),
                         ("Risk owner", self.owner), ("Evidence categories", self.evidence),
                         ("Scenarios", self.scenarios), ("Source of the estimates", self.source),
                         ("Basis of the estimates", self.basis),
                         ("Own uncertainty", unc), ("Description", self.description)):
            self.form.addRow(label, w)

        events_box = QGroupBox("Events under this risk (optional)")
        ev = QVBoxLayout(events_box)
        self.events: list = [dict(e) for e in (risk.events if risk else [])]
        self.event_table = QTableWidget(0, 4)
        self.event_table.setHorizontalHeaderLabels(["Event", "Events a year", "Loss per event", "After controls"])
        self.event_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.event_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.event_table.verticalHeader().setVisible(False)
        self.event_table.horizontalHeader().setStretchLastSection(True)
        self.event_table.setFixedHeight(110)
        self.event_table.doubleClicked.connect(self.edit_event)
        ev.addWidget(self.event_table)
        row = QHBoxLayout()
        for text, slot in (("Add event", self.add_event), ("Edit", self.edit_event), ("Remove", self.remove_event)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        self.today = QCheckBox("The figures after controls are today's estimates (before controls follows from them)")
        self.today.setChecked(bool(risk and risk.estimates_after_controls))
        row.addStretch(1)
        ev.addLayout(row)
        ev.addWidget(self.today)
        self.derived = QLabel()
        self.derived.setWordWrap(True)
        ev.addWidget(self.derived)
        self.layout_.addWidget(events_box)
        self._treatment_box(risk)
        self._accountability_box(svc, risk)

        inherent = QGroupBox("Inherent risk (without controls)")
        self.inherent_box = inherent
        lay = QVBoxLayout(inherent)
        self.freq = FrequencyEditor()
        self.impact = ImpactEditor()
        lay.addWidget(self.freq)
        lay.addWidget(self.impact)
        self.layout_.addWidget(inherent)

        self.has_residual = QCheckBox("Controls change the estimate (residual risk)")
        self.layout_.addWidget(self.has_residual)
        self.residual_box = QGroupBox("Residual risk (after controls)")
        lay2 = QVBoxLayout(self.residual_box)
        self.res_freq = FrequencyEditor()
        self.res_impact = ImpactEditor()
        lay2.addWidget(self.res_freq)
        lay2.addWidget(self.res_impact)
        self.layout_.addWidget(self.residual_box)

        self.has_outage = QCheckBox("An event takes services down (costs us and our customers per hour)")
        self.layout_.addWidget(self.has_outage)
        self.outage_box = QGroupBox("Third parties and outage")
        lay3 = QVBoxLayout(self.outage_box)
        self.outage = ImpactEditor(caption="Outage duration", hours=True)
        self.res_outage = ImpactEditor(caption="After controls", hours=True)
        lay3.addWidget(self.outage)
        lay3.addWidget(self.res_outage)
        tp = QFormLayout()
        self.outage_share = QDoubleSpinBox()
        self.outage_share.setRange(1, 100)
        self.outage_share.setDecimals(0)
        self.outage_share.setSuffix(" %")
        self.outage_share.setValue(round(100 * (risk.outage_share if risk else 1.0)))
        self.outage_share.setToolTip("The share of the events that take the services down, e.g. 50% when a "
                                     "compromised supplier is also down in half of the cases")
        tp.addRow("Takes them down in", self.outage_share)
        self.services = _check_list(svc.list_services(), set(risk.service_ids) if risk else set(), height=80)
        self.suppliers = _check_list(svc.list_suppliers(), set(risk.supplier_ids) if risk else set(), height=80)
        tp.addRow("Disrupts services", self.services)
        tp.addRow("Comes from suppliers", self.suppliers)
        self.objectives = _check_list(svc.list_objectives(), set(risk.objective_ids) if risk else set(), height=70)
        tp.addRow("Threatens objectives", self.objectives)
        self.threats = _check_list(svc.list_threats(), set(risk.threat_ids) if risk else set(), height=70)
        self.weaknesses = _check_list(svc.list_weaknesses(), set(risk.weakness_ids) if risk else set(), height=70)
        tp.addRow("Comes from threats", self.threats)
        tp.addRow("Exploits weaknesses", self.weaknesses)
        tp.setRowVisible(self.threats, bool(self.threats.count()))
        tp.setRowVisible(self.weaknesses, bool(self.weaknesses.count()))
        lay3.addLayout(tp)
        self.layout_.addWidget(self.outage_box)

        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.preview.setTextFormat(Qt.RichText)
        self.layout_.addWidget(self.preview)

        # a method derives the estimates from its inputs, so changes made here would be lost
        self.from_method = bool(risk and risk.method and risk.method != QUANTITATIVE)
        if risk and self.from_method:
            text = (f"Assessed with {risk.method}: the estimates follow from the method's inputs and can't be changed "
                    "here. Change the inputs with Excel or the API.")
            active = [str(a.get("name")) for a in risk.method_adjustments.values() if not a.get("included")]
            if active:
                text += " The figures after controls include: " + ", ".join(active) + "."
            note = QLabel(text)
            note.setTextFormat(Qt.PlainText)
            note.setWordWrap(True)
            self.layout_.insertWidget(self.layout_.indexOf(inherent), note)

        if risk:
            self.freq.set_spec(risk.frequency)
            self.impact.set_spec(risk.impact)
            residual = bool(risk.residual_frequency or risk.residual_impact)
            self.has_residual.setChecked(residual)
            self.res_freq.set_spec(risk.residual_frequency or risk.frequency)
            self.res_impact.set_spec(risk.residual_impact or risk.impact)
        else:
            self.freq.set_spec({"type": "poisson", "rate": 0.5})
            self.res_freq.set_spec({"type": "poisson", "rate": 0.5})
        if risk and (risk.outage_hours or risk.residual_outage_hours):
            self.has_outage.setChecked(True)
            self.outage.set_spec(risk.outage_hours or risk.residual_outage_hours)
            self.res_outage.set_spec(risk.residual_outage_hours or risk.outage_hours)
        for editor in (self.outage, self.res_outage):
            editor.setEnabled(self.has_outage.isChecked())
        self.has_outage.toggled.connect(self._outage_toggled)
        for editor in (self.outage, self.res_outage):
            editor.changed.connect(self._update_preview)
        self.residual_box.setVisible(self.has_residual.isChecked())
        self.has_residual.toggled.connect(self._residual_toggled)
        for editor in (self.freq, self.impact, self.res_freq, self.res_impact):
            editor.changed.connect(self._update_preview)
        self._update_preview()
        if self.from_method:
            for widget in (inherent, self.has_residual, self.residual_box, events_box):
                widget.setEnabled(False)
        self._events_changed()
        self.finish()

    # -- what is done about it, and when it is looked at again ---------------------------------

    def _treatment_box(self, risk: Optional[Risk]) -> None:
        box = QGroupBox("Treatment and review")
        form = QFormLayout(box)
        self.treatment = QComboBox()
        for text, value in (("(not chosen)", None), ("Reduce it with controls", "MITIGATE"),
                            ("Accept it", "ACCEPT"), ("Transfer it (insurance, contract)", "TRANSFER"),
                            ("Avoid it (stop what causes it)", "AVOID")):
            self.treatment.addItem(text, value)
        self.treatment.setCurrentIndex(max(0, self.treatment.findData(risk.treatment if risk else None)))
        self.treatment.setToolTip("Choosing to accept is not an acceptance: record who accepted it on the "
                                  "Acceptances page. No figure depends on the choice.")
        self.treatment_reason = QLineEdit((risk.treatment_reason or "") if risk else "")
        self.last_reviewed = _date_edit(risk.last_reviewed if risk else None, "YYYY-MM-DD")
        self.next_review = _date_edit(risk.next_review if risk else None, "YYYY-MM-DD; empty: a year after the last")
        now = QPushButton("Reviewed today")
        now.clicked.connect(self._reviewed_today)
        last = QHBoxLayout()
        last.addWidget(self.last_reviewed, 1)
        last.addWidget(now)
        form.addRow("Treatment", self.treatment)
        form.addRow("Reason", self.treatment_reason)
        form.addRow("Last reviewed", last)
        form.addRow("Next review", self.next_review)
        self.layout_.addWidget(box)

    def _reviewed_today(self) -> None:
        self.last_reviewed.setText(date.today().isoformat())

    # -- owners in the structures and consequences that are not money -------------------------

    def _accountability_box(self, svc: RiskService, risk: Optional[Risk]) -> None:
        """Owners in the structures that place accountability, and consequences on the non-monetary scales."""
        dims = [d for d in svc.list_org_dimensions() if d.accountable]
        self.scale_list = svc.list_consequence_scales()
        self.owner_combos: Dict[str, QComboBox] = {}
        self.non_monetary = None
        if not dims and not self.scale_list:
            return
        box = QGroupBox("Accountability and consequences that are not money")
        lay = QVBoxLayout(box)
        if dims:
            form = QFormLayout()
            owners = risk.structure_owner_ids if risk else {}
            for d in dims:
                combo = _person_combo(svc, owners.get(d.id))
                combo.setItemText(0, "(from its place in the structure)")
                self.owner_combos[d.id] = combo
                form.addRow(f"Owner in {d.name}", combo)
            lay.addLayout(form)
        if self.scale_list:
            lay.addWidget(QLabel("Consequences that are not money (a level, in a share of the events):"))
            self.non_monetary = QTableWidget(0, 3)
            self.non_monetary.setHorizontalHeaderLabels(["Scale", "Level", "Share of events"])
            self.non_monetary.verticalHeader().setVisible(False)
            self.non_monetary.horizontalHeader().setStretchLastSection(True)
            self.non_monetary.setFixedHeight(100)
            lay.addWidget(self.non_monetary)
            row = QHBoxLayout()
            for text, slot in (("Add consequence", self.add_non_monetary), ("Remove", self.remove_non_monetary)):
                b = QPushButton(text)
                b.clicked.connect(slot)
                row.addWidget(b)
            row.addStretch(1)
            lay.addLayout(row)
            for e in (risk.non_monetary if risk else []):
                self._non_monetary_row(e["scale_id"], e["level"], e["probability"])
        self.layout_.addWidget(box)

    def _non_monetary_row(self, scale_id: Optional[str] = None, level: int = 1, probability: float = 0.1) -> None:
        assert self.non_monetary is not None
        i = self.non_monetary.rowCount()
        self.non_monetary.insertRow(i)
        scale = QComboBox()
        for sc in self.scale_list:
            scale.addItem(sc.name, sc.id)
        scale.setCurrentIndex(max(0, scale.findData(scale_id)))
        lvl = QSpinBox()
        lvl.setRange(1, 10)
        lvl.setValue(int(level))
        share = QDoubleSpinBox()
        share.setRange(0.1, 100)
        share.setDecimals(1)
        share.setSuffix(" %")
        share.setValue(float(probability) * 100)
        for col, w in enumerate((scale, lvl, share)):
            self.non_monetary.setCellWidget(i, col, w)

    def add_non_monetary(self) -> None:
        self._non_monetary_row()

    def remove_non_monetary(self) -> None:
        if self.non_monetary is not None and self.non_monetary.currentRow() >= 0:
            self.non_monetary.removeRow(self.non_monetary.currentRow())

    def _accountability_values(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if self.owner_combos:
            out["structure_owner_ids"] = {d: c.currentData() for d, c in self.owner_combos.items() if c.currentData()}
        if self.non_monetary is not None:
            t = self.non_monetary
            out["non_monetary"] = [{"scale_id": t.cellWidget(i, 0).currentData(), "level": t.cellWidget(i, 1).value(),
                                    "probability": round(t.cellWidget(i, 2).value() / 100, 6)}
                                   for i in range(t.rowCount())]
        return out

    # -- events ------------------------------------------------------------------------------

    def _events_changed(self) -> None:
        """Show the events; with events the risk's estimates follow from them and are not edited here."""
        from ..domain import events as risk_events
        from .widgets import describe_frequency, describe_impact
        self.event_table.setRowCount(len(self.events))
        for i, e in enumerate(self.events):
            loss = (" + ".join(c["name"] for c in e["consequences"]) if e.get("consequences")
                    else describe_impact(e.get("impact")))
            after = "yes" if e.get("residual_frequency") or e.get("residual_impact") else ""
            for col, text in enumerate((e["name"], describe_frequency(e["frequency"]), loss, after)):
                self.event_table.setItem(i, col, QTableWidgetItem(text))
        derived = bool(self.events) and not self.from_method
        # with events the risk's estimates follow from them: the editors keep them (for the preview), hidden
        self.inherent_box.setVisible(not derived)
        self.has_residual.setVisible(not derived)
        self.derived.setVisible(derived)
        if derived:
            try:
                specs = risk_events.derive(risk_events.check(self.events))
            except ValueError as e:
                self.preview.setText(f"<span style='color:#b91c1c'>{html.escape(tr(str(e)))}</span>")
                return
            self.freq.set_spec(specs["frequency"])
            self.impact.set_spec(specs["impact"])
            self.has_residual.setChecked(specs["residual_frequency"] is not None)
            if specs["residual_frequency"] is not None:
                self.res_freq.set_spec(specs["residual_frequency"])
                self.res_impact.set_spec(specs["residual_impact"])
            self.residual_box.setVisible(False)
            self.derived.setText(f"The risk's estimate follows from its events: {describe_frequency(specs['frequency'])}"
                                 " in all, each with its own loss per event.")
        else:
            self.residual_box.setVisible(self.has_residual.isChecked())
        self._update_preview()

    def add_event(self) -> None:
        d = EventDialog(self.svc, parent=self)
        if d.exec():
            self.events.append(d.values())
            self._events_changed()

    def edit_event(self, *_: Any) -> None:
        row = self.event_table.currentRow()
        if row < 0:
            return
        d = EventDialog(self.svc, self.events[row], parent=self)
        if d.exec():
            self.events[row] = d.values()
            self._events_changed()

    def remove_event(self) -> None:
        row = self.event_table.currentRow()
        if row < 0:
            return
        removed = self.events.pop(row)
        if not self.events:  # the risk's own estimates again: start from the last event's
            self.freq.set_spec(removed["frequency"])
            if removed.get("impact") and removed["impact"].get("dist") != "sum":
                self.impact.set_spec(removed["impact"])
        self._events_changed()

    def _outage_toggled(self, on: bool) -> None:
        self.outage.setEnabled(on)
        self.res_outage.setEnabled(on)
        self._update_preview()

    def _residual_toggled(self, on: bool) -> None:
        self.residual_box.setVisible(on)
        self._update_preview()
        self.adjustSize()

    def _score_text(self, label: str, freq: Dict[str, Any], impact: Dict[str, Any]) -> str:
        try:
            if self.has_outage.isChecked():  # incl. what the outage costs the linked services and customers
                v = self.values()
                probe = Risk(name="preview", business_unit_id=v["business_unit_id"] or "", frequency=freq,
                             impact=impact, service_ids=v["service_ids"], supplier_ids=v["supplier_ids"],
                             outage_hours=self.res_outage.spec() if label == "Residual" else self.outage.spec())
                impact = self.svc.risk_severity(probe, False)
            s = risk_model.risk_scores(freq, impact, self.svc.scoring.likelihood_bands, self.svc.scoring.impact_bands)
        except (ValueError, TypeError) as e:
            return f"<b>{label}:</b> <span style='color:#b91c1c'>{html.escape(tr(str(e)))}</span>"
        color = LEVEL_COLORS.get(s["level"], "#eee")
        return (f"<b>{label}:</b> <span style='background:{color}'>&nbsp;{s['score']} ({s['likelihood']} × "
                f"{s['impact']}) {s['level']}&nbsp;</span> &nbsp; expected loss {money(s['expected_annual_loss'])} "
                f"/ year, {s['annual_probability'] * 100:.0f}% chance of at least one event")

    def _update_preview(self) -> None:
        lines = [self._score_text("Inherent", self.freq.spec(), self.impact.spec())]
        if self.has_residual.isChecked():
            lines.append(self._score_text("Residual", self.res_freq.spec(), self.res_impact.spec()))
        self.preview.setText("<br>".join(lines))

    def values(self) -> Dict[str, Any]:
        residual = self.has_residual.isChecked()
        estimates: Dict[str, Any] = {} if self.from_method else {
            "frequency": self.freq.spec(),
            "impact": self.impact.spec(),
            "residual_frequency": self.res_freq.spec() if residual else None,
            "residual_impact": self.res_impact.spec() if residual else None,
        }
        if not self.from_method:
            if self.events:  # the estimates follow from the events
                estimates = {"frequency": None, "impact": None, "events": self.events}
            else:
                estimates["events"] = []
            estimates["estimates_after_controls"] = self.today.isChecked()
        return {
            "name": self.name.text(),
            "business_unit_id": self.unit.currentData(),
            "category": self.category.currentText().strip() or None,
            "owner_id": self.owner.currentData(),
            "description": self.description.toPlainText().strip() or None,
            **estimates,
            "service_ids": _checked(self.services),
            "supplier_ids": _checked(self.suppliers), "evidence_categories": _split(self.evidence.text()),
            "scenario_ids": _split(self.scenarios.text()),
            "estimate_source": self.source.currentData(),
            "estimate_basis": self.basis.text().strip() or None,
            "estimate_uncertainty": {k: w.value() for k, w in (("frequency", self.freq_unc), ("loss", self.loss_unc))
                                     if w.value() > 1.0},
            "objective_ids": _checked(self.objectives),
            "threat_ids": _checked(self.threats), "weakness_ids": _checked(self.weaknesses),
            **self._accountability_values(),
            "treatment": self.treatment.currentData(),
            "treatment_reason": self.treatment_reason.text().strip() or None,
            "last_reviewed": self.last_reviewed.text().strip() or None,
            "next_review": self.next_review.text().strip() or None,
            "outage_hours": self.outage.spec() if self.has_outage.isChecked() else None,
            "residual_outage_hours": (self.res_outage.spec() if self.has_outage.isChecked()
                                      and self.res_outage.spec() != self.outage.spec() else None),
            "outage_share": self.outage_share.value() / 100 if self.has_outage.isChecked() else 1.0,
        }


class ScaleDialog(BaseDialog):
    """A scale for consequences that are not money: a description of each level and what avoiding it is worth."""

    def __init__(self, svc: RiskService, scale: Optional[Any] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit scale" if scale else "New scale", scale is not None, parent)
        self.name = QLineEdit(scale.name if scale else "")
        self.name.setPlaceholderText("e.g. safety, reputation, environment")
        self.description = QLineEdit((scale.description or "") if scale else "")
        self.levels = QPlainTextEdit("\n".join(scale.levels) if scale else "")
        self.levels.setPlaceholderText("One level per line, the lowest first")
        self.levels.setFixedHeight(110)
        self.base = QDoubleSpinBox()
        self.base.setRange(0.01, 1e12)
        self.base.setDecimals(0)
        self.base.setGroupSeparatorShown(True)
        self.base.setValue(scale.base_amount if scale else 100_000)
        self.factor = QDoubleSpinBox()
        self.factor.setRange(1.0, 100)
        self.factor.setDecimals(2)
        self.factor.setValue(scale.factor if scale else 3.0)
        for label, w in (("Name", self.name), ("Description", self.description), ("Levels", self.levels),
                         ("Amount to avoid level 1", self.base), ("Times more per level", self.factor)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text().strip(), "description": self.description.text().strip() or None,
                "levels": [t.strip() for t in self.levels.toPlainText().splitlines() if t.strip()],
                "base_amount": self.base.value(), "factor": self.factor.value()}


class ConsequenceDialog(BaseDialog):
    """One consequence of an event: a named loss that comes with it (e.g. recovery, lost revenue, a fine)."""

    def __init__(self, svc: RiskService, consequence: Optional[Dict[str, Any]] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Consequence", False, parent)
        self.name = QLineEdit((consequence or {}).get("name", ""))
        self.name.setPlaceholderText("e.g. recovery, lost revenue, fine")
        self.impact = ImpactEditor(caption="Loss")
        if consequence:
            self.impact.set_spec(consequence["impact"])
        self.share = QDoubleSpinBox()
        self.share.setRange(1, 100)
        self.share.setDecimals(0)
        self.share.setSuffix(" %")
        self.share.setValue(round(100 * float((consequence or {}).get("probability", 1))))
        self.share.setToolTip("The share of the events where this consequence happens too, e.g. 30% of the "
                              "ransomware attacks also leak data. 100% when it always happens.")
        self.form.addRow("Name", self.name)
        self.form.addRow("Happens in", self.share)
        self.layout_.addWidget(self.impact)
        self.finish()

    def values(self) -> Dict[str, Any]:
        out = {"name": self.name.text().strip(), "impact": self.impact.spec()}
        if self.share.value() < 100:
            out["probability"] = self.share.value() / 100
        return out


class EventDialog(BaseDialog):
    """
    One kind of event under a risk: how often it happens and what one costs - a single loss, or the
    sum of its consequences - before controls, and optionally after them.
    """

    def __init__(self, svc: RiskService, event: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None):
        self.svc = svc
        super().__init__("Edit event" if event else "New event", False, parent)
        e = event or {}
        self.event_id = e.get("id")
        self.name = QLineEdit(e.get("name", ""))
        self.name.setPlaceholderText("e.g. phishing, stolen laptop, insider")
        self.description = QPlainTextEdit(e.get("description", ""))
        self.description.setFixedHeight(44)
        self.form.addRow("Name", self.name)
        self.form.addRow("Description", self.description)
        box = QGroupBox("Before controls")
        lay = QVBoxLayout(box)
        self.freq = FrequencyEditor()
        self.freq.set_spec(e.get("frequency") or {"type": "poisson", "rate": 0.5})
        self.impact = ImpactEditor()
        if e.get("impact") and not e.get("consequences"):
            self.impact.set_spec(e["impact"])
        lay.addWidget(self.freq)
        lay.addWidget(self.impact)
        lay.addWidget(QLabel("Consequences (their losses are added up; they replace the loss above):"))
        self.consequences: list = [dict(c) for c in e.get("consequences") or []]
        self.consequence_list = QListWidget()
        self.consequence_list.setFixedHeight(80)
        self.consequence_list.itemDoubleClicked.connect(self.edit_consequence)
        lay.addWidget(self.consequence_list)
        row = QHBoxLayout()
        for text, slot in (("Add consequence", self.add_consequence), ("Edit", self.edit_consequence),
                           ("Remove", self.remove_consequence)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)
        self.layout_.addWidget(box)
        self.has_residual = QCheckBox("Controls change this event's figures (after controls)")
        self.has_residual.setChecked(bool(e.get("residual_frequency") or e.get("residual_impact")))
        self.layout_.addWidget(self.has_residual)
        self.residual_box = QGroupBox("After controls")
        lay2 = QVBoxLayout(self.residual_box)
        self.res_freq = FrequencyEditor()
        self.res_freq.set_spec(e.get("residual_frequency") or e.get("frequency") or {"type": "poisson", "rate": 0.5})
        self.res_impact = ImpactEditor()
        residual_impact = e.get("residual_impact") or (None if e.get("consequences") else e.get("impact"))
        if residual_impact:
            self.res_impact.set_spec(residual_impact)
        lay2.addWidget(self.res_freq)
        lay2.addWidget(self.res_impact)
        self.layout_.addWidget(self.residual_box)
        self.residual_box.setVisible(self.has_residual.isChecked())
        self.has_residual.toggled.connect(self.residual_box.setVisible)
        self._show_consequences()
        self.finish()

    def _show_consequences(self) -> None:
        from .widgets import describe_impact
        self.consequence_list.clear()
        for c in self.consequences:
            share = f" ({tr('in {}% of the events'.format(round(100 * c['probability'])))})" \
                if c.get("probability", 1) < 1 else ""
            self.consequence_list.addItem(f"{c['name']}: {describe_impact(c['impact'])}{share}")
        self.impact.setEnabled(not self.consequences)

    def add_consequence(self) -> None:
        d = ConsequenceDialog(self.svc, parent=self)
        if d.exec():
            self.consequences.append(d.values())
            self._show_consequences()

    def edit_consequence(self, *_: Any) -> None:
        row = self.consequence_list.currentRow()
        if row < 0:
            return
        d = ConsequenceDialog(self.svc, self.consequences[row], parent=self)
        if d.exec():
            self.consequences[row] = d.values()
            self._show_consequences()

    def remove_consequence(self) -> None:
        row = self.consequence_list.currentRow()
        if row >= 0:
            del self.consequences[row]
            self._show_consequences()

    def values(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"name": self.name.text().strip(), "frequency": self.freq.spec()}
        if self.event_id:
            out["id"] = self.event_id
        if self.description.toPlainText().strip():
            out["description"] = self.description.toPlainText().strip()
        if self.consequences:
            out["consequences"] = self.consequences
        else:
            out["impact"] = self.impact.spec()
        if self.has_residual.isChecked():
            out["residual_frequency"] = self.res_freq.spec()
            out["residual_impact"] = self.res_impact.spec()
        return out


class ControlDialog(BaseDialog):
    def __init__(self, svc: RiskService, control: Optional[Control] = None, unit_id: Optional[str] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Edit control" if control else "New control", control is not None, parent)
        self.name = QLineEdit(control.name if control else "")
        self.unit = _unit_combo(svc, control.business_unit_id if control else unit_id)
        self.kind = QComboBox()
        for t in CONTROL_TYPES:
            self.kind.addItem(title(t), t)
        self.kind.setCurrentIndex(self.kind.findData(control.control_type if control else "PREVENTIVE"))
        self.status = QComboBox()
        for t in IMPLEMENTATION_STATUSES:
            self.status.addItem(title(t), t)
        self.status.setCurrentIndex(self.status.findData(control.implementation_status if control else "PLANNED"))
        self.rating = QSpinBox()
        self.rating.setRange(0, 5)
        self.rating.setSpecialValueText("Not rated")
        self.rating.setValue((control.effectiveness_rating or 0) if control else 0)
        self.owner = _person_combo(svc, control.owner_id if control else None)
        self.description = QPlainTextEdit((control.description or "") if control else "")
        self.description.setFixedHeight(50)
        self.risks = QListWidget()
        self.risks.setFixedHeight(140)
        units = {u.id: u.name for u in svc.list_business_units()}
        linked = set(control.risk_ids) if control else set()
        for r in svc.list_risks():
            item = QListWidgetItem(f"{r.name}  ({units.get(r.business_unit_id, '?')})")
            item.setData(Qt.UserRole, r.id)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if r.id in linked else Qt.Unchecked)
            self.risks.addItem(item)
        c = control
        self.impl_cost = QLineEdit("" if not c or c.implementation_cost is None else f"{c.implementation_cost:g}")
        self.impl_cost.setPlaceholderText("one-off")
        self.annual_cost = QLineEdit("" if not c or c.annual_cost is None else f"{c.annual_cost:g}")
        self.annual_cost.setPlaceholderText("per year: licences, staff, service")
        self.lifetime = QDoubleSpinBox()
        self.lifetime.setRange(0.5, 30)
        self.lifetime.setValue(c.lifetime_years if c else 3.0)
        self.lifetime.setSuffix(" years")
        self.freq_red = QSpinBox()
        self.freq_red.setRange(0, 99)
        self.freq_red.setSuffix(" %")
        self.freq_red.setValue(round((c.frequency_reduction or 0) * 100) if c else 0)
        self.freq_red.setToolTip("Share of the events it prevents")
        self.impact_red = QSpinBox()
        self.impact_red.setRange(0, 99)
        self.impact_red.setSuffix(" %")
        self.impact_red.setValue(round((c.impact_reduction or 0) * 100) if c else 0)
        self.impact_red.setToolTip("Share of the loss per event it removes (also shortens outages)")
        self.detection = _hours(c.detection_hours if c else None)
        self.detection.setToolTip("A detective control: how soon it detects an incident, when it works")
        self.response = _hours(c.response_hours if c else None)
        self.response.setToolTip("A corrective control: how soon the incident is contained and the service restored "
                                 "once detected. With a time to detect, it limits how long the outages of its risks "
                                 "last (Controls > Detection and response)")
        self.in_place = QSpinBox()
        self.in_place.setRange(0, 100)
        self.in_place.setSuffix(" %")
        self.in_place.setSpecialValueText("Not in place")
        self.in_place.setValue(round((c.in_place or 0) * 100) if c else 0)
        self.in_place.setToolTip("For a control that is not implemented yet: how much of it works today "
                                 "(today's estimates already include that part)")
        names = {r.id: r.name for r in svc.list_risks()}
        chosen = set(c.event_ids) if c else set()
        self.events = QListWidget()
        self.events.setFixedHeight(90)
        for r in svc.list_risks():
            for e in r.events or []:
                item = QListWidgetItem(f"{names[r.id]}: {e['name']}")
                item.setData(Qt.UserRole, e["id"])
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if e["id"] in chosen else Qt.Unchecked)
                self.events.addItem(item)
        self.events.setToolTip("Acts only on the checked events of a risk; on all its events if none of them is checked")
        self.today = QLabel()
        self.today.setWordWrap(True)
        self.refs = QLineEdit(_csv(c.iso_refs) if c else "")
        self.refs.setPlaceholderText("e.g. A.8.8, A.12.6.1, CIS 7.1, GDPR Art. 32")
        self.refs.setToolTip("The controls of your frameworks it meets: ISO 27001 (2022 or 2013), CIS, GDPR or your "
                             "own catalogue, separated by commas. Compared with the stored catalogues in "
                             "Framework coverage (docs/FRAMEWORKS.md).")
        self.mitigations = QLineEdit(_csv(c.attack_mitigation_ids) if c else "")
        self.mitigations.setPlaceholderText("ATT&CK mitigations it implements, e.g. M1032, M1017")
        self.techniques = QLineEdit(_csv(c.technique_ids) if c else "")
        self.techniques.setPlaceholderText("ATT&CK techniques it stops directly, e.g. T1110")
        self.techniques.setToolTip("Only for the coverage view (Threats); its effect on the figures is set above. "
                                   + ATTACK_NOTE)
        for label, w in (("Name", self.name), ("Organisation", self.unit), ("Type", self.kind),
                         ("Implementation", self.status), ("Effectiveness (1-5)", self.rating),
                         ("Owner", self.owner), ("Description", self.description),
                         ("Mitigates these risks", self.risks), ("Only these events", self.events),
                         ("Implementation cost", self.impl_cost),
                         ("Annual cost", self.annual_cost), ("Lifetime", self.lifetime),
                         ("Prevents events", self.freq_red), ("Reduces loss per event", self.impact_red),
                         ("Detects within", self.detection), ("Responds within", self.response),
                         ("In place today", self.in_place), ("Today vs fully in place", self.today),
                         ("Framework references", self.refs),
                         ("ATT&CK mitigations", self.mitigations), ("ATT&CK techniques", self.techniques)):
            self.form.addRow(label, w)
        for spin in (self.freq_red, self.impact_red, self.in_place):
            spin.valueChanged.connect(self._show_today)
        self.status.currentIndexChanged.connect(self._show_today)
        if not self.events.count():
            self.form.setRowVisible(self.events, False)
        self._show_today()
        self.finish()

    def _show_today(self, *_: Any) -> None:
        """What the control does today and when it is fully in place."""
        full = (self.freq_red.value(), self.impact_red.value())
        share = 1.0 if self.status.currentData() == "IMPLEMENTED" else self.in_place.value() / 100
        now = tuple(round(v * share) for v in full)
        self.in_place.setEnabled(self.status.currentData() != "IMPLEMENTED")
        self.today.setText(f"Today: prevents {now[0]}% of events and {now[1]}% of the loss per event.   "
                           f"Fully in place: {full[0]}% and {full[1]}%.")

    def values(self) -> Dict[str, Any]:
        risk_ids = [self.risks.item(i).data(Qt.UserRole) for i in range(self.risks.count())
                    if self.risks.item(i).checkState() == Qt.Checked]
        return {"name": self.name.text(), "business_unit_id": self.unit.currentData(),
                "control_type": self.kind.currentData(), "implementation_status": self.status.currentData(),
                "effectiveness_rating": self.rating.value() or None, "owner_id": self.owner.currentData(),
                "description": self.description.toPlainText().strip() or None, "risk_ids": risk_ids,
                "implementation_cost": _float(self.impl_cost), "annual_cost": _float(self.annual_cost),
                "lifetime_years": self.lifetime.value(),
                "frequency_reduction": self.freq_red.value() / 100 or None,
                "impact_reduction": self.impact_red.value() / 100 or None,
                "in_place": (self.in_place.value() / 100 or None)
                if self.status.currentData() != "IMPLEMENTED" else None,
                "detection_hours": _float(self.detection), "response_hours": _float(self.response),
                "event_ids": _checked(self.events),
                "iso_refs": _split(self.refs.text()),
                "attack_mitigation_ids": _split(self.mitigations.text()),
                "technique_ids": _split(self.techniques.text())}



def _check_list(items, linked, label=lambda x: x.name, height=110) -> QListWidget:
    lst = QListWidget()
    lst.setFixedHeight(height)
    for x in items:
        item = QListWidgetItem(label(x))
        item.setData(Qt.UserRole, getattr(x, "id", x))
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if getattr(x, "id", x) in linked else Qt.Unchecked)
        lst.addItem(item)
    return lst


def _checked(lst: QListWidget) -> list:
    return [lst.item(i).data(Qt.UserRole) for i in range(lst.count()) if lst.item(i).checkState() == Qt.Checked]


def _enum_combo(values, selected) -> QComboBox:
    combo = QComboBox()
    for v in values:
        combo.addItem(title(v), v)
    combo.setCurrentIndex(max(0, combo.findData(selected)))
    return combo


def _csv(values) -> str:
    return ", ".join(values or [])


def _split(text: str) -> list:
    return [x.strip() for x in text.split(",") if x.strip()]


def _hours(value) -> QLineEdit:
    w = QLineEdit("" if value is None else f"{value:g}")
    w.setPlaceholderText("hours")
    return w


def _float(w: QLineEdit):
    text = w.text().strip().replace(",", ".").replace(" ", "")
    return float(text) if text else None


class SupplierDialog(BaseDialog):
    def __init__(self, svc: RiskService, supplier: Optional[Supplier] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit supplier" if supplier else "New supplier", supplier is not None, parent)
        s = supplier
        self.name = QLineEdit(s.name if s else "")
        self.tier = _enum_combo(SUPPLIER_TIERS, s.tier if s else "STANDARD")
        self.country = QLineEdit((s.country or "") if s else "")
        self.owner = _person_combo(svc, s.owner_id if s else None)
        self.contract_start = QLineEdit((s.contract_start or "") if s else "")
        self.contract_end = QLineEdit((s.contract_end or "") if s else "")
        self.next_review = QLineEdit((s.next_review or "") if s else "")
        for w in (self.contract_start, self.contract_end, self.next_review):
            w.setPlaceholderText("YYYY-MM-DD")
        self.personal = QCheckBox("Processes personal data")
        self.personal.setChecked(bool(s and s.processes_personal_data))
        self.exit_plan = QCheckBox("Exit plan in place")
        self.exit_plan.setChecked(bool(s and s.exit_plan))
        self.exit_weeks = QLineEdit("" if not s or s.exit_weeks is None else f"{s.exit_weeks:g}")
        self.exit_weeks.setPlaceholderText("weeks it takes to leave")
        self.exit_cost = QLineEdit("" if not s or s.exit_cost is None else f"{s.exit_cost:g}")
        self.exit_cost.setPlaceholderText("what leaving costs")
        self.exit_alternative = QLineEdit((s.exit_alternative or "") if s else "")
        self.exit_alternative.setPlaceholderText("where to, e.g. another provider or in-house")
        self.exit_tested = QLineEdit((s.exit_tested or "") if s else "")
        self.exit_tested.setPlaceholderText("YYYY-MM-DD, when it was last tested")
        self.locations = QLineEdit(_csv(s.data_locations) if s else "")
        self.locations.setPlaceholderText("e.g. DK, EU")
        self.certs = QLineEdit(_csv(s.certifications) if s else "")
        self.certs.setPlaceholderText("e.g. ISO 27001, ISAE 3402")
        self.subs = _check_list([x for x in svc.list_suppliers() if not s or x.id != s.id],
                                set(s.subcontractor_ids) if s else set())
        self.lei = QLineEdit((s.lei or "") if s else "")
        self.company_number = QLineEdit((s.company_number or "") if s else "")
        self.company_number.setPlaceholderText("e.g. CVR")
        self.parent_company = QLineEdit((s.parent_company or "") if s else "")
        self.description = QPlainTextEdit((s.description or "") if s else "")
        self.description.setFixedHeight(50)
        for label, w in (("Name", self.name), ("Tier", self.tier), ("Country", self.country),
                         ("Relationship owner", self.owner), ("Contract start", self.contract_start),
                         ("Contract end", self.contract_end), ("Next review", self.next_review),
                         ("", self.personal), ("Data locations", self.locations),
                         ("Certifications / reports", self.certs), ("", self.exit_plan),
                         ("Exit time", self.exit_weeks), ("Exit cost", self.exit_cost),
                         ("Exit to", self.exit_alternative), ("Exit plan tested", self.exit_tested),
                         ("Its subcontractors", self.subs), ("LEI", self.lei), ("Company number", self.company_number),
                         ("Ultimate parent", self.parent_company), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "tier": self.tier.currentData(),
                "country": self.country.text().strip() or None, "owner_id": self.owner.currentData(),
                "contract_start": self.contract_start.text().strip() or None,
                "contract_end": self.contract_end.text().strip() or None,
                "next_review": self.next_review.text().strip() or None,
                "processes_personal_data": self.personal.isChecked(), "exit_plan": self.exit_plan.isChecked(),
                "exit_weeks": _float(self.exit_weeks), "exit_cost": _float(self.exit_cost),
                "exit_alternative": self.exit_alternative.text().strip() or None,
                "exit_tested": self.exit_tested.text().strip() or None,
                "data_locations": _split(self.locations.text()), "certifications": _split(self.certs.text()),
                "subcontractor_ids": _checked(self.subs), "lei": self.lei.text().strip() or None,
                "company_number": self.company_number.text().strip() or None,
                "parent_company": self.parent_company.text().strip() or None,
                "description": self.description.toPlainText().strip() or None}


class ServiceDialog(BaseDialog):
    def __init__(self, svc: RiskService, service: Optional[Service] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit service" if service else "New service", service is not None, parent)
        s = service
        self.name = QLineEdit(s.name if s else "")
        self.unit = _unit_combo(svc, s.business_unit_id if s else None)
        self.criticality = _enum_combo(SERVICE_CRITICALITIES, s.criticality if s else "MEDIUM")
        self.owner = _person_combo(svc, s.owner_id if s else None)
        self.rto = _hours(s.rto_hours if s else None)
        self.rpo = _hours(s.rpo_hours if s else None)
        self.cost = QLineEdit("" if not s or s.outage_cost_per_hour is None else f"{s.outage_cost_per_hour:g}")
        self.cost.setPlaceholderText("our own cost per hour while it is down")
        self.suppliers = _check_list(svc.list_suppliers(), set(s.supplier_ids) if s else set())
        self.backups = _check_list(svc.list_suppliers(), set(s.redundant_supplier_ids) if s else set(), height=70)
        self.backups.setToolTip("Of the suppliers it depends on, those that back each other up: the service keeps "
                                "running when one of them fails, after the failover time. A subcontractor they share "
                                "takes them all down.")
        self._supplier_names = {x.id: x.name for x in svc.list_suppliers()}
        self.groups = QLineEdit("; ".join(", ".join(self._supplier_names.get(i, i) for i in g)
                                          for g in (s.redundancy_groups if s else [])))
        self.groups.setPlaceholderText("e.g. Net X, Net Y; Power A, Power B")
        self.groups.setToolTip("More groups of suppliers that back each other up, by name: commas within a group, "
                               "semicolons between groups. A supplier is only replaced by one of its own group.")
        self.failover = _hours(s.failover_hours if s else None)
        self.failover_fails = QDoubleSpinBox()
        self.failover_fails.setRange(-1, 100)
        self.failover_fails.setDecimals(1)
        self.failover_fails.setSuffix(" %")
        self.failover_fails.setSpecialValueText("not set")
        self.failover_fails.setValue(100 * s.failover_failure if s and s.failover_failure is not None else -1)
        self.failover_fails.setToolTip("How often the switch to a backup does not work when it is needed: the same "
                                       "cause hits the backup too, or the switch was never tested. The outage then "
                                       "lasts its full time. Not set: the failover is taken to always work.")
        self.tolerance = _hours(s.tolerance_hours if s else None)
        self.tolerance.setToolTip("How long it may be down: the maximum tolerable disruption (DORA's impact "
                                  "tolerance). Impact tolerance on the Third parties page shows how likely an "
                                  "outage beyond it is.")
        self.accepted = QDoubleSpinBox()
        self.accepted.setRange(0, 99)
        self.accepted.setDecimals(1)
        self.accepted.setSuffix(" %")
        self.accepted.setSpecialValueText("not set")
        self.accepted.setValue(100 * (s.tolerance_probability or 0) if s else 0)
        self.accepted.setToolTip("The chance a year of an outage beyond the tolerance that is accepted")
        self.assets = _check_list(svc.list_assets(), set(s.asset_ids) if s else set(), height=90)
        self.description = QPlainTextEdit((s.description or "") if s else "")
        self.description.setFixedHeight(50)
        self.ict_type = QLineEdit((s.ict_service_type or "") if s else "")
        self.ict_type.setPlaceholderText("e.g. Software as a service (SaaS)")
        self.locations = QLineEdit(_csv(s.data_locations) if s else "")
        self.locations.setPlaceholderText("where its data is stored and processed, e.g. DK, DE")
        for label, w in (("Name", self.name), ("Delivered by", self.unit), ("Criticality", self.criticality),
                         ("ICT service type", self.ict_type), ("Data locations", self.locations),
                         ("Owner", self.owner), ("Recovery time (RTO)", self.rto),
                         ("Recovery point (RPO)", self.rpo), ("Outage cost per hour", self.cost),
                         ("Depends on suppliers", self.suppliers),
                         ("Of these, back each other up", self.backups), ("More backup groups", self.groups),
                         ("Failover time", self.failover), ("Failover fails in", self.failover_fails),
                         ("Impact tolerance", self.tolerance), ("Accepted chance a year beyond it", self.accepted),
                         ("Runs on assets", self.assets), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "business_unit_id": self.unit.currentData(),
                "criticality": self.criticality.currentData(), "owner_id": self.owner.currentData(),
                "rto_hours": _float(self.rto), "rpo_hours": _float(self.rpo),
                "outage_cost_per_hour": _float(self.cost),
                "supplier_ids": _checked(self.suppliers), "asset_ids": _checked(self.assets),
                "redundant_supplier_ids": _checked(self.backups), "redundancy_groups": self._groups(),
                "failover_hours": _float(self.failover),
                "failover_failure": (self.failover_fails.value() / 100 if self.failover_fails.value() >= 0
                                     else None),
                "tolerance_hours": _float(self.tolerance),
                "tolerance_probability": (self.accepted.value() / 100 if self.accepted.value() > 0
                                          and _float(self.tolerance) else None),
                "ict_service_type": self.ict_type.text().strip() or None,
                "data_locations": _split(self.locations.text()),
                "description": self.description.toPlainText().strip() or None}

    def _groups(self) -> List[List[str]]:
        by_name = {n.strip().lower(): i for i, n in self._supplier_names.items()}
        groups = []
        for part in self.groups.text().split(";"):
            names = _split(part)
            if not names:
                continue
            unknown = [n for n in names if n.lower() not in by_name]
            if unknown:
                raise ValidationError("No supplier is called " + ", ".join(unknown))
            groups.append([by_name[n.lower()] for n in names])
        return groups


class CustomerDialog(BaseDialog):
    def __init__(self, svc: RiskService, customer: Optional[Customer] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit customer" if customer else "New customer", customer is not None, parent)
        c = customer
        self.name = QLineEdit(c.name if c else "")
        self.sector = QComboBox()
        self.sector.setEditable(True)
        self.sector.addItems(["", "municipal", "public", "energy", "finance", "health", "transport", "private"])
        self.sector.setCurrentText((c.sector or "") if c else "")
        self.regulations = _check_list(REGULATIONS, set(c.regulations) if c else set(),
                                       label=lambda r: r.replace("_", " "), height=90)
        self.critical = QCheckBox("Our services support a critical or important function (DORA)")
        self.critical.setChecked(bool(c and c.critical_function))
        self.services = _check_list(svc.list_services(), set(c.service_ids) if c else set(), height=90)
        self.owner = _person_combo(svc, c.account_owner_id if c else None)
        self.value = QLineEdit("" if not c or c.contract_value is None else f"{c.contract_value:g}")
        self.value.setPlaceholderText("per year")
        self.contract_end = QLineEdit((c.contract_end or "") if c else "")
        self.contract_end.setPlaceholderText("YYYY-MM-DD")
        self.notify = _hours(c.notification_hours if c else None)
        self.audit = QCheckBox("Audit rights")
        self.audit.setChecked(bool(c and c.audit_rights))
        self.exit = QCheckBox("Exit support")
        self.exit.setChecked(bool(c and c.exit_support))
        self.notes = QPlainTextEdit((c.notes or "") if c else "")
        self.notes.setFixedHeight(50)
        self.penalty = QLineEdit("" if not c or c.penalty_per_hour is None else f"{c.penalty_per_hour:g}")
        self.penalty.setPlaceholderText("per hour of outage")
        self.grace = _hours(c.penalty_grace_hours if c else None)
        self.grace.setPlaceholderText("hours before the penalty starts")
        self.cap = QLineEdit("" if not c or c.penalty_cap is None else f"{c.penalty_cap:g}")
        self.cap.setPlaceholderText("maximum per outage (empty = no cap)")
        self.annual_cap = QLineEdit("" if not c or c.penalty_annual_cap is None else f"{c.penalty_annual_cap:g}")
        self.annual_cap.setPlaceholderText("maximum a year, over all outages (empty = no cap)")
        for label, w in (("Name", self.name), ("Sector", self.sector), ("Regulation", self.regulations),
                         ("", self.critical), ("Uses services", self.services), ("Account owner", self.owner),
                         ("Contract value", self.value), ("Contract end", self.contract_end),
                         ("Notify incidents within", self.notify), ("Contract grants", self.audit),
                         ("", self.exit), ("Penalty", self.penalty), ("Penalty after", self.grace),
                         ("Penalty cap", self.cap), ("Penalty cap a year", self.annual_cap), ("Notes", self.notes)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "sector": self.sector.currentText().strip() or None,
                "regulations": _checked(self.regulations), "critical_function": self.critical.isChecked(),
                "service_ids": _checked(self.services), "account_owner_id": self.owner.currentData(),
                "contract_value": _float(self.value), "contract_end": self.contract_end.text().strip() or None,
                "notification_hours": _float(self.notify), "audit_rights": self.audit.isChecked(),
                "exit_support": self.exit.isChecked(), "notes": self.notes.toPlainText().strip() or None,
                "penalty_per_hour": _float(self.penalty), "penalty_grace_hours": _float(self.grace),
                "penalty_cap": _float(self.cap), "penalty_annual_cap": _float(self.annual_cap)}


def _risk_combo(svc: RiskService, selected: Optional[str]) -> QComboBox:
    combo = QComboBox()
    for r in sorted(svc.list_risks(), key=lambda r: r.name):
        combo.addItem(r.name, r.id)
    if selected:
        combo.setCurrentIndex(max(0, combo.findData(selected)))
    return combo


class CorrelationDialog(BaseDialog):
    """Two risks and how strongly their bad years come together."""

    def __init__(self, svc: RiskService, corr: Optional[Correlation] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit correlation" if corr else "New correlation", corr is not None, parent)
        self.risk_a = _risk_combo(svc, corr.risk_a_id if corr else None)
        self.risk_b = _risk_combo(svc, corr.risk_b_id if corr else None)
        if not corr and self.risk_b.count() > 1:
            self.risk_b.setCurrentIndex(1)
        self.coefficient = QDoubleSpinBox()
        self.coefficient.setRange(-0.99, 0.99)
        self.coefficient.setSingleStep(0.05)
        self.coefficient.setDecimals(2)
        self.coefficient.setValue(corr.coefficient if corr else 0.3)
        hint = QLabel("0.1-0.3 weak, 0.3-0.6 moderate, above 0.6 strong. Negative: one tends to be good "
                      "when the other is bad. Applied by the Monte Carlo engine.")
        hint.setWordWrap(True)
        role(hint, "muted")
        self.rationale = QPlainTextEdit((corr.rationale or "") if corr else "")
        self.rationale.setPlaceholderText("Why do they move together? e.g. same attackers, shared platform")
        self.rationale.setFixedHeight(60)
        for label, w in (("Risk A", self.risk_a), ("Risk B", self.risk_b), ("Coefficient", self.coefficient),
                         ("", hint), ("Rationale", self.rationale)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"risk_a_id": self.risk_a.currentData(), "risk_b_id": self.risk_b.currentData(),
                "coefficient": round(self.coefficient.value(), 2),
                "rationale": self.rationale.toPlainText().strip() or None}


class SharedWeaknessDialog(BaseDialog):
    """Controls that tend to fail together, to what degree and why."""

    def __init__(self, svc: RiskService, weakness: Optional[SharedWeakness] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit shared weakness" if weakness else "New shared weakness", weakness is not None, parent)
        w = weakness
        self.name = QLineEdit(w.name if w else "")
        self.name.setPlaceholderText("e.g. Same subcontractor runs both")
        self.controls = _check_list([c for c in svc.list_controls() if c.implementation_status != "RETIRED"
                                     or (w and c.id in w.control_ids)], w.control_ids if w else [])
        self.degree = QDoubleSpinBox()
        self.degree.setRange(0.0, 1.0)
        self.degree.setSingleStep(0.05)
        self.degree.setDecimals(2)
        self.degree.setValue(w.degree if w else 0.5)
        hint = QLabel("Tick two controls or more. Near 0: they fail independently, as when nothing is stated. 1: they always fail together, so only "
                      "the strongest counts. The degree is your judgement, not a measurement.")
        hint.setWordWrap(True)
        role(hint, "muted")
        self.fails = QCheckBox("Include years when all of them fail at once")
        self.fails.setChecked(bool(w and w.chance))
        self.chance = QDoubleSpinBox()
        self.chance.setRange(0.1, 99.0)
        self.chance.setDecimals(1)
        self.chance.setSuffix(" %")
        self.chance.setValue(w.chance * 100 if w and w.chance else 5.0)
        self.chance.setEnabled(self.fails.isChecked())
        self.fails.toggled.connect(self.chance.setEnabled)
        more = QLabel("In such a year none of them helps on any risk, the whole year. 5 % is about one year in 20. It raises the "
                      "expected loss a little and the bad years more. Then one control is enough, and the degree can be 0.")
        more.setWordWrap(True)
        role(more, "muted")
        self.supplier = QComboBox()
        self.supplier.addItem("(none)", None)
        for s in svc.list_suppliers():
            self.supplier.addItem(s.name, s.id)
        if w and w.supplier_id:
            self.supplier.setCurrentIndex(max(0, self.supplier.findData(w.supplier_id)))
        self.why = QPlainTextEdit(w.reason if w else "")
        self.why.setPlaceholderText("Why do they fail together, and what does the degree rest on?")
        self.why.setFixedHeight(60)
        for label, x in (("Name", self.name), ("Controls", self.controls), ("Degree", self.degree),
                         ("", hint), ("", self.fails), ("Chance per year", self.chance), ("", more),
                         ("Supplier", self.supplier), ("Reason", self.why)):
            self.form.addRow(label, x)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text().strip(), "control_ids": _checked(self.controls),
                "degree": round(self.degree.value(), 2),
                "chance": round(self.chance.value() / 100, 4) if self.fails.isChecked() else None, "supplier_id": self.supplier.currentData(),
                "reason": self.why.toPlainText().strip()}


class AppetiteDialog(BaseDialog):
    """A tolerance curve: at most this chance per year of losing more than this amount."""

    def __init__(self, svc: RiskService, appetite: Optional[Appetite] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit risk appetite" if appetite else "New risk appetite", appetite is not None, parent)
        a = appetite
        self.name = QLineEdit(a.name if a else "")
        self.unit = QComboBox()
        self.unit.addItem("The whole organisation", None)
        for u in svc.list_business_units():
            self.unit.addItem(u.name, u.id)
        if a and a.business_unit_id:
            self.unit.setCurrentIndex(max(0, self.unit.findData(a.business_unit_id)))
        self.owner = _person_combo(svc, a.owner_id if a else None)
        self.points = QTableWidget(0, 2)
        self.points.setHorizontalHeaderLabels(["Annual loss above", "At most chance per year %"])
        self.points.horizontalHeader().setStretchLastSection(True)
        self.points.setColumnWidth(0, 180)
        self.points.setFixedHeight(150)
        for p in (a.points if a else [{"loss": 1_000_000, "probability": 0.1}, {"loss": 10_000_000, "probability": 0.01}]):
            self._add_point(p["loss"], p["probability"] * 100)
        add, remove = QPushButton("Add point"), QPushButton("Remove selected")
        add.clicked.connect(self._add_empty_point)
        remove.clicked.connect(self._remove_point)
        buttons = QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addStretch()
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.points)
        bl.addLayout(buttons)
        self.statement = QPlainTextEdit((a.statement or "") if a else "")
        self.statement.setPlaceholderText("e.g. Losing more than 10m should happen at most once in 100 years")
        self.statement.setFixedHeight(60)
        for label, w in (("Name", self.name), ("Applies to", self.unit), ("Owner", self.owner),
                         ("Tolerance", box), ("Statement", self.statement)):
            self.form.addRow(label, w)
        self.finish()

    def _add_empty_point(self) -> None:
        self._add_point(None, None)

    def _remove_point(self) -> None:
        self.points.removeRow(self.points.currentRow())

    def _add_point(self, loss, percent) -> None:
        r = self.points.rowCount()
        self.points.insertRow(r)
        self.points.setItem(r, 0, QTableWidgetItem("" if loss is None else f"{loss:,.0f}"))
        self.points.setItem(r, 1, QTableWidgetItem("" if percent is None else f"{percent:g}"))

    def values(self) -> Dict[str, Any]:
        points = []
        for r in range(self.points.rowCount()):
            cells = [self.points.item(r, c).text().strip() if self.points.item(r, c) else "" for c in (0, 1)]
            if not any(cells):
                continue
            try:
                loss = float(cells[0].replace(",", "").replace(" ", ""))
                prob = float(cells[1].replace("%", "").replace(",", ".")) / 100
            except ValueError:
                raise ValueError(f"Tolerance row {r + 1}: enter an amount and a percentage") from None
            points.append({"loss": loss, "probability": prob})
        return {"name": self.name.text(), "business_unit_id": self.unit.currentData(),
                "owner_id": self.owner.currentData(), "points": points,
                "statement": self.statement.toPlainText().strip() or None}


class IncidentDialog(BaseDialog):
    """An incident: when we became aware of it, what it hits and whether it is significant under NIS2."""

    def __init__(self, svc: RiskService, incident: Optional[Incident] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit incident" if incident else "New incident", incident is not None, parent)
        i = incident
        from datetime import datetime
        self.title_ = QLineEdit(i.title if i else "")
        self.detected = QLineEdit(i.detected_at.replace("T", " ") if i else datetime.now().strftime("%Y-%m-%d %H:%M"))
        self.detected.setPlaceholderText("YYYY-MM-DD HH:MM - when we became aware (the deadlines run from here)")
        self.status = _enum_combo(INCIDENT_STATUSES, i.status if i else "OPEN")
        self.nis2 = QComboBox()
        for text, value in (("Not assessed yet", None), ("Yes - significant (reporting deadlines apply)", True),
                            ("No - not significant", False)):
            self.nis2.addItem(text, value)
        self.nis2.setCurrentIndex(max(0, self.nis2.findData(i.nis2_significant if i else None)))
        self.services = _check_list(svc.list_services(), set(i.service_ids) if i else set(), height=90)
        self.suppliers = _check_list(svc.list_suppliers(), set(i.supplier_ids) if i else set(), height=80)
        self.risk = QComboBox()
        self.risk.addItem("(none)", None)
        for r in sorted(svc.list_risks(), key=lambda r: r.name):
            self.risk.addItem(r.name, r.id)
        if i and i.risk_id:
            self.risk.setCurrentIndex(max(0, self.risk.findData(i.risk_id)))
        self.owner = _person_combo(svc, i.owner_id if i else None)
        self.resolved = QLineEdit((i.resolved_at or "").replace("T", " ") if i else "")
        self.resolved.setPlaceholderText("YYYY-MM-DD HH:MM")
        self.impact = QLineEdit("" if not i or i.financial_impact is None else f"{i.financial_impact:g}")
        self.root_cause = QLineEdit((i.root_cause or "") if i else "")
        self.description = QPlainTextEdit((i.description or "") if i else "")
        self.description.setFixedHeight(50)
        self._notifications = dict(i.notifications) if i else {}
        for label, w in (("Title", self.title_), ("Detected", self.detected), ("Status", self.status),
                         ("NIS2 significant", self.nis2), ("Services affected", self.services),
                         ("Started at supplier", self.suppliers), ("Risk that materialised", self.risk),
                         ("Handled by", self.owner), ("Resolved", self.resolved), ("Financial impact", self.impact),
                         ("Root cause", self.root_cause), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"title": self.title_.text(), "detected_at": self.detected.text().strip(),
                "status": self.status.currentData(), "nis2_significant": self.nis2.currentData(),
                "service_ids": _checked(self.services), "supplier_ids": _checked(self.suppliers),
                "risk_id": self.risk.currentData(), "owner_id": self.owner.currentData(),
                "resolved_at": self.resolved.text().strip() or None, "financial_impact": _float(self.impact),
                "root_cause": self.root_cause.text().strip() or None,
                "description": self.description.toPlainText().strip() or None}


class RiskEventDialog(BaseDialog):
    """Something that happened on a risk: an incident, a near miss or an audit finding."""

    def __init__(self, svc: RiskService, event: Optional[RiskEvent] = None, risk_id: Optional[str] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Edit risk event" if event else "New risk event", event is not None, parent)
        e = event
        from datetime import date
        self.risk = _risk_combo(svc, e.risk_id if e else risk_id)
        self.name = QLineEdit(e.name if e else "")
        self.date = QLineEdit(e.date if e else date.today().isoformat())
        self.date.setPlaceholderText("YYYY-MM-DD - the day it happened")
        self.event_type = _enum_combo(RISK_EVENT_TYPES, e.event_type if e else "INCIDENT")
        self.status = _enum_combo(RISK_EVENT_STATUSES, e.status if e else "OPEN")
        self.loss = QLineEdit("" if not e or e.financial_impact is None else f"{e.financial_impact:g}")
        self.loss.setPlaceholderText("the loss in money, if known")
        self.impact_description = QLineEdit((e.impact_description or "") if e else "")
        self.description = QPlainTextEdit((e.description or "") if e else "")
        self.description.setFixedHeight(60)
        hint = QLabel("Incidents count in the backtest of closed periods; near misses and audit findings do not. An "
                      "incident that is also in the incident register on the same risk and day counts once.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Risk", self.risk), ("Event", self.name), ("Date", self.date), ("Type", self.event_type),
                         ("Status", self.status), ("Loss", self.loss), ("Consequence", self.impact_description),
                         ("Description", self.description), ("", hint)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"risk_id": self.risk.currentData(), "name": self.name.text(), "date": self.date.text().strip(),
                "event_type": self.event_type.currentData(), "status": self.status.currentData(),
                "financial_impact": _float(self.loss),
                "impact_description": self.impact_description.text().strip() or None,
                "description": self.description.toPlainText().strip() or None}


def _choice_combo(items, selected: Optional[str], none_label: str, label=lambda x: x.name) -> QComboBox:
    """A combo with '(none)' first and then the items, by their id."""
    combo = QComboBox()
    combo.addItem(none_label, None)
    for x in items:
        combo.addItem(label(x), x.id)
    if selected:
        combo.setCurrentIndex(max(0, combo.findData(selected)))
    return combo


def _date_edit(value: Optional[str], hint: str) -> QLineEdit:
    w = QLineEdit(value or "")
    w.setPlaceholderText(hint)
    return w


def _number_edit(value: Optional[float], hint: str) -> QLineEdit:
    w = QLineEdit("" if value is None else f"{value:g}")
    w.setPlaceholderText(hint)
    return w


class FindingsImportDialog(BaseDialog):
    """
    Importing a findings list: what it gives (read from the title above its column headers: the report, its
    year, the solution and the customer), to correct before anything is stored.
    """

    def __init__(self, svc: RiskService, content: Optional[bytes] = None, filename: str = "",
                 parent: Optional[QWidget] = None):
        super().__init__("Import a findings list", False, parent)
        from datetime import date
        self.svc, self.content, self.filename = svc, content, filename
        self.source = _enum_combo(FINDING_SOURCES, "AUDIT")
        self.date = QLineEdit(date.today().isoformat())
        self.date.setPlaceholderText("YYYY-MM-DD")
        self.date.setToolTip("The report's date: for rows without a date, and the closing date of grey rows")
        self.report = QLineEdit()
        self.year = QLineEdit()
        self.year.setPlaceholderText("e.g. 2025")
        self.service = QComboBox()
        self.service.addItem("(none)", None)
        for x in svc.list_services():
            self.service.addItem(x.name, x.id)
        self.customer = QComboBox()
        self.customer.addItem("(none)", None)
        for x in svc.list_customers():
            self.customer.addItem(x.name, x.id)
        self.status = QComboBox()
        self.status.addItem("(open)", None)
        for v in FINDING_STATUSES:
            self.status.addItem(title(v), v)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        for label, w in (("File", QLabel(filename)), ("Where they come from", self.source), ("Report date", self.date),
                         ("Report", self.report), ("Year", self.year), ("Solution", self.service),
                         ("Customer", self.customer), ("Rows without a status", self.status), ("", self.summary)):
            self.form.addRow(label, w)
        self.finish()
        if content is None:          # no list chosen yet: nothing to show
            self.preview = {}
            return
        self.preview = svc.preview_findings(content, filename, "AUDIT", self.date.text())
        p = self.preview
        self.report.setText(p["report_name"] or "")
        self.year.setText(str(p["report_year"] or ""))
        self.service.setCurrentIndex(max(0, self.service.findData(p["service_id"])))
        self.customer.setCurrentIndex(max(0, self.customer.findData(p["customer_id"])))
        lines = [f"{p['rows']} findings, {p['closed']} of them closed"
                 + (f" ({p['closed_by_colour']} by their grey background)." if p["closed_by_colour"] else ".")]
        lines += p["warnings"][:15] + ([f"... and {len(p['warnings']) - 15} more"] if len(p["warnings"]) > 15 else [])
        self.summary.setText("\n".join(lines))

    def values(self) -> Dict[str, Any]:
        year = self.year.text().strip()
        return {"source_type": self.source.currentData(), "report_date": self.date.text().strip() or None,
                "report_name": self.report.text().strip() or None,
                "report_year": int(year) if year.isdigit() else None,
                "service_id": self.service.currentData(), "customer_id": self.customer.currentData(),
                "default_status": self.status.currentData(), "from_title": False}


class FindingDialog(BaseDialog):
    """A finding from an audit, an ISAE 3402 report, a penetration test or a supplier review."""

    def __init__(self, svc: RiskService, finding: Optional[Finding] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit finding" if finding else "New finding", finding is not None, parent)
        f = finding
        from datetime import date
        self.title_ = QLineEdit(f.title if f else "")
        self.reference = QLineEdit((f.reference or "") if f else "")
        self.reference.setPlaceholderText("its id in the report, e.g. ISAE-2026-03")
        self.source = _enum_combo(FINDING_SOURCES, f.source_type if f else "AUDIT")
        self.severity = _enum_combo(SEVERITIES, f.severity if f else "MEDIUM")
        self.status = _enum_combo(FINDING_STATUSES, f.status if f else "OPEN")
        self.found = _date_edit(f.found_at if f else date.today().isoformat(), "YYYY-MM-DD - the day it was found")
        self.due = _date_edit(f.due_at if f else None, "YYYY-MM-DD - when it must be closed")
        self.closed = _date_edit(f.closed_at if f else None, "YYYY-MM-DD - today if left empty when closed")
        self.iso = QLineEdit((f.iso_control or "") if f else "")
        self.iso.setPlaceholderText("ISO 27001 Annex A control, e.g. A.8.8")
        self.control = _choice_combo(svc.list_controls(), f.control_id if f else None, "(no control)")
        self.unit = _choice_combo(svc.list_business_units(), f.business_unit_id if f else None, "(no unit)")
        self.supplier = _choice_combo(svc.list_suppliers(), f.supplier_id if f else None, "(no supplier)")
        self.owner = _person_combo(svc, f.owner_id if f else None)
        self.description = QPlainTextEdit((f.description or "") if f else "")
        self.description.setFixedHeight(60)
        self.accepted_by = QLineEdit((f.accepted_by or "") if f else "")
        self.accepted_until = _date_edit(f.accepted_until if f else None, "YYYY-MM-DD; then it is decided again")
        self.why = QLineEdit((f.acceptance_reason or "") if f else "")
        hint = QLabel("A finding mapped to a control counts as a failed check of it in its failure rate (Data). One "
                      "with only an ISO control does not count by default.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Finding", self.title_), ("Reference", self.reference), ("Source", self.source),
                         ("Severity", self.severity), ("Status", self.status), ("Found", self.found),
                         ("Due", self.due), ("Closed", self.closed), ("ISO control", self.iso),
                         ("Control", self.control), ("Organisation", self.unit), ("Supplier", self.supplier),
                         ("Owner", self.owner), ("Description", self.description),
                         ("Accepted by", self.accepted_by), ("Accepted until", self.accepted_until),
                         ("Why accepted", self.why), ("", hint)):
            self.form.addRow(label, w)
        self.status.currentIndexChanged.connect(self._shown)
        self._shown()
        self.finish()

    def _shown(self) -> None:
        for w in (self.accepted_by, self.accepted_until, self.why):
            self.form.setRowVisible(w, self.status.currentData() == "ACCEPTED")

    def values(self) -> Dict[str, Any]:
        accepted = self.status.currentData() == "ACCEPTED"
        return {"accepted_by": (self.accepted_by.text().strip() or None) if accepted else None,
                "accepted_until": (self.accepted_until.text().strip() or None) if accepted else None,
                "acceptance_reason": (self.why.text().strip() or None) if accepted else None,
                "title": self.title_.text(), "reference": self.reference.text().strip() or None,
                "source_type": self.source.currentData(), "severity": self.severity.currentData(),
                "status": self.status.currentData(), "found_at": self.found.text().strip(),
                "due_at": self.due.text().strip() or None, "closed_at": self.closed.text().strip() or None,
                "iso_control": self.iso.text().strip() or None, "control_id": self.control.currentData(),
                "business_unit_id": self.unit.currentData(), "supplier_id": self.supplier.currentData(),
                "owner_id": self.owner.currentData(), "description": self.description.toPlainText().strip() or None}


class KriDialog(BaseDialog):
    """A key risk indicator: what it measures, its thresholds and the driver it tells about."""

    def __init__(self, svc: RiskService, kri: Optional[Kri] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit KRI" if kri else "New KRI", kri is not None, parent)
        x = kri
        params = {**METRIC_INFO[x.metric]["params"], **x.params} if x else {}
        self.name = QLineEdit(x.name if x else "")
        self.measures = QComboBox()
        for m in KRI_METRICS:
            self.measures.addItem(METRIC_INFO[m]["label"], m)
        self.measures.setCurrentIndex(max(0, self.measures.findData(x.metric if x else "manual")))
        self.severity = _enum_combo(SEVERITIES, str(params.get("severity", "CRITICAL")).upper())
        self.severity.setToolTip("This severity and the more severe ones are counted")
        self.days = QSpinBox()
        self.days.setRange(1, 3650)
        self.days.setValue(int(params.get("days", 14)))
        self.days.setToolTip("The deadline a vulnerability must be fixed within")
        self.window_days = QSpinBox()
        self.window_days.setRange(1, 3650)
        self.window_days.setValue(int(params.get("window", 90)))
        self.window_days.setToolTip("How many days back are measured")
        self.scan_age = QSpinBox()
        self.scan_age.setRange(1, 3650)
        self.scan_age.setValue(int(params.get("max_scan_age", 45)))
        self.scan_age.setToolTip("When the newest scan is older, the KRI has no value: nothing found is then not the "
                                 "same as nothing there")
        self.unit_text = QLineEdit((x.unit or "") if x else "")
        self.unit_text.setPlaceholderText("e.g. % or count - the metric's own unit if left empty")
        self.green = _number_edit(x.green if x else None, "the value that is good enough")
        self.red = _number_edit(x.red if x else None, "the value that needs action")
        self.higher = QCheckBox("Higher values are better")
        self.higher.setChecked(bool(x.higher_is_better) if x else False)
        self.higher.setToolTip("With both thresholds the direction follows from them")
        self.driver = _choice_combo(svc.list_drivers(), x.driver_id if x else None, "(no driver)")
        self.at_green = _number_edit(x.driver_at_green if x else None, "driver level at green, e.g. 0.8")
        self.at_red = _number_edit(x.driver_at_red if x else None, "driver level at red, e.g. 1.5")
        self.unit = _choice_combo(svc.list_business_units(), x.business_unit_id if x else None, "(no unit)")
        self.owner = _person_combo(svc, x.owner_id if x else None)
        self.description = QPlainTextEdit((x.description or "") if x else "")
        self.description.setFixedHeight(50)
        hint = QLabel("Built-in metrics are computed from the vulnerability scans and the findings; a KRI measured "
                      "by hand gets its values from readings. With a driver, the value suggests the driver's level: "
                      "the level at green at the green threshold, the level at red at the red one, in between on a "
                      "line.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Name", self.name), ("Measures", self.measures), ("Severity", self.severity),
                         ("Days", self.days), ("Window (days)", self.window_days),
                         ("Newest scan at most (days)", self.scan_age),
                         ("Unit", self.unit_text),
                         ("Green", self.green), ("Red", self.red), ("", self.higher), ("Driver", self.driver),
                         ("Level at green", self.at_green), ("Level at red", self.at_red),
                         ("Organisation", self.unit), ("Owner", self.owner), ("Description", self.description),
                         ("", hint)):
            self.form.addRow(label, w)
        self.measures.currentIndexChanged.connect(self._metric_changed)
        self._metric_changed()
        self.finish()

    def _metric_changed(self, *_: Any) -> None:
        wanted = METRIC_INFO[self.measures.currentData()]["params"]
        for key, w in (("severity", self.severity), ("days", self.days), ("window", self.window_days),
                       ("max_scan_age", self.scan_age)):
            w.setEnabled(key in wanted)

    def values(self) -> Dict[str, Any]:
        metric = self.measures.currentData()
        current = {"severity": self.severity.currentData(), "days": self.days.value(), "window": self.window_days.value(),
                   "max_scan_age": self.scan_age.value()}
        return {"name": self.name.text(), "metric": metric,
                "params": {key: current[key] for key in METRIC_INFO[metric]["params"] if key in current},
                "unit": self.unit_text.text().strip() or None, "green": _float(self.green), "red": _float(self.red),
                "higher_is_better": self.higher.isChecked(), "driver_id": self.driver.currentData(),
                "driver_at_green": _float(self.at_green), "driver_at_red": _float(self.at_red),
                "business_unit_id": self.unit.currentData(), "owner_id": self.owner.currentData(),
                "description": self.description.toPlainText().strip() or None}


class KriReadingDialog(BaseDialog):
    """A measured value of a KRI measured by hand."""

    def __init__(self, svc: RiskService, kri: Optional[Kri] = None, reading: Optional[KriReading] = None,
                 parent: Optional[QWidget] = None):
        of = f" of {kri.name}" if kri else ""
        super().__init__(f"Edit reading{of}" if reading else f"New reading{of}", reading is not None, parent)
        r = reading
        from datetime import date
        self.date = _date_edit(r.date if r else date.today().isoformat(), "YYYY-MM-DD - the day it was measured")
        unit = kri.unit if kri else None
        self.value = _number_edit(r.value if r else None, f"the value{f' in {unit}' if unit else ''}")
        self.note = QLineEdit((r.note or "") if r else "")
        for label, w in (("Date", self.date), ("Value", self.value), ("Note", self.note)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"date": self.date.text().strip(), "value": _float(self.value), "note": self.note.text().strip() or None}


def _password_field(placeholder: str) -> QLineEdit:
    w = QLineEdit()
    w.setEchoMode(QLineEdit.Password)
    w.setPlaceholderText(placeholder)
    return w


class UserDialog(BaseDialog):
    """Someone who can sign in to this workspace, with a role: viewer, editor or admin."""

    def __init__(self, svc: RiskService, user: Optional[User] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit user" if user else "New user", user is not None, parent)
        u = user
        self.username = QLineEdit(u.username if u else "")
        self.username.setEnabled(u is None)  # the name signs in, and stays
        self.username.setPlaceholderText("letters, digits and . _ @ -")
        self.display_name = QLineEdit((u.display_name or "") if u else "")
        self.email = QLineEdit((u.email or "") if u else "")
        self.role_ = _enum_combo(ROLES, u.role if u else "viewer")
        self.active = QCheckBox("Can sign in")
        self.active.setChecked(u.active if u else True)
        self.active.setEnabled(u is not None)
        self.password = _password_field("at least 12 characters")
        self.repeat = _password_field("the same again")
        rows = [("Username", self.username), ("Name", self.display_name), ("Email", self.email),
                ("Role", self.role_), ("", self.active)]
        if u is None:
            rows += [("Password", self.password), ("Repeat password", self.repeat)]
        else:
            source = QLabel("single sign-on" if u.auth_source != "local" else "a RiskMesh password")
            rows.append(("Signs in with", source))
        hint = QLabel("Viewer: can look. Editor: can also change the data. Admin: can also manage users, close "
                      "periods and replace data. A user who can no longer sign in loses every session and API token.")
        hint.setWordWrap(True)
        role(hint, "muted")
        rows.append(("", hint))
        for label, w in rows:
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"display_name": self.display_name.text().strip() or None,
                               "email": self.email.text().strip() or None, "role": self.role_.currentData()}
        if self.editing:
            out["active"] = self.active.isChecked()
        else:
            out["username"] = self.username.text().strip()
            out["password"] = self.password.text()
            out["repeat"] = self.repeat.text()
        return out


class PasswordDialog(BaseDialog):
    """A new password for a user who signs in with a RiskMesh password."""

    def __init__(self, svc: RiskService, user: Optional[User] = None, parent: Optional[QWidget] = None):
        super().__init__(f"New password for {user.username}" if user else "New password", False, parent)
        self.password = _password_field("at least 12 characters")
        self.repeat = _password_field("the same again")
        self.revoke = QCheckBox("Also revoke the user's API tokens (when someone else may have had access)")
        hint = QLabel("The user's sessions end; API tokens for scripts go on working unless revoked here.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Password", self.password), ("Repeat password", self.repeat), ("", self.revoke),
                         ("", hint)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"password": self.password.text(), "repeat": self.repeat.text(),
                "revoke_api_tokens": self.revoke.isChecked()}


ASSET_TYPES = ["information", "software", "infrastructure", "physical", "virtual", "people", "service"]
ASSET_CRITICALITIES = ["low", "medium", "high", "critical"]


class AssetDialog(BaseDialog):
    """Something of value that risks can hit: information, systems, sites, people."""

    def __init__(self, svc: RiskService, asset: Optional[Asset] = None, unit_id: Optional[str] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Edit asset" if asset else "New asset", asset is not None, parent)
        a = asset
        self.name = QLineEdit(a.name if a else "")
        self.asset_type = QComboBox()
        self.asset_type.setEditable(True)  # a type of one's own is allowed
        self.asset_type.addItems(ASSET_TYPES)
        self.asset_type.setCurrentText(a.asset_type if a else "information")
        self.unit = _unit_combo(svc, a.business_unit_id if a else unit_id)
        self.criticality = QComboBox()
        self.criticality.addItem("(not set)", None)
        for c in ASSET_CRITICALITIES:
            self.criticality.addItem(c.capitalize(), c)
        if a and a.criticality and self.criticality.findData(a.criticality) < 0:
            self.criticality.addItem(a.criticality, a.criticality)  # keep a value from elsewhere as it is
        self.criticality.setCurrentIndex(max(0, self.criticality.findData(a.criticality if a else None)))
        self.value = _number_edit(a.value if a else None, "what it is worth, if known")
        self.description = QPlainTextEdit((a.description or "") if a else "")
        self.description.setFixedHeight(50)
        for label, w in (("Name", self.name), ("Type", self.asset_type), ("Organisation", self.unit),
                         ("Criticality", self.criticality), ("Value", self.value), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "asset_type": self.asset_type.currentText().strip(),
                "business_unit_id": self.unit.currentData(), "criticality": self.criticality.currentData(),
                "value": _float(self.value), "description": self.description.toPlainText().strip() or None}


def _count_edit(value: Optional[int], hint: str) -> QLineEdit:
    w = QLineEdit("" if value is None else str(value))
    w.setValidator(QIntValidator(0, 1_000_000_000, w))
    w.setPlaceholderText(hint)
    return w


def _count(w: QLineEdit) -> Optional[int]:
    text = w.text().strip()
    return int(text) if text.isdigit() else None


class ControlTestDialog(BaseDialog):
    """A test, review or audit of a control: its result counts in the control's failure rate."""

    def __init__(self, svc: RiskService, event: Optional[ControlEvent] = None, control_id: Optional[str] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Edit control test" if event else "New control test", event is not None, parent)
        from datetime import date
        e = event
        self.control = QComboBox()
        for c in sorted(svc.list_controls(), key=lambda c: c.name.lower()):
            self.control.addItem(c.name, c.id)
        self.control.setCurrentIndex(max(0, self.control.findData(e.control_id if e else control_id)))
        self.control.setEnabled(e is None)
        self.date = QLineEdit(e.date if e else date.today().isoformat())
        self.date.setPlaceholderText("YYYY-MM-DD")
        self.event_type = _enum_combo(CONTROL_EVENT_TYPES, e.event_type if e else "TEST")
        self.status = _enum_combo(CONTROL_EVENT_STATUSES, e.status if e else "PASSED")
        self.dimension = QComboBox()
        for text, value in (("Operating effectiveness", "OPERATING_EFFECTIVENESS"), ("Design", "DESIGN"),
                            ("Implementation", "IMPLEMENTATION")):
            self.dimension.addItem(text, value)
        self.dimension.setCurrentIndex(max(0, self.dimension.findData(e.dimension if e else None)))
        self.had_dimension = e.dimension if e else None
        self.description = QPlainTextEdit((e.description or "") if e else "")
        self.description.setFixedHeight(60)
        self.recorded = e.status if e else None
        self.tester = QLineEdit((e.tester or "") if e else "")
        self.method = QLineEdit((e.method or "") if e else "")
        self.method.setPlaceholderText("e.g. re-performance, inspection, inquiry")
        self.sample = _count_edit(e.sample_size if e else None, "how many items were tested")
        self.exceptions = _count_edit(e.exceptions if e else None, "how many of them failed")
        self.evidence = QLineEdit((e.evidence or "") if e else "")
        self.evidence.setPlaceholderText("where the evidence is kept")
        hint = QLabel("Passed, failed and partial results count in the control's failure rate: a test of operating "
                      "effectiveness with a sample by its items and exceptions, any other as one check (a partial one "
                      "as half a failure). A finding against the control counts as a failure, unless it came from a "
                      "test that is counted. One in progress does not count yet.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Control", self.control), ("Date", self.date), ("Kind", self.event_type),
                         ("What was tested", self.dimension), ("Result", self.status),
                         ("Description", self.description), ("Tester", self.tester),
                         ("Method", self.method), ("Sample size", self.sample), ("Exceptions", self.exceptions),
                         ("Evidence", self.evidence), ("", hint)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        out = {"date": self.date.text().strip(), "event_type": self.event_type.currentData(),
               "status": self.status.currentData(), "description": self.description.toPlainText().strip() or None,
               "tester": self.tester.text().strip() or None, "method": self.method.text().strip() or None,
               "sample_size": _count(self.sample), "exceptions": _count(self.exceptions),
               # an earlier test that does not say stays so, unless something else is chosen
               "dimension": None if self.editing and self.had_dimension is None and self.dimension.currentIndex() == 0
               else self.dimension.currentData(),
               "evidence": self.evidence.text().strip() or None}
        if not self.editing:
            out["control_id"] = self.control.currentData()
        return out

    def accept(self) -> None:
        from ..services.risk_service import RECORDED_RESULTS
        # a recorded result is evidence: changing it needs a reason (asked here, so nothing typed is lost)
        if self.recorded in RECORDED_RESULTS and not self.change_reason():
            QMessageBox.information(self, "Reason for change", "The result was recorded as "
                                    f"{self.recorded}: give the reason for changing it.")
            self.reason.setFocus()
            return
        super().accept()


class SandboxDialog(BaseDialog):
    """A new sandbox: a temporary analysis in storage of its own, empty or a copy of everything or of chosen units."""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__("New sandbox", False, parent)
        from datetime import date, timedelta
        self.title_ = QLineEdit()
        self.title_.setPlaceholderText("what the analysis is about, e.g. New supplier for hosting")
        self.expires = QLineEdit((date.today() + timedelta(days=90)).isoformat())
        self.expires.setPlaceholderText("YYYY-MM-DD, the last day it can be changed")
        self.purpose = QPlainTextEdit()
        self.purpose.setFixedHeight(50)
        self.source = QComboBox()
        for text, value in (("Empty", "empty"), ("A copy of everything", "copy"),
                            ("A copy of chosen organisations (with those below them)", "units")):
            self.source.addItem(text, value)
        self.units = _check_list(sorted(svc.list_business_units(), key=lambda u: u.name.lower()), set(), height=140)
        self.units.setEnabled(False)
        self.source.currentIndexChanged.connect(self._source_changed)
        hint = QLabel("Nothing done in a sandbox affects the workspace's figures. Chosen results can be moved back "
                      "after a preview. Every report and file from it is marked as a sandbox.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Title", self.title_), ("Expires", self.expires), ("Purpose", self.purpose),
                         ("Starts as", self.source), ("Organisations", self.units), ("", hint)):
            self.form.addRow(label, w)
        self.finish()

    def _source_changed(self) -> None:
        self.units.setEnabled(self.source.currentData() == "units")

    def values(self) -> Dict[str, Any]:
        source = self.source.currentData()
        return {"title": self.title_.text().strip(), "expires_on": self.expires.text().strip() or None,
                "purpose": self.purpose.toPlainText().strip() or None, "source": source,
                "unit_ids": _checked(self.units) if source == "units" else []}


class PromoteDialog(QDialog):
    """Moves chosen results of a sandbox to the workspace, after a preview of what it would do."""

    STATUS = {"new": "new", "update": "changed", "conflict": "changed in both", "unchanged": "unchanged"}

    def __init__(self, svc: RiskService, sandbox: Optional[RiskService] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc, self.sandbox = svc, sandbox
        self.setWindowTitle("Move results to the workspace")
        self.setMinimumSize(780, 560)
        layout = QVBoxLayout(self)
        intro = QLabel("Tick what to move. Something changed in both places is a conflict: tick 'As a new copy' to "
                       "move it as a new one instead. Check first; moving is one change of the workspace, recorded "
                       "with the sandbox as its source.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Move", "As a new copy", "Kind", "Name", "Compared with the workspace"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table, 2)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setPlaceholderText("Press Check to see what moving the ticked results would do")
        layout.addWidget(self.result, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.check_btn = buttons.addButton("Check", QDialogButtonBox.ActionRole)
        self.move_btn = buttons.addButton("Move", QDialogButtonBox.AcceptRole)
        self.move_btn.setEnabled(False)
        self.check_btn.clicked.connect(self.check)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._ids: List[str] = []
        self.preview: Optional[Dict[str, Any]] = None
        self.moved: Optional[Dict[str, Any]] = None
        if sandbox is not None:
            self._load()

    def _load(self) -> None:
        from ..services.sandboxes import MOVABLE
        assert self.sandbox is not None
        ids = [e.id for cls in MOVABLE for e in self.sandbox.repo.list(cls)]
        if not ids:
            self.result.setPlainText("The sandbox has nothing to move.")
            return
        everything = self.svc.promotion_preview(self.sandbox, ids)
        items = [i for i in everything["items"] if i["status"] != "unchanged"]
        items.sort(key=lambda i: (i["kind"], str(i["name"]).lower()))
        for item in items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            for col in (0, 1):
                box = QTableWidgetItem()
                box.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                box.setCheckState(Qt.Unchecked)
                self.table.setItem(row, col, box)
            self.table.setItem(row, 2, QTableWidgetItem(title(item["kind"])))
            self.table.setItem(row, 3, QTableWidgetItem(str(item["name"])))
            self.table.setItem(row, 4, QTableWidgetItem(self.STATUS.get(item["status"], item["status"])))
            self._ids.append(item["id"])
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        if not items:
            self.result.setPlainText("Everything in the sandbox is as in the workspace: there is nothing to move.")
        self.table.itemChanged.connect(self._changed)

    def _changed(self) -> None:
        self.move_btn.setEnabled(False)  # check again after a change

    def chosen(self) -> Tuple[List[str], List[str]]:
        ids, as_new = [], []
        for row, entity_id in enumerate(self._ids):
            if self.table.item(row, 1).checkState() == Qt.Checked:
                as_new.append(entity_id)
            elif self.table.item(row, 0).checkState() == Qt.Checked:
                ids.append(entity_id)
        return ids, as_new

    def check(self) -> None:
        from .widgets import guarded
        ids, as_new = self.chosen()
        assert self.sandbox is not None
        preview = guarded(self, lambda: self.svc.promotion_preview(self.sandbox, ids + as_new, None, as_new))
        if not preview:
            return
        self.preview = preview
        lines = [f"{tr(self.STATUS.get(i['status'], i['status'])):<16} {tr(title(i['kind'])):<16} {i['name']}"
                 + (f"  ({i['reason']})" if i.get("reason") else "")
                 + (f"  ({', '.join(i['changes'])})" if i.get("changes") else "") for i in preview["items"]]
        for gap in preview["missing"]:
            lines.append(f"{tr('missing'):<16} {tr(title(gap['kind'])):<16} {gap['name'] or gap['id']} "
                         + tr(f"(needed by {', '.join(gap['needed_by'])}): tick it too"))
        lines.append("")
        lines.append("Ready to move." if preview["ok"] else
                     "Nothing can be moved yet: resolve the conflicts and missing references first.")
        self.result.setPlainText("\n".join(lines))
        self.move_btn.setEnabled(bool(preview["ok"]))

    def accept(self) -> None:
        from .widgets import guarded
        if self.preview is None or not self.preview["ok"]:
            return
        ids, as_new = self.chosen()
        assert self.sandbox is not None
        preview_hash = self.preview["preview_hash"]
        moved = guarded(self, lambda: self.svc.promote_from(self.sandbox, ids + as_new, preview_hash, None, as_new))
        if moved:
            self.moved = moved
            super().accept()


def reference_lines(d: Dict[str, Any]) -> List[str]:
    """What a set of reference data has, what to be aware of and what changed: for the page and the preview."""
    lines: List[str] = []
    for label, items, more in (("Errors", d.get("errors") or [], d.get("more_errors") or 0),
                               ("Warnings", d.get("warnings") or [], d.get("more_warnings") or 0),
                               ("Notes", d.get("notes") or [], 0)):
        if items:
            lines.append(f"{label}:")
            lines += [f"  - {x}" for x in items]
            if more:
                lines.append(f"  (and {more} more)")
    if d.get("summary"):
        lines.append("What it has:")
        lines += [f"  {s['label']}: {s['value']}" for s in d["summary"]]
    changes = d.get("changes")
    if changes:
        c = changes["compared_with"]
        lines.append(f"Changes since version {c.get('number')} ({c.get('date')}):")
        for key in ("added", "removed", "changed"):
            part = changes.get(key) or {}
            if part.get("count"):
                names = ", ".join(part.get("names") or [])
                lines.append(f"  {key.capitalize()}: {part['count']}" + (f" - {names}" if names else ""))
    if d.get("entries"):
        lines.append("First entries:")
        lines += [f"  {e['id']}  {e['name']}" + (f" ({e['detail']})" if e.get("detail") else "") for e in d["entries"]]
    return lines


class ReferencePreviewDialog(BaseDialog):
    """A checked file of reference data: what it is and what is wrong with it, before it is stored."""

    def __init__(self, svc: RiskService, preview: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None):
        super().__init__("Store reference data", False, parent)
        self.setMinimumWidth(720)
        p = preview or {}
        self.preview = p
        self.name = QLineEdit(str(p.get("name") or ""))
        self.name.setPlaceholderText("the same name as stored data makes a new version of it")
        self.source = QLineEdit()
        self.source.setPlaceholderText("where it comes from, e.g. the publisher")
        self.data_date = QLineEdit("" if p.get("date_in_file") else str(p.get("date") or ""))
        self.data_date.setPlaceholderText("YYYY-MM-DD, the date of the data")
        self.data_date.setEnabled(not p.get("date_in_file"))
        head = QLabel(f"{p.get('type_label', '')}, {p.get('rows') or 0} rows, from {p.get('filename', '')}; "
                      + ("it becomes the current version." if p.get("becomes_current", True) else
                         "it is older than the current version, so it will not become current."))
        head.setWordWrap(True)
        self.report = QPlainTextEdit("\n".join(reference_lines(p)) or "No errors or warnings.")
        self.report.setReadOnly(True)
        self.report.setMinimumHeight(260)
        for label, w in (("", head), ("Name", self.name), ("Source", self.source), ("Date of the data", self.data_date),
                         ("Check", self.report)):
            self.form.addRow(label, w)
        self.finish()
        ok = self.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
        ok.setText("Store")
        ok.setEnabled(bool(p.get("can_be_stored")))

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text().strip() or None, "source": self.source.text().strip() or None,
                "data_date": self.data_date.text().strip() or None if self.data_date.isEnabled() else None}


def _category_combo(svc: RiskService, value: str) -> QComboBox:
    combo = QComboBox()
    combo.setEditable(True)
    combo.addItems(svc.evidence_categories())
    combo.setCurrentText(value)
    return combo


class ObservationDialog(BaseDialog):
    """An event that happened (or a count of them), at group, unit or supplier level."""

    def __init__(self, svc: RiskService, obs: Optional[Observation] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit observation" if obs else "New observation", obs is not None, parent)
        from datetime import date
        o = obs
        self.date = QLineEdit(o.date if o else date.today().isoformat())
        self.date.setPlaceholderText("YYYY-MM-DD")
        self.category = _category_combo(svc, o.category if o else "")
        self.count = QSpinBox()
        self.count.setRange(0, 1_000_000)
        self.count.setValue(o.count if o else 1)
        self.loss = QLineEdit("" if not o or o.loss is None else f"{o.loss:g}")
        self.loss.setPlaceholderText("total loss of these events, if known")
        self.outage_hours = QLineEdit("" if not o or o.outage_hours is None else f"{o.outage_hours:g}")
        self.outage_hours.setPlaceholderText("hours down per event, for an outage")
        self.penalties_paid = QLineEdit("" if not o or o.penalties_paid is None else f"{o.penalties_paid:g}")
        self.penalties_paid.setPlaceholderText("of the loss, paid to customers as penalties")
        self.level = QComboBox()
        self.level.addItem("The whole group", "group:")
        for u in svc.list_business_units():
            self.level.addItem(f"Unit: {u.name}", f"unit:{u.id}")
        for s in svc.list_suppliers():
            self.level.addItem(f"Supplier: {s.name}", f"supplier:{s.id}")
        if o and o.business_unit_id:
            self.level.setCurrentIndex(max(0, self.level.findData(f"unit:{o.business_unit_id}")))
        elif o and o.supplier_id:
            self.level.setCurrentIndex(max(0, self.level.findData(f"supplier:{o.supplier_id}")))
        self.risk = QComboBox()
        self.risk.addItem("(by category)", None)
        for r in sorted(svc.list_risks(), key=lambda r: r.name):
            self.risk.addItem(r.name, r.id)
        if o and o.risk_id:
            self.risk.setCurrentIndex(max(0, self.risk.findData(o.risk_id)))
        self.source = QLineEdit((o.source or "") if o else "")
        self.source.setPlaceholderText("e.g. incident log - the period counts from its first entry")
        self.description = QLineEdit((o.description or "") if o else "")
        for label, w in (("Date", self.date), ("Category", self.category), ("Count", self.count), ("Loss", self.loss),
                         ("Outage hours", self.outage_hours), ("Penalties paid", self.penalties_paid),
                         ("Level", self.level), ("Risk", self.risk), ("Source", self.source),
                         ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        level, ref = self.level.currentData().split(":", 1)
        return {"date": self.date.text().strip(), "category": self.category.currentText().strip(),
                "count": self.count.value(), "loss": _float(self.loss),
                "outage_hours": _float(self.outage_hours), "penalties_paid": _float(self.penalties_paid),
                "business_unit_id": ref if level == "unit" else None,
                "supplier_id": ref if level == "supplier" else None, "risk_id": self.risk.currentData(),
                "source": self.source.text().strip() or None, "description": self.description.text().strip() or None}


class BenchmarkDialog(BaseDialog):
    """A public figure for organisations like ours."""

    def __init__(self, svc: RiskService, bm: Optional[Benchmark] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit benchmark" if bm else "New benchmark", bm is not None, parent)
        b = bm
        self.name = QLineEdit(b.name if b else "")
        self.category = _category_combo(svc, b.category if b else "")
        self.rate = QLineEdit("" if not b or b.events_per_year is None else f"{b.events_per_year:g}")
        self.rate.setPlaceholderText("for an organisation like ours, e.g. 0.1 = once in 10 years")
        self.p10 = QLineEdit("" if not b or b.loss_p10 is None else f"{b.loss_p10:g}")
        self.p90 = QLineEdit("" if not b or b.loss_p90 is None else f"{b.loss_p90:g}")
        self.weight = QDoubleSpinBox()
        self.weight.setRange(0.1, 100)
        self.weight.setValue(b.weight if b else 1.0)
        self.weight.setToolTip("Years of our own data (frequency) and events (loss) it is worth")
        self.year = QSpinBox()
        self.year.setRange(0, 2100)
        self.year.setSpecialValueText("-")
        self.year.setValue((b.year or 0) if b else 0)
        self.source = QLineEdit((b.source or "") if b else "")
        self.source.setPlaceholderText("citation or URL")
        self.notes = QLineEdit((b.notes or "") if b else "")
        for label, w in (("Name", self.name), ("Category", self.category), ("Events per year", self.rate),
                         ("Loss per event, low P10", self.p10), ("Loss per event, high P90", self.p90),
                         ("Weight", self.weight), ("Year", self.year), ("Source", self.source), ("Notes", self.notes)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "category": self.category.currentText().strip(),
                "events_per_year": _float(self.rate), "loss_p10": _float(self.p10), "loss_p90": _float(self.p90),
                "weight": self.weight.value(), "year": self.year.value() or None,
                "source": self.source.text().strip() or None, "notes": self.notes.text().strip() or None}


class ObjectiveDialog(BaseDialog):
    """Something we must achieve, the services it is delivered through and how much loss is tolerable."""

    def __init__(self, svc: RiskService, obj: Optional[Objective] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit objective" if obj else "New objective", obj is not None, parent)
        o = obj
        self.name = QLineEdit(o.name if o else "")
        self.criticality = _enum_combo(OBJECTIVE_CRITICALITIES, o.criticality if o else "IMPORTANT")
        self.unit = QComboBox()
        self.unit.addItem("The whole organisation", None)
        for u in svc.list_business_units():
            self.unit.addItem(u.name, u.id)
        if o and o.business_unit_id:
            self.unit.setCurrentIndex(max(0, self.unit.findData(o.business_unit_id)))
        self.owner = _person_combo(svc, o.owner_id if o else None)
        self.services = _check_list(svc.list_services(), set(o.service_ids) if o else set(), height=90)
        self.kpi = QLineEdit((o.kpi or "") if o else "")
        self.kpi.setPlaceholderText("how achievement is measured, e.g. availability at least 99.9%")
        self.target = QLineEdit((o.target_date or "") if o else "")
        self.target.setPlaceholderText("YYYY-MM-DD")
        self.tol_loss = QLineEdit("" if not o or o.tolerance_loss is None else f"{o.tolerance_loss:g}")
        self.tol_loss.setPlaceholderText("annual loss against this objective")
        self.tol_prob = QLineEdit("" if not o or o.tolerance_probability is None else f"{o.tolerance_probability * 100:g}")
        self.tol_prob.setPlaceholderText("at most this chance per year, in %")
        self.description = QPlainTextEdit((o.description or "") if o else "")
        self.description.setFixedHeight(50)
        for label, w in (("Name", self.name), ("Criticality", self.criticality), ("Pursued by", self.unit),
                         ("Owner", self.owner), ("Delivered through services", self.services), ("KPI", self.kpi),
                         ("Target date", self.target), ("Tolerance: loss above", self.tol_loss),
                         ("Tolerance: max chance %", self.tol_prob), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        prob = _float(self.tol_prob)
        return {"name": self.name.text(), "criticality": self.criticality.currentData(),
                "business_unit_id": self.unit.currentData(), "owner_id": self.owner.currentData(),
                "service_ids": _checked(self.services), "kpi": self.kpi.text().strip() or None,
                "target_date": self.target.text().strip() or None, "tolerance_loss": _float(self.tol_loss),
                "tolerance_probability": None if prob is None else prob / 100,
                "description": self.description.toPlainText().strip() or None}


def _amount_edit(value: Optional[float], hint: str) -> QLineEdit:
    """An amount in whole currency units, written in full (not 1e+06)."""
    w = QLineEdit("" if value is None else f"{value:.0f}" if float(value).is_integer() else f"{value}")
    w.setPlaceholderText(hint)
    return w


def _amount(w: QLineEdit) -> Optional[float]:
    """An amount as typed: 1000000, 1 000 000, 1.000.000 or 1,000,000 (thousands), or 2500,50."""
    text = w.text().strip().replace(" ", "").replace("\u00a0", "").replace("'", "")
    if not text:
        return None
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", text) and len(set(re.findall(r"[.,]", text))) == 1:
        text = re.sub(r"[.,]", "", text)
    try:
        return float(text.replace(",", "."))
    except ValueError:
        raise ValueError(f"'{w.text()}' is not an amount") from None


class PolicyDialog(BaseDialog):
    """An insurance policy: the risks it covers, its terms per event and per year, and its premium."""

    def __init__(self, svc: RiskService, policy: Optional[InsurancePolicy] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit policy" if policy else "New policy", policy is not None, parent)
        p = policy
        self.name = QLineEdit(p.name if p else "")
        self.status = QComboBox()
        self.status.addItem("In force (in the net figures)", "IN_FORCE")
        self.status.addItem("Proposed (an alternative, see Decisions)", "PROPOSED")
        self.status.setCurrentIndex(max(0, self.status.findData(p.status if p else "IN_FORCE")))
        self.insurer = QLineEdit((p.insurer or "") if p else "")
        self.number = QLineEdit((p.policy_number or "") if p else "")
        self.owner = _person_combo(svc, p.owner_id if p else None)
        self.risks = _check_list(svc.list_risks(), set(p.risk_ids) if p else set(), height=120)
        self.deductible = _amount_edit(p.deductible if p and p.deductible else None, "per event; empty: none")
        self.limit = _amount_edit(p.limit if p else None, "per event; empty: no limit")
        self.agg_deductible = _amount_edit(p.aggregate_deductible if p and p.aggregate_deductible else None,
                                           "per year; empty: none")
        self.agg_limit = _amount_edit(p.aggregate_limit if p else None, "per year; empty: no limit")
        self.premium = _amount_edit(p.premium if p and p.premium else None, "per year")
        self.renewal = _date_edit(p.renewal_date if p else None, "YYYY-MM-DD")
        hint = QLabel("Of each event the insurer pays the loss above the deductible, up to the limit. Of a year it "
                      "pays at most the annual limit, once what it would pay is above the annual deductible.")
        hint.setWordWrap(True)
        role(hint, "muted")
        self.description = QPlainTextEdit((p.description or "") if p else "")
        self.description.setFixedHeight(50)
        for label, w in (("Name", self.name), ("Status", self.status), ("Insurer", self.insurer),
                         ("Policy number", self.number), ("Owner", self.owner), ("Risks covered", self.risks),
                         ("Deductible per event", self.deductible), ("Limit per event", self.limit),
                         ("Annual aggregate deductible", self.agg_deductible),
                         ("Annual aggregate limit", self.agg_limit), ("Premium per year", self.premium),
                         ("", hint), ("Renewal date", self.renewal), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "status": self.status.currentData(),
                "insurer": self.insurer.text().strip() or None, "policy_number": self.number.text().strip() or None,
                "owner_id": self.owner.currentData(), "risk_ids": _checked(self.risks),
                "deductible": _amount(self.deductible) or 0.0, "limit": _amount(self.limit),
                "aggregate_deductible": _amount(self.agg_deductible) or 0.0, "aggregate_limit": _amount(self.agg_limit),
                "premium": _amount(self.premium) or 0.0, "renewal_date": self.renewal.text().strip() or None,
                "description": self.description.toPlainText().strip() or None}


class AcceptanceDialog(BaseDialog):
    """Someone's acceptance of a risk: who, when, why, how much of it and until when."""

    def __init__(self, svc: RiskService, acceptance: Optional[RiskAcceptance] = None,
                 parent: Optional[QWidget] = None, risk_id: Optional[str] = None):
        super().__init__("Edit acceptance" if acceptance else "New acceptance", acceptance is not None, parent)
        a = acceptance
        self.risk = QComboBox()
        for r in svc.list_risks():
            self.risk.addItem(r.name, r.id)
        self.risk.setCurrentIndex(max(0, self.risk.findData(a.risk_id if a else risk_id)))
        self.risk.setEnabled(a is None)
        self.party = QComboBox()
        for text, value in (("Us", "INTERNAL"), ("A customer", "CUSTOMER"), ("A regulator", "REGULATOR")):
            self.party.addItem(text, value)
        self.party.setCurrentIndex(max(0, self.party.findData(a.party if a else "INTERNAL")))
        self.customer = QComboBox()
        self.customer.addItem("(none)", None)
        for c in svc.list_customers():
            self.customer.addItem(c.name, c.id)
        self.customer.setCurrentIndex(max(0, self.customer.findData(a.customer_id if a else None)))
        self.person = _person_combo(svc, a.accepted_by_id if a else None)
        self.person.setItemText(0, "(someone else: write the name)")
        self.by = QLineEdit(a.accepted_by if a else "")
        self.on = _date_edit(a.accepted_on if a else date.today().isoformat(), "YYYY-MM-DD")
        self.until = _date_edit(a.valid_until if a else None, "YYYY-MM-DD; then it is decided again")
        self.withdrawn = _date_edit(a.withdrawn_on if a else None, "YYYY-MM-DD, when it no longer holds")
        self.scope = QLineEdit((a.scope or "") if a else "")
        self.scope.setPlaceholderText("what of the risk is accepted, and on which conditions")
        self.justification = QPlainTextEdit(a.justification if a else "")
        self.justification.setFixedHeight(70)
        self.reference = QLineEdit((a.reference or "") if a else "")
        self.reference.setPlaceholderText("where the decision is written down, e.g. minutes")
        hint = QLabel("Record a decision someone has made: until when it holds and where it is written down are "
                      "required, and it cannot be changed afterwards. The risk's expected loss and its loss in the "
                      "worst 1% of years are kept with it; when either has risen by more than 5% since, the "
                      "acceptance is up for a new decision.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Risk", self.risk), ("Accepted by", self.party), ("Customer", self.customer),
                         ("Person", self.person), ("Name", self.by), ("Accepted on", self.on),
                         ("Valid until", self.until), ("Withdrawn on", self.withdrawn), ("Scope", self.scope),
                         ("Justification", self.justification), ("Reference", self.reference), ("", hint)):
            self.form.addRow(label, w)
        self.form.setRowVisible(self.withdrawn, a is not None)
        self.reason.setPlaceholderText("Recorded in the audit log")
        if a is None:
            self.form.addRow("If more than a month old: why now", self.reason)
        else:   # what was decided is locked: another date or name is a new decision
            for w in (self.party, self.customer, self.person, self.by, self.on, self.until, self.scope):
                w.setEnabled(False)
            self.justification.setReadOnly(True)
            self.withdrawn.setEnabled(a.withdrawn_on is None)
        self.party.currentIndexChanged.connect(self._shown)
        self.person.currentIndexChanged.connect(self._shown)
        self._shown()
        self.finish()

    def _shown(self) -> None:
        self.form.setRowVisible(self.customer, self.party.currentData() == "CUSTOMER")
        self.form.setRowVisible(self.by, self.person.currentData() is None)

    def values(self) -> Dict[str, Any]:
        if self.editing:
            return {"reference": self.reference.text().strip() or None,
                    "withdrawn_on": self.withdrawn.text().strip() or None}
        out = {"risk_id": self.risk.currentData(), "party": self.party.currentData(),
               "customer_id": self.customer.currentData() if self.party.currentData() == "CUSTOMER" else None,
               "accepted_by_id": self.person.currentData(), "accepted_on": self.on.text().strip() or None,
               "valid_until": self.until.text().strip() or None, "scope": self.scope.text().strip() or None,
               "justification": self.justification.toPlainText().strip(),
               "reference": self.reference.text().strip() or None}
        if self.person.currentData() is None:
            out["accepted_by"] = self.by.text().strip()
        return out


def _lines(text: str) -> List[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


class DecisionDialog(BaseDialog):
    """Something to decide: the options, the assumptions, what could go wrong, and what it is about."""

    def __init__(self, svc: RiskService, decision: Optional[Decision] = None, parent: Optional[QWidget] = None,
                 replaces: Optional[Decision] = None):
        super().__init__("Edit decision" if decision else "New decision", decision is not None, parent)
        d = decision or replaces
        self.replaces_id = replaces.id if replaces else None
        self.decided = bool(decision and decision.decided_on)
        self.setMinimumWidth(640)
        self.name = QLineEdit(d.name if d else "")
        self.name.setPlaceholderText("the question, e.g. How do we protect the backups?")
        self.owner = _person_combo(svc, d.owner_id if d else None)
        self.due = _date_edit(decision.due_on if decision else None, "YYYY-MM-DD, when it must be decided")
        self.description = QPlainTextEdit((d.description or "") if d else "")
        self.description.setFixedHeight(50)
        self.options = QTableWidget(6, 3)
        self.options.setHorizontalHeaderLabels(["Option", "Cost a year", "Note"])
        self.options.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.options.setColumnWidth(0, 230)
        self.options.verticalHeader().setVisible(False)
        self.options.setFixedHeight(150)
        given = d.options if d else [{"name": tr("Do nothing"), "cost": 0.0, "note": None}]
        self.options.setRowCount(max(6, len(given) + 2))
        for i, o in enumerate(given):
            cost = o.get("cost")
            for j, text in enumerate((o["name"], "" if cost is None else f"{cost:.0f}", o.get("note") or "")):
                self.options.setItem(i, j, QTableWidgetItem(text))
        self.assumptions = QPlainTextEdit("\n".join(d.assumptions) if d else "")
        self.assumptions.setPlaceholderText("one per line: what must hold for the choice to be right")
        self.assumptions.setFixedHeight(60)
        self.premortem = QPlainTextEdit((d.premortem or "") if d else "")
        self.premortem.setPlaceholderText("Imagine that it went wrong a year from now: what was the likeliest cause?")
        self.premortem.setFixedHeight(50)
        self.about: Dict[str, QListWidget] = {}
        tabs = QTabWidget()
        for text, field, items in (("Risks", "risk_ids", svc.list_risks()), ("Controls", "control_ids", svc.list_controls()),
                                   ("Suppliers", "supplier_ids", svc.list_suppliers()),
                                   ("Objectives", "objective_ids", svc.list_objectives()),
                                   ("Early signals (KRIs)", "kri_ids", svc.list_kris())):
            self.about[field] = _check_list(items, getattr(d, field) if d else [])
            tabs.addTab(self.about[field], text)
        self.reference = QLineEdit((decision.reference or "") if decision else "")
        self.reference.setPlaceholderText("where the decision is written down, e.g. minutes")
        hint = QLabel("It was decided, so only who follows it up, the reference and more controls can be changed. "
                      "Look back at it, or decide again, when it no longer holds.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("To decide", self.name), ("Followed up by", self.owner), ("Decide by", self.due),
                         ("Description", self.description), ("Options", self.options),
                         ("Assumptions", self.assumptions), ("What could go wrong", self.premortem),
                         ("What it is about", tabs), ("Reference", self.reference), ("", hint)):
            self.form.addRow(label, w)
        self.form.setRowVisible(hint, self.decided)
        self.form.setRowVisible(self.reference, self.decided)
        if self.decided:
            for w in (self.name, self.due, self.description, self.options, self.assumptions, self.premortem,
                      *(x for field, x in self.about.items() if field != "control_ids")):
                w.setEnabled(False)
        self.finish()

    def values(self) -> Dict[str, Any]:
        owner = self.owner.currentData()
        if self.decided:
            return {"owner_id": owner, "reference": self.reference.text().strip() or None,
                    "control_ids": _checked(self.about["control_ids"])}
        options = []
        for i in range(self.options.rowCount()):
            name, cost, note = ((item.text().strip() if (item := self.options.item(i, j)) else "") for j in range(3))
            if name or cost or note:
                options.append({"name": name, "cost": _amount(QLineEdit(cost)), "note": note or None})
        out = {"name": self.name.text().strip(), "owner_id": owner, "due_on": self.due.text().strip() or None,
               "description": self.description.toPlainText().strip() or None, "options": options,
               "assumptions": _lines(self.assumptions.toPlainText()),
               "premortem": self.premortem.toPlainText().strip() or None,
               **{field: _checked(w) for field, w in self.about.items()}}
        if self.replaces_id:
            out["replaces_id"] = self.replaces_id
        return out


class DecideDialog(BaseDialog):
    """What somebody decided: the option, who, when, why, and when to look at it again."""

    def __init__(self, svc: RiskService, decision: Optional[Decision] = None, parent: Optional[QWidget] = None):
        super().__init__("Record the decision", False, parent)
        question = QLabel(decision.name if decision else "")
        question.setWordWrap(True)
        self.chosen = QComboBox()
        self.chosen.addItem("(choose)", None)
        for o in decision.options if decision else []:
            self.chosen.addItem(o["name"], o["name"])
        self.why = QPlainTextEdit()
        self.why.setFixedHeight(70)
        self.person = _person_combo(svc, None)
        self.person.setItemText(0, "(someone else: write the name)")
        self.by = QLineEdit()
        self.on = _date_edit(date.today().isoformat(), "YYYY-MM-DD")
        self.review = _date_edit(None, "YYYY-MM-DD, when to look at it again")
        self.reference = QLineEdit((decision.reference or "") if decision else "")
        self.reference.setPlaceholderText("where the decision is written down, e.g. minutes")
        hint = QLabel("It cannot be changed afterwards. The risks' losses and the early signals as they are now are "
                      "kept with it, so that you are told when they change.")
        hint.setWordWrap(True)
        role(hint, "muted")
        self.reason.setPlaceholderText("Recorded in the audit log")
        for label, w in (("To decide", question), ("Chosen", self.chosen), ("Why", self.why),
                         ("Decided by", self.person), ("Name", self.by), ("Decided on", self.on),
                         ("Look at it again on", self.review), ("Reference", self.reference),
                         ("If more than a month old: why now", self.reason), ("", hint)):
            self.form.addRow(label, w)
        self.person.currentIndexChanged.connect(self._shown)
        self.finish()

    def _shown(self) -> None:
        self.form.setRowVisible(self.by, self.person.currentData() is None)

    def values(self) -> Dict[str, Any]:
        person = self.person.currentData()
        return {"chosen": self.chosen.currentData() or "", "reason": self.why.toPlainText().strip(),
                "review_on": self.review.text().strip() or None, "decided_on": self.on.text().strip() or None,
                "reference": self.reference.text().strip() or None,
                **({"decided_by_id": person} if person else {"decided_by": self.by.text().strip()})}


class DecisionReviewDialog(BaseDialog):
    """A look back at a decision: how its assumptions held, and whether it stands."""

    def __init__(self, svc: RiskService, decision: Optional[Dict[str, Any]] = None, parent: Optional[QWidget] = None):
        super().__init__("Look back at the decision", False, parent)
        d = decision or {"name": "", "chosen": "", "assumptions": []}
        chosen = QLabel(f"{d['name']}\n{d['chosen']}")
        chosen.setWordWrap(True)
        assumed = QLabel("\n".join(d["assumptions"]) or "–")
        assumed.setWordWrap(True)
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("How did the assumptions hold? Judge the choice on what was known then, not on "
                                     "how it turned out.")
        self.note.setFixedHeight(80)
        self.outcome = QComboBox()
        self.outcome.addItem("It stands", "STANDS")
        self.outcome.addItem("It must be decided again", "DECIDE_AGAIN")
        self.review = _date_edit(None, "YYYY-MM-DD, when to look at it again")
        for label, w in (("Decision", chosen), ("Assumptions", assumed), ("What was found", self.note),
                         ("Outcome", self.outcome), ("Look at it again on", self.review)):
            self.form.addRow(label, w)
        self.outcome.currentIndexChanged.connect(self._shown)
        self.finish()

    def _shown(self) -> None:
        self.form.setRowVisible(self.review, self.outcome.currentData() == "STANDS")

    def values(self) -> Dict[str, Any]:
        stands = self.outcome.currentData() == "STANDS"
        return {"outcome": self.outcome.currentData(), "note": self.note.toPlainText().strip(),
                "review_on": (self.review.text().strip() or None) if stands else None}


def _uncertainty_spin(value: Optional[float]) -> QDoubleSpinBox:
    """A factor of uncertainty: the true value between the estimate ÷k and ×k (90%); at 1, from the source."""
    w = QDoubleSpinBox()
    w.setRange(1.0, 20.0)
    w.setSingleStep(0.5)
    w.setDecimals(1)
    w.setSpecialValueText("from the source")
    w.setValue(value or 1.0)
    w.setToolTip("Between the estimate divided by this and times this, with 90% probability. Leave it at "
                 "'from the source' to use the source of the estimates (or calibration with incidents).")
    return w


def _spin(lo: float, hi: float, step: float, value: float, decimals: int = 2) -> QDoubleSpinBox:
    w = QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setDecimals(decimals)
    w.setValue(value)
    return w


class DriverDialog(BaseDialog):
    """A common cause behind several risks."""

    def __init__(self, svc: RiskService, driver: Optional[Driver] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit driver" if driver else "New driver", driver is not None, parent)
        d = driver
        self.name = QLineEdit(d.name if d else "")
        self.level = _spin(0.05, 20, 0.05, d.level if d else 1.0)
        self.level.setToolTip("1 = as the risks are estimated; 0.7 = 30% better; 1.5 = 50% worse")
        self.uncertainty = _spin(1.0, 10, 0.05, d.uncertainty if d else 1.0)
        self.uncertainty.setToolTip("Multiplier in a bad year (1 in 10); 1 = no year-to-year variation")
        self.owner = _person_combo(svc, d.owner_id if d else None)
        self.indicator = QLineEdit((d.indicator or "") if d else "")
        self.indicator.setPlaceholderText("what is measured, e.g. % of critical patches within 14 days")
        self.description = QPlainTextEdit((d.description or "") if d else "")
        self.description.setFixedHeight(50)
        for label, w in (("Name", self.name), ("Level", self.level), ("Bad-year multiplier", self.uncertainty),
                         ("Owner", self.owner), ("Indicator", self.indicator), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "level": round(self.level.value(), 4),
                "uncertainty": round(self.uncertainty.value(), 4), "owner_id": self.owner.currentData(),
                "indicator": self.indicator.text().strip() or None,
                "description": self.description.toPlainText().strip() or None}


class DriverEffectDialog(BaseDialog):
    """How strongly a driver moves a risk."""

    def __init__(self, svc: RiskService, effect: Optional[DriverEffect] = None, driver_id: Optional[str] = None,
                 parent: Optional[QWidget] = None):
        super().__init__("Edit driver effect" if effect else "New driver effect", effect is not None, parent)
        e = effect
        self.driver = QComboBox()
        for d in svc.list_drivers():
            self.driver.addItem(d.name, d.id)
        self.driver.setCurrentIndex(max(0, self.driver.findData(e.driver_id if e else driver_id)))
        self.risk = _risk_combo(svc, e.risk_id if e else None)
        self.driver.setEnabled(e is None)
        self.risk.setEnabled(e is None)
        self.freq = _spin(0, 3, 0.1, e.frequency_sensitivity if e else 1.0, 1)
        self.impact = _spin(0, 3, 0.1, e.impact_sensitivity if e else 0.0, 1)
        hint = QLabel("Sensitivity 1: the risk moves in proportion to the driver; 0.5 weaker, 2 stronger, 0 not at all.")
        hint.setWordWrap(True)
        role(hint, "muted")
        self.rationale = QLineEdit((e.rationale or "") if e else "")
        for label, w in (("Driver", self.driver), ("Risk", self.risk), ("Frequency sensitivity", self.freq),
                         ("Loss sensitivity", self.impact), ("", hint), ("Rationale", self.rationale)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"driver_id": self.driver.currentData(), "risk_id": self.risk.currentData(),
                "frequency_sensitivity": round(self.freq.value(), 2), "impact_sensitivity": round(self.impact.value(), 2),
                "rationale": self.rationale.text().strip() or None}


class ScenarioDialog(BaseDialog):
    """A "what if the world turns": drivers at other levels, risks hit harder, and an optional outage."""

    def __init__(self, svc: RiskService, scenario: Optional[Scenario] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit scenario" if scenario else "New scenario", scenario is not None, parent)
        self.setMinimumWidth(680)
        s = scenario
        self.name = QLineEdit(s.name if s else "")
        self.likelihood = QLineEdit((s.likelihood or "") if s else "")
        self.likelihood.setPlaceholderText("free text, e.g. plausible within 5 years")
        self.description = QPlainTextEdit((s.description or "") if s else "")
        self.description.setFixedHeight(50)
        levels = dict(s.driver_levels) if s else {}
        self.drivers = QTableWidget(0, 3)
        self.drivers.setHorizontalHeaderLabels(["Driver", "Today", "In the scenario"])
        self._driver_spins: Dict[str, QDoubleSpinBox] = {}
        for d in sorted(svc.list_drivers(), key=lambda d: d.name):
            row = self.drivers.rowCount()
            self.drivers.insertRow(row)
            self.drivers.setItem(row, 0, QTableWidgetItem(d.name))
            self.drivers.setItem(row, 1, QTableWidgetItem(f"{d.level:g}"))
            spin = _spin(0.05, 20, 0.1, levels.get(d.id, d.level))
            self.drivers.setCellWidget(row, 2, spin)
            self._driver_spins[d.id] = spin
        self._driver_today = {d.id: d.level for d in svc.list_drivers()}
        factors = dict(s.risk_factors) if s else {}
        self.risks = QTableWidget(0, 3)
        self.risks.setHorizontalHeaderLabels(["Risk", "Frequency x", "Loss x"])
        self._risk_spins: Dict[str, tuple] = {}
        for r in sorted(svc.list_risks(), key=lambda r: r.name):
            row = self.risks.rowCount()
            self.risks.insertRow(row)
            self.risks.setItem(row, 0, QTableWidgetItem(r.name))
            f = factors.get(r.id, {})
            freq, loss = _spin(0.01, 100, 0.1, f.get("frequency", 1.0)), _spin(0.01, 100, 0.1, f.get("impact", 1.0))
            self.risks.setCellWidget(row, 1, freq)
            self.risks.setCellWidget(row, 2, loss)
            self._risk_spins[r.id] = (freq, loss)
        for table in (self.drivers, self.risks):
            table.verticalHeader().setVisible(False)
            table.setEditTriggers(QTableWidget.NoEditTriggers)
            table.resizeColumnsToContents()
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)  # names get the spare width
            table.setMinimumHeight(140)
        self.outage = QComboBox()
        self.outage.addItem("(none)", None)
        for sup in sorted(svc.list_suppliers(), key=lambda x: x.name):
            self.outage.addItem(f"Supplier: {sup.name}", f"supplier:{sup.id}")
        for srv in sorted(svc.list_services(), key=lambda x: x.name):
            self.outage.addItem(f"Service: {srv.name}", f"service:{srv.id}")
        if s and (s.outage_supplier_id or s.outage_service_id):
            data = f"supplier:{s.outage_supplier_id}" if s.outage_supplier_id else f"service:{s.outage_service_id}"
            self.outage.setCurrentIndex(max(0, self.outage.findData(data)))
        self.hours = _hours(s.outage_hours if s else None)
        hint = QLabel("Multipliers of 1 and driver levels as today change nothing and are not stored.")
        hint.setWordWrap(True)
        role(hint, "muted")
        for label, w in (("Name", self.name), ("Likelihood", self.likelihood), ("Description", self.description),
                         ("Drivers", self.drivers), ("Risks hit harder", self.risks), ("", hint),
                         ("Outage of", self.outage), ("Outage hours", self.hours)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        levels = {did: round(spin.value(), 4) for did, spin in self._driver_spins.items()
                  if abs(spin.value() - self._driver_today[did]) > 1e-9}
        factors = {}
        for rid, (freq, loss) in self._risk_spins.items():
            f = {k: round(w.value(), 4) for k, w in (("frequency", freq), ("impact", loss)) if abs(w.value() - 1) > 1e-9}
            if f:
                factors[rid] = f
        source = self.outage.currentData()
        kind, _, source_id = (source or "").partition(":")
        return {"name": self.name.text(), "likelihood": self.likelihood.text().strip() or None,
                "description": self.description.toPlainText().strip() or None,
                "driver_levels": levels, "risk_factors": factors,
                "outage_supplier_id": source_id if kind == "supplier" else None,
                "outage_service_id": source_id if kind == "service" else None,
                "outage_hours": _float(self.hours) if source else None}



# -- threats (docs/THREATS.md) -------------------------------------------------------------------------------

ATTACK_NOTE = "MITRE ATT&CK is a trademark of The MITRE Corporation."


class ThreatActorDialog(BaseDialog):
    """Who could attack or cause harm, optionally matched to a MITRE ATT&CK group."""

    def __init__(self, svc: RiskService, actor: Optional[ThreatActor] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit threat actor" if actor else "New threat actor", actor is not None, parent)
        a = actor
        self.name = QLineEdit(a.name if a else "")
        self.actor_type = _enum_combo(THREAT_ACTOR_TYPES, a.actor_type if a else "CRIMINAL")
        self.motivation = QLineEdit((a.motivation or "") if a else "")
        self.motivation.setPlaceholderText("e.g. money, espionage, disruption")
        self.capability = QSpinBox()
        self.capability.setRange(0, 5)
        self.capability.setSpecialValueText("Not rated")
        self.capability.setValue((a.capability or 0) if a else 0)
        self.capability.setToolTip("1 = opportunist, 5 = the most capable")
        self.group = QLineEdit((a.attack_group_id or "") if a else "")
        self.group.setPlaceholderText("the MITRE ATT&CK group it matches, e.g. G0034")
        self.description = QPlainTextEdit((a.description or "") if a else "")
        self.description.setFixedHeight(60)
        for label, w in (("Name", self.name), ("Type", self.actor_type), ("Motivation", self.motivation),
                         ("Capability (1-5)", self.capability), ("ATT&CK group", self.group),
                         ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "actor_type": self.actor_type.currentData(),
                "motivation": self.motivation.text().strip() or None, "capability": self.capability.value() or None,
                "attack_group_id": self.group.text().strip() or None,
                "description": self.description.toPlainText().strip() or None}


class ThreatDialog(BaseDialog):
    """What could happen: the actors behind it and the MITRE ATT&CK techniques they use."""

    def __init__(self, svc: RiskService, threat: Optional[Threat] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit threat" if threat else "New threat", threat is not None, parent)
        t = threat
        self.name = QLineEdit(t.name if t else "")
        self.actors = _check_list(svc.list_threat_actors(), set(t.actor_ids) if t else set(), height=90)
        self.techniques = QLineEdit(_csv(t.technique_ids) if t else "")
        self.techniques.setPlaceholderText("ATT&CK techniques, e.g. T1566.001, T1486")
        cat = svc.attack_catalogue()
        hint = QLabel(("Names and tactics come from the uploaded catalogue (Reference data). " if cat else
                       "No ATT&CK catalogue is uploaded, so IDs are only checked by their form. ") + ATTACK_NOTE)
        hint.setWordWrap(True)
        role(hint, "muted")
        self.description = QPlainTextEdit((t.description or "") if t else "")
        self.description.setFixedHeight(60)
        for label, w in (("Name", self.name), ("Carried out by", self.actors), ("ATT&CK techniques", self.techniques),
                         ("", hint), ("Description", self.description)):
            self.form.addRow(label, w)
        if not self.actors.count():
            self.form.setRowVisible(self.actors, False)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "actor_ids": _checked(self.actors),
                "technique_ids": _split(self.techniques.text()),
                "description": self.description.toPlainText().strip() or None}


class WeaknessDialog(BaseDialog):
    """What would let a threat succeed here: a technical flaw, a process gap, people, a supplier."""

    def __init__(self, svc: RiskService, weakness: Optional[Weakness] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit weakness" if weakness else "New weakness", weakness is not None, parent)
        w = weakness
        self.name = QLineEdit(w.name if w else "")
        self.weakness_type = _enum_combo(WEAKNESS_TYPES, w.weakness_type if w else "TECHNICAL")
        self.assets = _check_list(svc.list_assets(), set(w.asset_ids) if w else set(), height=90)
        self.cves = QLineEdit(_csv(w.cves) if w else "")
        self.cves.setPlaceholderText("CVE numbers, e.g. CVE-2024-3400 (open scan findings with them are shown)")
        self.unit = _choice_combo(svc.list_business_units(), w.business_unit_id if w else None, "(no unit)")
        self.owner = _person_combo(svc, w.owner_id if w else None)
        self.description = QPlainTextEdit((w.description or "") if w else "")
        self.description.setFixedHeight(60)
        for label, x in (("Name", self.name), ("Type", self.weakness_type), ("Assets", self.assets),
                         ("CVEs", self.cves), ("Organisation", self.unit), ("Owner", self.owner),
                         ("Description", self.description)):
            self.form.addRow(label, x)
        if not self.assets.count():
            self.form.setRowVisible(self.assets, False)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text(), "weakness_type": self.weakness_type.currentData(),
                "asset_ids": _checked(self.assets), "cves": _split(self.cves.text()),
                "business_unit_id": self.unit.currentData(), "owner_id": self.owner.currentData(),
                "description": self.description.toPlainText().strip() or None}



# -- the matrix ------------------------------------------------------------------------------------------------

class DimensionDialog(BaseDialog):
    """A way to look across the line organisation: product, project, geography, legal entity ..."""

    def __init__(self, svc: RiskService, dimension: Optional[OrgDimension] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit dimension" if dimension else "New dimension", dimension is not None, parent)
        d = dimension
        self.name = QLineEdit(d.name if d else "")
        self.name.setPlaceholderText("e.g. Product, Project, Geography, Legal entity")
        self.description = QPlainTextEdit((d.description or "") if d else "")
        self.description.setFixedHeight(60)
        self.accountable = QCheckBox("It places accountability: each risk has exactly one owner in it")
        self.accountable.setChecked(bool(d and d.accountable))
        for label, w in (("Name", self.name), ("Description", self.description), ("", self.accountable)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text().strip(), "description": self.description.toPlainText().strip() or None,
                "accountable": self.accountable.isChecked()}


class NodeDialog(BaseDialog):
    """One value of a dimension, e.g. "Denmark" below "Nordics"."""

    def __init__(self, svc: RiskService, node: Optional[OrgNode] = None, dimension_id: Optional[str] = None,
                 parent_id: Optional[str] = None, parent: Optional[QWidget] = None):
        super().__init__("Edit value" if node else "New value", node is not None, parent)
        n = node
        dimension_id = n.dimension_id if n else dimension_id
        self.name = QLineEdit(n.name if n else "")
        self.code = QLineEdit((n.code or "") if n else "")
        below = set()
        if n:  # a value cannot be placed below itself or below a value under it
            nodes = svc.list_org_nodes(dimension_id)
            below, grew = {n.id}, True
            while grew:
                more = {x.id for x in nodes if x.parent_id in below} - below
                grew = bool(more)
                below |= more
        candidates = [x for x in (svc.list_org_nodes(dimension_id) if dimension_id else []) if x.id not in below]
        self.parent_node = _choice_combo(candidates, n.parent_id if n else parent_id, "(top level)")
        self.owner = _person_combo(svc, n.owner_id if n else None)
        self.description = QPlainTextEdit((n.description or "") if n else "")
        self.description.setFixedHeight(60)
        for label, w in (("Name", self.name), ("Code", self.code), ("Below", self.parent_node),
                         ("Owner", self.owner), ("Description", self.description)):
            self.form.addRow(label, w)
        self.finish()

    def values(self) -> Dict[str, Any]:
        return {"name": self.name.text().strip(), "code": self.code.text().strip() or None,
                "parent_id": self.parent_node.currentData(), "owner_id": self.owner.currentData(),
                "description": self.description.toPlainText().strip() or None}


class LoginDialog(QDialog):
    """Local RiskMesh account. (Single sign-on is for the web app; ask an admin for a local account.)"""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc = svc
        self.user = None
        self.setWindowTitle("Sign in to RiskMesh")
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.username = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        form.addRow("Username", self.username)
        form.addRow("Password", self.password)
        layout.addLayout(form)
        self.message = QLabel("")
        role(self.message, "error")
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Sign in")
        buttons.accepted.connect(self.try_login)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def try_login(self) -> None:
        from ..domain.errors import AuthenticationError
        try:
            self.user = self.svc.authenticate(self.username.text().strip(), self.password.text())
        except AuthenticationError as e:
            self.message.setText(str(e))
            self.password.clear()
            return
        self.accept()


class ManagementReportDialog(QDialog):
    """The report for management and the board as Word or PowerPoint (services/management_report.py)."""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc = svc
        self.setWindowTitle("Management report")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("What the figures say, for management and the board: the expected loss and the bad "
                                "years, appetite, the largest risks, who causes the bad years, the controls worth "
                                "doing next, the change since the last closed period and how far the figures can "
                                "be relied on."))
        form = QFormLayout()
        self.unit = QComboBox()
        self.unit.addItem("The whole organisation", None)
        for u in sorted(svc.list_business_units(), key=lambda u: u.name.lower()):
            self.unit.addItem(u.name, u.id)
        self.language = QComboBox()
        self.language.addItem("English", "en")
        self.language.addItem("Dansk", "da")
        from . import i18n
        self.language.setCurrentIndex(max(0, self.language.findData(i18n.language())))   # as the application
        form.addRow("Scope", self.unit)
        form.addRow("Language", self.language)
        layout.addLayout(form)
        bar = QHBoxLayout()
        word = QPushButton("Word…")
        word.setProperty("primary", True)
        word.clicked.connect(self.save_word)
        slides = QPushButton("PowerPoint…")
        slides.clicked.connect(self.save_slides)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        for b in (word, slides):
            bar.addWidget(b)
        bar.addStretch()
        bar.addWidget(close)
        layout.addLayout(bar)

    def save_word(self) -> None:
        self.save("docx")

    def save_slides(self) -> None:
        self.save("pptx")

    def save(self, kind: str) -> Optional[str]:
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        names = {"docx": "Word document (*.docx)", "pptx": "PowerPoint presentation (*.pptx)"}
        path, _ = QFileDialog.getSaveFileName(self, "Save the management report", f"riskmesh-report.{kind}",
                                              names[kind])
        if not path:
            return None
        make = self.svc.management_report_docx if kind == "docx" else self.svc.management_report_pptx
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            content = make(self.unit.currentData(), self.language.currentData())
            with open(path, "wb") as f:
                f.write(content)
        except (DomainError, OSError) as exc:
            QMessageBox.warning(self, "Management report", str(exc))
            return None
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(self, "Management report", f"Saved to {path}")
        return path


PLAIN_CSV, DANISH_CSV = "CSV file (*.csv)", "CSV for a Danish Excel (*.csv)"


class RegisterDialog(QDialog):
    """The risk register for reading, as Excel or CSV (services/register.py)."""

    def __init__(self, svc: RiskService, unit_id: Optional[str] = None, shown: Optional[List[str]] = None,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc, self.shown = svc, shown
        self.setWindowTitle("Risk register")
        layout = QVBoxLayout(self)
        about = QLabel("A register to read: each risk with its owner, controls, expected loss, P50, P80, P90 and "
                       "scores, all from one calculation, which can take a minute the first time. It cannot be "
                       "imported again.")
        about.setWordWrap(True)
        layout.addWidget(about)
        form = QFormLayout()
        self.unit = QComboBox()
        self.unit.addItem("The whole organisation", None)
        for u in sorted(svc.list_business_units(), key=lambda u: u.name.lower()):
            self.unit.addItem(u.name, u.id)
        self.unit.setCurrentIndex(max(0, self.unit.findData(unit_id)))
        self.language = QComboBox()
        self.language.addItem("English", "en")
        self.language.addItem("Dansk", "da")
        from . import i18n
        self.language.setCurrentIndex(max(0, self.language.findData(i18n.language())))   # as the application
        form.addRow("Scope", self.unit)
        form.addRow("Language", self.language)
        layout.addLayout(form)
        self.only_shown = QCheckBox("Only the risks shown in the list")
        self.only_shown.setVisible(shown is not None)
        self.only_shown.toggled.connect(self.describe)
        layout.addWidget(self.only_shown)
        self.included = QLabel()
        self.included.setWordWrap(True)
        layout.addWidget(self.included)
        bar = QHBoxLayout()
        self.excel = QPushButton("Excel…")
        self.excel.setProperty("primary", True)
        self.excel.clicked.connect(self.save_excel)
        self.csv = QPushButton("CSV…")
        self.csv.setToolTip("The same figures with fixed column names, for a reporting tool or a Danish Excel: choose "
                            "which as the file type")
        self.csv.clicked.connect(self.save_csv)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        for b in (self.excel, self.csv):
            bar.addWidget(b)
        bar.addStretch()
        bar.addWidget(close)
        layout.addLayout(bar)
        self.unit.currentIndexChanged.connect(self.describe)
        self.describe()

    def scope(self) -> tuple:
        """(unit, chosen risks). The risks in the list are chosen as they are, whatever unit they are in."""
        chosen = self.shown if self.only_shown.isChecked() else None
        return (None if chosen is not None else self.unit.currentData()), chosen

    def describe(self) -> None:
        """What the file will include, before it is saved."""
        self.unit.setEnabled(not self.only_shown.isChecked())
        try:
            scope = self.svc.register_scope(*self.scope())
        except DomainError as exc:
            scope = None
            self.included.setText(str(exc))
        if scope:
            self.included.setText(f"{scope['count']} risks will be included. The export is recorded in the audit log."
                                  + (" There is no total of P50, P80 and P90 for chosen risks." if scope["partial"]
                                     else ""))
        for b in (self.excel, self.csv):
            b.setEnabled(scope is not None)

    def save_excel(self) -> None:
        self.save("xlsx")

    def save_csv(self) -> None:
        self.save("csv")

    def save(self, kind: str) -> Optional[str]:
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

        from . import i18n
        kinds = ["Excel workbook (*.xlsx)"]
        if kind == "csv":
            # the first is what is chosen beforehand
            kinds = [DANISH_CSV, PLAIN_CSV] if i18n.language() == "da" else [PLAIN_CSV, DANISH_CSV]
        shown = [i18n.tr(k) for k in kinds]
        path, chosen = QFileDialog.getSaveFileName(self, "Save the risk register", f"riskmesh-register.{kind}",
                                                   ";;".join(shown))
        if not path:
            return None
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            content = self.svc.export_register(kind, *self.scope(), self.language.currentData(),
                                               danish_excel=chosen in (DANISH_CSV, i18n.tr(DANISH_CSV)))
            with open(path, "wb") as f:
                f.write(content)
        except (DomainError, OSError) as exc:
            QMessageBox.warning(self, "Risk register", str(exc))
            return None
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(self, "Risk register", f"Saved to {path}")
        return path


class CustomerReportDialog(QDialog):
    """A customer's assurance report as Word or a page to print (services/customer_report.py)."""

    def __init__(self, svc: RiskService, customer_id: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc = svc
        self.setWindowTitle("Customer report")
        layout = QVBoxLayout(self)
        about = QLabel("What this customer should know about the services we deliver to it: the suppliers behind them, "
                       "the risks and controls, incidents and open points. It has only the customer's own figures. "
                       "Read it before you send it.")
        about.setWordWrap(True)
        layout.addWidget(about)
        form = QFormLayout()
        self.customer = QComboBox()
        for c in sorted(svc.list_customers(), key=lambda c: c.name.lower()):
            self.customer.addItem(c.name, c.id)
        self.customer.setCurrentIndex(max(0, self.customer.findData(customer_id)))
        self.language = QComboBox()
        self.language.addItem("English", "en")
        self.language.addItem("Dansk", "da")
        from . import i18n
        self.language.setCurrentIndex(max(0, self.language.findData(i18n.language())))   # as the application
        form.addRow("Customer", self.customer)
        form.addRow("Language", self.language)
        layout.addLayout(form)
        bar = QHBoxLayout()
        word = QPushButton("Word…")
        word.setProperty("primary", True)
        word.clicked.connect(self.save_word)
        page = QPushButton("Web page…")
        page.setToolTip("A page to open in a browser, print or save as PDF")
        page.clicked.connect(self.save_page)
        access = QPushButton("Customer's own access…")
        access.setToolTip("Release a report you have read, and give the customer a token to fetch it with")
        access.clicked.connect(self.open_access)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        for b in (word, page, access):
            bar.addWidget(b)
        bar.addStretch()
        bar.addWidget(close)
        layout.addLayout(bar)

    def open_access(self) -> None:
        if self.customer.currentData():
            CustomerAccessDialog(self.svc, self.customer.currentData(), self.language.currentData(), self).exec()

    def save_word(self) -> None:
        self.save("docx")

    def save_page(self) -> None:
        self.save("html")

    def save(self, kind: str) -> Optional[str]:
        import re

        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        names = {"docx": "Word document (*.docx)", "html": "Web page (*.html)"}
        customer_id = self.customer.currentData()
        safe = re.sub(r"[^\w-]+", "-", self.svc.get_customer(customer_id).name).strip("-") or "customer"
        path, _ = QFileDialog.getSaveFileName(self, "Save the customer report", f"riskmesh-{safe}.{kind}", names[kind])
        if not path:
            return None
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            language = self.language.currentData()
            content = (self.svc.customer_report_docx(customer_id, language) if kind == "docx" else
                       self.svc.customer_report_html(customer_id, language).encode("utf-8"))
            with open(path, "wb") as f:
                f.write(content)
        except (DomainError, OSError, ValueError) as exc:
            QMessageBox.warning(self, "Customer report", str(exc))
            return None
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(self, "Customer report", f"Saved to {path}")
        return path


class CustomerAccessDialog(QDialog):
    """What a customer can fetch itself: releases of its report, and its tokens (services/customer_access.py)."""

    STATES = {"draft": "Draft", "released": "Released", "withdrawn": "Withdrawn"}

    def __init__(self, svc: RiskService, customer_id: str = "", language: str = "en", parent: Optional[QWidget] = None):
        from .widgets import Table
        super().__init__(parent)
        self.svc, self.language = svc, language
        self.customer_id = customer_id or min(svc.list_customers(), key=lambda c: c.name.lower()).id
        self.admin = svc.role in (None, "admin")
        self.setWindowTitle("Customer's own access")
        self.resize(820, 600)
        layout = QVBoxLayout(self)
        name = QLabel(svc.get_customer(self.customer_id).name)
        name.setProperty("heading", True)
        layout.addWidget(name)
        about = QLabel("The customer fetches the newest released report with its token, and can see nothing else. "
                       "A draft is the report as it was when you prepared it: read it, then release it. It works "
                       "when RiskMesh runs as a server with a login.")
        about.setWordWrap(True)
        layout.addWidget(about)
        self.now = QLabel()
        self.now.setWordWrap(True)
        layout.addWidget(self.now)
        self.sections = {}
        chosen = QHBoxLayout()
        chosen.addWidget(QLabel("In the next draft:"))
        for key, text in (("penalties", "Penalties to the customer"), ("open_points", "What is still missing"),
                          ("exit", "Help when leaving us")):
            self.sections[key] = QCheckBox(text)
            self.sections[key].setChecked(True)
            chosen.addWidget(self.sections[key])
        chosen.addStretch()
        layout.addLayout(chosen)
        self.releases = Table(["Report no.", "State", "Prepared", "Prepared by", "Released", "Released by"], numeric=[0])
        layout.addWidget(self.releases, 1)
        self.read_button, self.release_button, self.withdraw_button = self._bar(layout, (
            ("Prepare a draft", self.prepare, True), ("Read…", self.read, True),
            ("Release", self.release, self.admin), ("Withdraw…", self.withdraw, self.admin)))[1:]
        layout.addWidget(QLabel("The customer's tokens"))
        self.tokens = Table(["Name", "Created", "Expires", "Last used", "State"])
        layout.addWidget(self.tokens, 1)
        self.revoke_button = self._bar(layout, (("New token…", self.new_token, self.admin),
                                                ("Revoke", self.revoke, self.admin)))[1]
        self.releases.itemSelectionChanged.connect(self.show_chosen)
        self.tokens.itemSelectionChanged.connect(self.show_chosen)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        end = QHBoxLayout()
        end.addStretch()
        end.addWidget(close)
        layout.addLayout(end)
        self.refresh()

    @staticmethod
    def _bar(layout: QVBoxLayout, buttons: Any) -> List[QPushButton]:
        bar, made = QHBoxLayout(), []
        for text, slot, allowed in buttons:
            b = QPushButton(text)
            b.setEnabled(allowed)
            b.clicked.connect(slot)
            bar.addWidget(b)
            made.append(b)
        bar.addStretch()
        layout.addLayout(bar)
        return made

    def refresh(self) -> None:
        when = lambda v: (v or "")[:16].replace("T", " ")
        rows = self.svc.customer_releases(self.customer_id)
        self.releases.fill([[r.number, self.STATES[r.status], when(r.created_at), r.prepared_by or "",
                             when(r.released_at), r.released_by or ""] for r in rows], keys=[r.id for r in rows])
        current = self.svc.current_customer_release(self.customer_id)
        self.now.setText(f"The customer can fetch report {current.number} now." if current else
                         "The customer can fetch nothing now.")
        tokens = self.svc.customer_tokens(self.customer_id) if self.admin else []
        now = datetime.now(timezone.utc).isoformat()
        self.tokens.fill([[t.name or "", when(t.created_at), (t.expires_at or "")[:10], when(t.last_used_at),
                           "revoked" if t.revoked else "expired" if (t.expires_at or "") < now else "working"]
                          for t in tokens], keys=[t.id for t in tokens])
        self.show_chosen()

    def show_chosen(self) -> None:
        key, token = self.releases.selected_key(), self.tokens.selected_key()
        state = self.svc.get_customer_release(key).status if key else None
        self.read_button.setEnabled(state is not None)
        self.release_button.setEnabled(self.admin and state == "draft")
        self.withdraw_button.setEnabled(self.admin and state == "released")
        self.revoke_button.setEnabled(self.admin and token is not None)

    def _do(self, work: Any) -> Any:
        """Runs it, says why when it is refused, and shows what is there now. True or its result when it went well."""
        from PySide6.QtWidgets import QApplication, QMessageBox
        QApplication.setOverrideCursor(Qt.WaitCursor)
        problem, done = None, None
        try:
            done = work()
        except (DomainError, OSError, ValueError) as exc:
            problem = str(exc)
        finally:
            QApplication.restoreOverrideCursor()
        if problem:
            QMessageBox.warning(self, "Customer's own access", problem)
            return None
        self.refresh()
        return True if done is None else done

    def prepare(self) -> None:
        left_out = [key for key, box in self.sections.items() if not box.isChecked()]
        self._do(lambda: self.svc.prepare_customer_release(self.customer_id, left_out))

    def read(self) -> None:
        from PySide6.QtWidgets import QTextBrowser
        key = self.releases.selected_key()
        if not key:
            return
        page = self._do(lambda: self.svc.customer_release_html(key, self.language))
        if not page:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("What the customer gets")
        dialog.resize(900, 700)
        layout = QVBoxLayout(dialog)
        text = QTextBrowser()
        text.setOpenLinks(False)
        text.setHtml(page)
        layout.addWidget(text)
        dialog.exec()

    def release(self) -> None:
        from PySide6.QtWidgets import QMessageBox
        key = self.releases.selected_key()
        if key and QMessageBox.question(self, "Release", "Have you read the draft? The customer can fetch it as soon "
                                        "as it is released.") == QMessageBox.Yes:
            self._do(lambda: self.svc.release_customer_report(key))

    def withdraw(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        key = self.releases.selected_key()
        if not key:
            return
        reason, ok = QInputDialog.getText(self, "Withdraw", "Why is it withdrawn? The customer can then fetch nothing "
                                          "until you release another. A copy it already has stays with it.")
        if ok:
            self._do(lambda: self.svc.withdraw_customer_release(key, reason))

    def new_token(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        days, ok = QInputDialog.getInt(self, "New token", "How many days does it last?", 365, 1, 366)
        made = self._do(lambda: self.svc.issue_customer_token(self.customer_id, days=days)) if ok else None
        if made:
            self.show_token(made[0])

    def show_token(self, token: str) -> None:
        from PySide6.QtWidgets import QApplication
        dialog = QDialog(self)
        dialog.setWindowTitle("New token")
        layout = QVBoxLayout(dialog)
        about = QLabel("Give this token to the customer in a safe way. It is shown only now. It opens "
                       "/api/customer-report, .html and .docx, and nothing else.")
        about.setWordWrap(True)
        layout.addWidget(about)
        field = QLineEdit(token)
        field.setReadOnly(True)
        field.setMinimumWidth(460)
        layout.addWidget(field)
        copy_it = QPushButton("Copy the token")
        copy_it.clicked.connect(lambda: QApplication.clipboard().setText(token))
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        bar = QHBoxLayout()
        bar.addWidget(copy_it)
        bar.addStretch()
        bar.addWidget(close)
        layout.addLayout(bar)
        dialog.exec()

    def revoke(self) -> None:
        from PySide6.QtWidgets import QMessageBox
        key = self.tokens.selected_key()
        if key and QMessageBox.question(self, "Revoke", "Revoke this token? It stops working at once.") \
                == QMessageBox.Yes:
            self._do(lambda: self.svc.revoke_customer_token(key))


class ModelCardDialog(QDialog):
    """
    The model card of an analysis run, or of the figures as the reports calculate them: what they rest
    on and the conditions for using them (domain/modelcard.py). The checks run in the background.
    """

    def __init__(self, svc: RiskService, unit_id: Optional[str] = None, run_id: Optional[str] = None,
                 parent: Optional[QWidget] = None, card: Optional[Dict[str, Any]] = None):
        super().__init__(parent)
        from PySide6.QtWidgets import QTextBrowser

        from .widgets import Background
        self.svc, self.unit_id, self.run_id = svc, unit_id, run_id
        self.setWindowTitle("Model card")
        self.resize(820, 760)
        layout = QVBoxLayout(self)
        self.text = QTextBrowser()
        self.text.setOpenExternalLinks(False)
        layout.addWidget(self.text, 1)
        bar = QHBoxLayout()
        self.check = QPushButton("Add the checks (dependence and ranges)")
        self.check.setToolTip("Also calculates the dependence bounds and the ranges from the uncertainty of the "
                              "estimates; slower, and it runs in the background")
        self.check.clicked.connect(self.add_checks)
        save = QPushButton("Save as Markdown…")
        save.clicked.connect(self.save)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        for w in (self.check, save):
            bar.addWidget(w)
        bar.addStretch(1)
        bar.addWidget(close)
        layout.addLayout(bar)
        self.background = Background(self)
        self.card: Optional[Dict[str, Any]] = None
        if card is not None:  # a card that was kept (a closed period's): as it was, without new checks
            self.show_card(card)
            self.check.hide()
            return
        try:
            self.show_card(svc.model_card(unit_id, run_id))
        except (DomainError, ValueError) as e:
            self.text.setPlainText(str(e))
            self.check.setEnabled(False)

    def show_card(self, card: Dict[str, Any]) -> None:
        self.card = card
        self.text.setMarkdown(card["markdown"])

    def add_checks(self) -> None:
        import functools
        self.background.start("Model card", functools.partial(self.svc.model_card, self.unit_id, self.run_id, True),
                              self._checked)

    def _checked(self, work: Any) -> None:
        from ..services.closing import PreparationStopped
        from .widgets import show_error
        try:
            card = work.result()
        except PreparationStopped:
            return
        except (DomainError, ValueError, OSError) as e:
            show_error(self, e)
            return
        self.show_card(card)
        self.check.setEnabled(False)

    def save(self) -> None:
        if not self.card:
            return
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(self, "Save the model card", "model-card.md", "Markdown (*.md)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.card["markdown"])


class ApplicabilityDialog(QDialog):
    """
    One line of the statement of applicability: whether a catalogue control applies and why. A relevant
    one is best justified by the assessed risks it treats; those your controls of it act on are ticked
    to begin with. A text says what risks cannot (a law, a contract), and is required when it does not
    apply.
    """

    def __init__(self, svc: RiskService, row: Optional[Dict[str, Any]] = None, applicable: bool = True,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        from .widgets import money
        row = row or {"id": "", "justification": None, "justifying_risks": [], "risks": []}
        self.applicable = applicable
        self.setWindowTitle(f"{row['id']}: relevant" if applicable else f"{row['id']}: not relevant")
        self.resize(560, 520)
        layout = QVBoxLayout(self)
        self.risks = QListWidget()
        if applicable:
            layout.addWidget(QLabel("The assessed risks it treats (why it applies):"))
            chosen = {r["id"] for r in row.get("justifying_risks") or []}
            if not chosen and row.get("justification") is None:
                chosen = {r["id"] for r in row.get("risks") or []}   # those your controls of it act on
            eal = {r["id"]: r.get("expected_loss") for r in row.get("justifying_risks") or []}
            for r in sorted(svc.list_risks(), key=lambda r: (r.id not in chosen, r.name.casefold())):
                text = r.name + (f" ({money(eal[r.id])} a year)" if eal.get(r.id) else "")
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, r.id)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if r.id in chosen else Qt.Unchecked)
                self.risks.addItem(item)
            layout.addWidget(self.risks, 1)
        layout.addWidget(QLabel("Why it applies, in words (a law, a contract; optional):" if applicable else
                                "Why does it not apply? (required)"))
        self.why = QPlainTextEdit(row.get("justification") or "")
        self.why.setMaximumHeight(110)
        layout.addWidget(self.why)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def risk_ids(self) -> List[str]:
        return [self.risks.item(i).data(Qt.UserRole) for i in range(self.risks.count())
                if self.risks.item(i).checkState() == Qt.Checked]

    def justification(self) -> Optional[str]:
        return self.why.toPlainText().strip() or None


class FrameworkCoverageDialog(QDialog):
    """
    How your controls cover a control framework: ISO/IEC 27001 Annex A, CIS, NIST CSF or your own
    catalogue (services/frameworks.py, docs/FRAMEWORKS.md), and the statement of applicability: whether
    each catalogue control applies, and why. Also where a catalogue is imported.
    """

    STATUS = {"covered": "Covered", "partly": "Partly", "planned": "Only planned", "none": "No control"}
    APPLICABLE = {True: "Relevant", False: "Not relevant", None: "Not decided"}

    def __init__(self, svc: RiskService, unit_id: Optional[str] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from .widgets import Table
        self.svc, self.unit_id = svc, unit_id
        self.setWindowTitle("Framework coverage")
        self.resize(1000, 700)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Framework"))
        self.framework = QComboBox()
        self.framework.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.framework, 1)
        self.gaps = QComboBox()
        self.gaps.addItem("All controls of the framework", "all")
        self.gaps.addItem("Only those with a control of yours", "mine")
        self.gaps.addItem("Gaps: relevant without a control", "gaps")
        self.gaps.addItem("Not decided yet", "undecided")
        self.gaps.currentIndexChanged.connect(self.refresh)
        bar.addWidget(self.gaps)
        layout.addLayout(bar)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = Table(["Id", "Title", "Theme", "Applicable", "Status", "Your controls",
                            "Expected loss of their risks", "Open findings", "Why: risks", "Why: text"],
                           numeric=[6, 7])
        self.table.doubleClicked.connect(self.decide)
        layout.addWidget(self.table, 1)
        decide = QHBoxLayout()
        decide.addWidget(QLabel("Statement of applicability:"))
        for text, slot in (("Relevant…", self.mark_relevant), ("Not relevant…", self.mark_not_relevant),
                           ("Not decided", self.mark_undecided), ("Export to Excel…", self.save_soa),
                           ("Import from Excel…", self.import_soa)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            decide.addWidget(b)
        decide.addStretch(1)
        layout.addLayout(decide)
        self.unknown = QLabel()
        self.unknown.setWordWrap(True)
        layout.addWidget(self.unknown)
        buttons = QHBoxLayout()
        for text, slot in (("Import a catalogue…", self.import_catalogue), ("Template for ISO 27001:2022…",
                                                                           self.save_template)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            buttons.addWidget(b)
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.rows: Dict[str, Dict[str, Any]] = {}
        self.load_frameworks()

    def load_frameworks(self, select: Optional[str] = None) -> None:
        self.framework.blockSignals(True)
        self.framework.clear()
        for f in self.svc.control_frameworks():
            self.framework.addItem(f"{f['name']} ({f['controls']} controls)", f["name"])
        if select:
            self.framework.setCurrentIndex(max(0, self.framework.findData(select)))
        self.framework.blockSignals(False)
        self.refresh()

    def refresh(self) -> None:
        from .widgets import guarded, money
        name = self.framework.currentData()
        if name is None:
            self.rows = {}
            self.table.fill([])
            self.summary.setText("No control framework is stored yet. Save the template, write your own titles in "
                                 "it (or use your own catalogue with an Id column), and import it.")
            self.unknown.setText("")
            return
        cov = guarded(self, lambda: self.svc.framework_coverage(name, self.unit_id))
        if not cov:
            return
        soa = cov["applicability"]
        self.summary.setText(
            f"{cov['controls']} controls: {cov['covered']} covered, {cov['partly']} partly, "
            f"{cov['planned']} only planned, {cov['none']} without a control of yours. "
            f"Statement of applicability: {soa['relevant']} relevant ({soa['risk_based']} justified by a risk, "
            f"{soa['relevant_without_reason']} without any reason), {soa['not_relevant']} not relevant, "
            f"{soa['undecided']} not decided; {soa['gaps']} relevant without a control.")
        show = self.gaps.currentData()
        rows = [r for r in cov["rows"] if show == "all" or (show == "mine" and r["status"] != "none")
                or (show == "gaps" and r["applicable"] is True and r["status"] == "none")
                or (show == "undecided" and r["applicable"] is None)]
        colors = {(i, 3): "#c0392b" for i, r in enumerate(rows) if r["applicable"] is True and r["status"] == "none"}
        self.table.fill([[r["id"], r["title"] or "", r["theme"] or "", self.APPLICABLE[r["applicable"]],
                          self.STATUS[r["status"]], ", ".join(self._control(c, r["id"]) for c in r["controls"]),
                          money(r["expected_loss"]) if r["controls"] else "", r["open_findings"] or "",
                          ", ".join(x["name"] for x in r["justifying_risks"]), r["justification"] or ""]
                         for r in rows], keys=[r["id"] for r in rows], colors=colors)
        self.rows = {r["id"]: r for r in rows}
        unknown = cov["unknown_references"]
        self.unknown.setText(
            "References of your controls that this framework does not have: "
            + "; ".join(f"{u['reference']} ({', '.join(u['controls'])})" for u in unknown) if unknown else "")

    def decide(self, *_: Any) -> None:
        """A double-click: relevant or not, as the row is now (not relevant asks why)."""
        row = self.rows.get(self.table.selected_key() or "")
        if row is not None:
            self._decide(row["applicable"] is not False)

    def _selected(self) -> Optional[Dict[str, Any]]:
        row = self.rows.get(self.table.selected_key() or "")
        if row is None:
            QMessageBox.information(self, "Statement of applicability", "Select a control of the framework first.")
        return row

    def _decide(self, applicable: Optional[bool]) -> None:
        import functools

        from .widgets import guarded
        row = self._selected()
        if row is None:
            return
        name = self.framework.currentData()
        if applicable is None:
            if row["applicable"] is not None:
                guarded(self, functools.partial(self.svc.clear_applicability, name, row["id"]))
            self.refresh()
            return
        dialog = ApplicabilityDialog(self.svc, row, applicable, self)
        if dialog.exec() != QDialog.Accepted:
            return
        guarded(self, functools.partial(self.svc.set_applicability, name, row["id"], applicable,
                                        dialog.justification(), risk_ids=dialog.risk_ids()))
        self.refresh()

    def mark_relevant(self) -> None:
        self._decide(True)

    def mark_not_relevant(self) -> None:
        self._decide(False)

    def mark_undecided(self) -> None:
        self._decide(None)

    def save_soa(self) -> None:
        import functools

        from PySide6.QtWidgets import QFileDialog

        from .widgets import guarded
        name = self.framework.currentData()
        if name is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Statement of applicability", "statement-of-applicability.xlsx",
                                              "Excel (*.xlsx)")
        if not path:
            return
        content = guarded(self, functools.partial(self.svc.statement_of_applicability, name))
        if content is not None:
            with open(path, "wb") as f:
                f.write(content)

    def import_soa(self) -> None:
        import functools

        from PySide6.QtWidgets import QFileDialog

        from ..domain import files
        from .widgets import guarded
        name = self.framework.currentData()
        if name is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import a statement of applicability", "",
                                              "Statement of applicability (*.xlsx *.csv)")
        if not path:
            return
        content = guarded(self, functools.partial(files.read_at_most, path, files.MAX_UPLOAD_BYTES))
        if content is None:
            return
        import os
        done = guarded(self, functools.partial(self.svc.import_applicability, name, content, os.path.basename(path)))
        if not done:
            return
        skipped = done["skipped"]
        QMessageBox.information(
            self, "Import a statement of applicability",
            f"{done['rows']} decisions read: {done['changed']} stored, {done['unchanged']} unchanged."
            + (f"\n\n{len(skipped)} rows left out:\n" + "\n".join(skipped[:20]) if skipped else ""))
        self.refresh()

    @staticmethod
    def _control(c: Dict[str, Any], catalogue_id: str) -> str:
        """A control of yours, with the older numbers it refers to the catalogue control by (e.g. 2013's)."""
        from ..domain.frameworks import key
        other = [r for r in c.get("references") or [] if key(r) != key(catalogue_id)]
        return f"{c['name']} ({', '.join(other)})" if other else c["name"]

    def save_template(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        from .widgets import guarded
        path, _ = QFileDialog.getSaveFileName(self, "Template for ISO 27001:2022", "iso-27001-2022.xlsx",
                                              "Excel (*.xlsx)")
        if not path:
            return
        content = guarded(self, self.svc.framework_template)
        if content is None:
            return
        with open(path, "wb") as f:
            f.write(content)
        QMessageBox.information(self, "Template for ISO 27001:2022",
                                "Saved with the Annex A numbers and themes. Write your own titles in it (the "
                                "standard's are copyrighted), then import it here.")

    def import_catalogue(self) -> None:
        import functools
        import os

        from PySide6.QtWidgets import QFileDialog

        from ..domain import files
        from ..domain.frameworks import MAX_SOURCE_BYTES
        from .widgets import guarded
        path, _ = QFileDialog.getOpenFileName(self, "Import a catalogue", "",
                                              "Catalogue (*.xlsx *.csv *.json)")
        if not path:
            return
        content = guarded(self, functools.partial(files.read_at_most, path, MAX_SOURCE_BYTES))
        if content is None:
            return
        filename, name = os.path.basename(path), None
        while True:
            preview = guarded(self, functools.partial(self.svc.preview_reference_data, content, filename, name))
            if not preview:
                return
            if preview["type"] != "control_framework":
                QMessageBox.warning(self, "Import a catalogue", f"This is {preview['type_label']}, not a control "
                                    "framework. Reference data of other kinds is stored on the Reference data page.")
                return
            dialog = ReferencePreviewDialog(self.svc, preview, parent=self)
            if not dialog.exec():
                return
            v = dialog.values()
            if v["name"] and v["name"] != preview["name"]:
                name = v["name"]  # checked again under the new name: a new version or a separate catalogue
                continue
            stored = guarded(self, functools.partial(self.svc.import_reference_data, content, filename,
                                                     preview["name"], v["source"], v["data_date"],
                                                     sha256=preview["sha256"]))
            if stored:
                self.load_frameworks(stored["name"])
            return


class ExploitableDialog(QDialog):
    """Open vulnerabilities known to be exploited (CISA KEV) or likely to be (FIRST EPSS), most likely first."""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from .widgets import Table
        self.setWindowTitle("Exploited vulnerabilities")
        self.resize(1000, 600)
        layout = QVBoxLayout(self)
        ex = svc.exploitable_vulnerabilities(500)
        summary = QLabel(
            f"{ex['open']} open vulnerabilities, {ex['with_cve']} with a CVE. {ex['in_kev']} are known to be exploited "
            f"(CISA KEV {ex['kev_version'] or '–'}), {ex['in_kev_ransomware']} of them in ransomware. "
            f"{ex['expected_exploited_30_days']:.1f} of the {ex['cves']} CVEs are expected to be exploited somewhere, "
            "not necessarily here, in the next 30 days "
            f"(EPSS {ex['epss_date'] or '–'}).")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        for note in ex["notes"]:
            label = QLabel(note)
            label.setWordWrap(True)
            role(label, "muted")
            layout.addWidget(label)
        table = Table(["Known exploited", "EPSS (30 days)", "Percentile", "Severity", "CVE", "Host", "Title"],
                      numeric=[1, 2])
        table.fill([[("Yes, ransomware" if v["kev_ransomware"] else "Yes") if v["kev_added"] else "",
                     f"{v['epss']:.1%}" if v["epss"] is not None else "",
                     f"{v['epss_percentile']:.0%}" if v["epss_percentile"] is not None else "",
                     v["severity"], v["cve"] or "", v["host"], v["title"]] for v in ex["vulnerabilities"]])
        layout.addWidget(table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class _Insight(QDialog):
    """A choice, sentences, a table and a note: what the registers say, worked out when it is opened. Nothing is stored."""
    TITLE = NOTE = ""
    COLUMNS: Tuple[str, ...] = ()
    CHOICES: Tuple[Tuple[str, Any], ...] = ()

    def __init__(self, svc: RiskService, chosen: Any = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from .widgets import Table
        self.svc = svc
        self.setWindowTitle(self.TITLE)
        self.resize(1000, 640)
        layout = QVBoxLayout(self)
        self.choice = QComboBox()
        for text, value in self.CHOICES:
            self.choice.addItem(text, value)
        self.choice.setCurrentIndex(max(self.choice.findData(chosen), 0))
        self.choice.setVisible(bool(self.CHOICES))
        layout.addWidget(self.choice)
        self.said = QLabel()
        self.said.setWordWrap(True)
        layout.addWidget(self.said)
        self.table = Table(list(self.COLUMNS), numeric=list(range(1, len(self.COLUMNS))))
        layout.addWidget(self.table, 1)
        note = QLabel(self.NOTE)
        note.setWordWrap(True)
        role(note, "muted")
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.choice.currentIndexChanged.connect(self.show_choice)
        self.show_choice()

    def show_choice(self, *_: Any) -> None:
        from .widgets import busy
        with busy():
            said, rows = self.answer(self.choice.currentData())
        self.said.setText("\n".join(said))
        self.table.fill(rows)

    def answer(self, choice: Any) -> Tuple[List[str], List[List[Any]]]:
        """The sentences and the rows of the table."""
        return [], []


class TimeToCloseDialog(_Insight):
    TITLE = "Time to close"
    CHOICES = (("Vulnerabilities", "vulnerabilities"), ("Findings", "findings"))
    COLUMNS = ("Severity", "How many", "Still open", "Half within", "Within 14 days", "Within 30 days", "Within 90 days")
    NOTE = ("The share closed within some days, with its 95% interval. Those still open count for as long as they have been "
            "open (Kaplan-Meier): the average of the closed ones alone looks too good. Empty: too few have been followed "
            "that long.")

    def answer(self, choice: Any) -> Tuple[List[str], List[List[Any]]]:
        o = self.svc.time_to_close(choice, (14, 30, 90))

        def share(w: Dict[str, Any]) -> str:
            if w["closed"] is None:
                return ""
            return f"{w['closed']:.0%}" + (f" ({w['low']:.0%}-{w['high']:.0%})" if w["low"] is not None else "")
        return o["said"], [[g["name"] if g["name"] == "All" else title(g["name"]), g["items"], g["open"], *(
            [f"{g['median']:.0f} days" if g["median"] is not None else "", *map(share, g["within"])] if g["enough"] else
            [f"needs {g['needs']}", "", "", ""])] for g in o["groups"]]


class CompareRatesDialog(_Insight):
    TITLE = "Compare suppliers and units"
    CHOICES = (("Suppliers", "supplier"), ("Units", "unit"))
    COLUMNS = ("Name", "Events", "Years", "Its own a year", "Shared a year", "90% interval", "Its own counts",
               "The others say", "Worth years")
    NOTE = ("Each one's own observations, drawn towards what is seen at the others the less it has been followed "
            "(hierarchical Bayes). Those without any observation count too. The others say: what could be entered as a "
            "benchmark for it, with the weight in years. Its own events are not in that, so nothing counts twice.")

    def answer(self, choice: Any) -> Tuple[List[str], List[List[Any]]]:
        from .widgets import kri_number
        o = self.svc.compare_rates(choice)
        rows = [[r["name"], r["events"], kri_number(r["years"]), kri_number(r["own"]), kri_number(r["shared"]),
                 f"{kri_number(r['low'])} – {kri_number(r['high'])}", f"{r['own_weight']:.0%}",
                 kri_number(r["others"]["rate"]) if r["others"] else "",
                 kri_number(r["others"]["years"]) if r["others"] else ""] for r in o["rows"]]
        return o["said"], rows


class BestSetsDialog(_Insight):
    TITLE = "Best sets of controls"
    CHOICES = (("Controls only", False), ("Also insurance", True))
    COLUMNS = ("Controls", "First-year cost", "Net /yr", "Must deliver", "Appetites")
    NOTE = ("For each first-year cost, the set of planned controls that saves the most a year net of what it costs; every "
            "other set costs more or saves less. Look for the large steps. Must deliver: the share of the saving that is "
            "needed for the set to pay for itself. Chosen with the risks as independent and at the estimates of what each "
            "control does.")

    def __init__(self, svc: RiskService, chosen: Any = None, parent: Optional[QWidget] = None):
        super().__init__(svc, chosen, parent)
        self.table.setWordWrap(True)

    def answer(self, choice: Any) -> Tuple[List[str], List[List[Any]]]:
        o = self.svc.best_sets(bool(choice))
        sets = o["sets"][1:]
        if not sets:
            return ["No planned control saves more a year than it costs."], []
        always = [c["name"] for c in o["controls"] if c["in_sets"] == c["of"]]
        said = [f"In every set: {', '.join(always)}."] if always else []
        steps = [(b["net_benefit"] - a["net_benefit"], b) for a, b in zip(o["sets"], sets, strict=False)]
        gain, at = max(steps, key=lambda s: s[0])
        said.append(f"The largest step is at {money(at['first_year_cost'])}: it saves {money(gain)} more a year than the set "
                    "before it.")
        if not o["complete"]:
            said.append(f"{o['considered']} controls are too many to try every set, so a better one may be missing.")
        return said, [[", ".join(s["names"]), money(s["first_year_cost"]), money(s["net_benefit"]),
                       f"{s['break_even']:.0%}", "Kept" if s["keeps_appetites"] else "Breached"] for s in sets]


class KriOutlookDialog(QDialog):
    """Where a KRI may be in some months, how sure that is, and whether incidents follow it (domain/forecast.py)."""

    def __init__(self, svc: RiskService, kri_id: Optional[str] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from PySide6.QtCharts import QChartView
        from PySide6.QtGui import QPainter

        from .widgets import Table
        self.svc = svc
        self.setWindowTitle("Trend and forecast")
        self.resize(1000, 820)
        layout = QVBoxLayout(self)
        self.choice = QComboBox()
        for x in svc.list_kris():
            self.choice.addItem(x.name, x.id)
        if kri_id:
            self.choice.setCurrentIndex(max(self.choice.findData(kri_id), 0))
        layout.addWidget(self.choice)
        self.chart = QChartView()
        self.chart.setRenderHint(QPainter.Antialiasing)
        self.chart.setMinimumHeight(260)
        layout.addWidget(self.chart, 2)
        self.said = QLabel()
        self.said.setWordWrap(True)
        layout.addWidget(self.said)
        self.methods = Table(["Method", "Missed by", "Closer than the simple guess", "Trials", "Used"], numeric=[1, 2, 3])
        self.methods.setToolTip("Each method was tried on this KRI's own past: what would it have said, month by month, "
                                "and how far off was it?")
        self.methods.setMinimumHeight(215)
        layout.addWidget(self.methods, 1)
        note = QLabel("A signal to look into, not a decision. No figure depends on it. Another method than the simple "
                      "guess is used only when it has been closer on this KRI's own past by more than chance.")
        note.setWordWrap(True)
        role(note, "muted")
        layout.addWidget(note)
        self.together = QLabel()
        self.together.setWordWrap(True)
        layout.addWidget(self.together)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.choice.currentIndexChanged.connect(self.show_kri)
        self.show_kri()
        lines = svc.unusual_kri_months()["said"] if self.choice.count() else []
        self.together.setText("\n".join(["All KRIs together:", *lines]) if lines else "")

    def show_kri(self, *_: Any) -> None:
        from ..services.kri_outlook import METHOD_NAMES, sentences
        from .widgets import busy, kri_number
        if self.choice.currentData() is None:
            self.said.setText("There are no KRIs yet.")
            return
        with busy():
            o = self.svc.kri_outlook(self.choice.currentData())
        self.said.setText("\n".join(sentences(o, kri_number)))
        rows = []
        for m in o["forecast"]["methods"]:
            name = METHOD_NAMES[m["method"]]
            rows.append([name, kri_number(m["missed_by"]), "" if m["method"] == "simple" else f"{m['gain']:+.0%}",
                         m["trials"], "Yes" if m["method"] == o["forecast"]["chosen"] else ""] if m["tried"] else
                        [name, "", "", "", f"needs {m['needs']} measurements"])
        self.methods.fill(rows)
        self._draw(o)

    def _draw(self, o: Dict[str, Any]) -> None:
        """The measurements, the forecast as a dashed line in its band, and the thresholds."""
        from PySide6.QtCharts import QAreaSeries, QChart, QDateTimeAxis, QLineSeries, QValueAxis
        from PySide6.QtCore import QDate, QDateTime, QTime
        from PySide6.QtGui import QColor, QPen

        from . import theme
        chart = QChart()
        chart.legend().setVisible(False)
        self.chart.setChart(chart)
        if not o["history"]:
            return

        def ms(month: str) -> float:
            day = QDate(int(month[:4]), int(month[5:7]), 1)
            return float(QDateTime(day.addMonths(1).addDays(-1), QTime(0, 0)).toMSecsSinceEpoch())

        def line(points: List[Tuple[float, float]], color: str, dashed: bool = False, width: float = 2.0) -> QLineSeries:
            s = QLineSeries()
            pen = QPen(QColor(color), width)
            if dashed:
                pen.setStyle(Qt.DashLine)
            s.setPen(pen)
            for t, v in points:
                s.append(t, v)
            return s
        past = [(ms(h["month"]), h["value"]) for h in o["history"]]
        ahead = o["forecast"]["points"]
        start, end = past[0][0], ms(ahead[-1]["month"]) if ahead else past[-1][0]
        series: List[Any] = []
        if ahead:
            self._edges = [line([past[-1], *((ms(p["month"]), p[side]) for p in ahead)], theme.ACCENT)
                           for side in ("high", "low")]   # kept: the area only points to them
            band = QAreaSeries(*self._edges)
            soft = QColor(theme.ACCENT)
            soft.setAlpha(40)
            band.setBrush(soft)
            band.setPen(QPen(Qt.NoPen))
            series.append(band)
        series.append(line(past, theme.ACCENT))
        if ahead:
            series.append(line([past[-1], *((ms(p["month"]), p["value"]) for p in ahead)], theme.ACCENT, True))
        for threshold, color in ((o["green"], theme.SUCCESS), (o["red"], theme.DANGER)):
            if threshold is not None:
                series.append(line([(start, threshold), (end, threshold)], color, True, 1.5))
        values = [v for _, v in past] + [p[side] for p in ahead for side in ("low", "high")] + \
                 [v for v in (o["green"], o["red"]) if v is not None]
        x_axis, y_axis = QDateTimeAxis(), QValueAxis()
        x_axis.setFormat("MMM yy")
        x_axis.setRange(QDateTime.fromMSecsSinceEpoch(int(start)), QDateTime.fromMSecsSinceEpoch(int(end)))
        low, high = min([*values, 0.0]), max(values)
        y_axis.setRange(low, high + (high - low) * 0.1 or 1.0)
        chart.addAxis(x_axis, Qt.AlignBottom)
        chart.addAxis(y_axis, Qt.AlignLeft)
        for s in series:
            chart.addSeries(s)
            s.attachAxis(x_axis)
            s.attachAxis(y_axis)


class ImpactToleranceDialog(QDialog):
    """Per service with a tolerance in hours: how likely an outage beyond it is in a year, and from which risks."""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from .widgets import Table
        self.svc = svc
        self.setWindowTitle("Impact tolerance")
        self.resize(900, 560)
        layout = QVBoxLayout(self)
        intro = QLabel("How long each service may be down, and the chance a year of an outage that lasts longer, "
                       "from the risks that take it down and their outage durations. Set the tolerance on the "
                       "service.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.inherent = QCheckBox("Before controls")
        self.inherent.toggled.connect(self.refresh)
        layout.addWidget(self.inherent)
        self.table = Table(["Service", "Tolerance (hours)", "Chance a year", "Accepted", "About once in",
                            "Beyond the RTO", "Status"], numeric=(1, 2, 3, 5))
        self.table.itemSelectionChanged.connect(self.show_detail)
        layout.addWidget(self.table, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.refresh()

    def refresh(self) -> None:
        self.result = self.svc.impact_tolerance(residual=not self.inherent.isChecked())
        rows = self.result["services"]
        status = {"breached": "beyond the accepted", "within": "within", "not_assessed": "not assessed", None: "-"}
        self.table.fill([[r["name"], f"{r['tolerance_hours']:g}", f"{r['probability']:.1%}",
                          "-" if r["accepted"] is None else f"{r['accepted']:.1%}",
                          "-" if r["once_in_years"] is None else f"{r['once_in_years']:.0f} years",
                          "-" if r["probability_beyond_rto"] is None else f"{r['probability_beyond_rto']:.1%}",
                          status[r["status"]]] for r in rows],
                        keys=[r["id"] for r in rows],
                        colors={(i, 6): "#c0392b" for i, r in enumerate(rows) if r["status"] == "breached"})
        missing = self.result["without_tolerance"]
        self.detail.setPlainText(("Services without a tolerance: " + ", ".join(missing) + "\n\n" if missing else "")
                                 + self.result["note"])

    def show_detail(self) -> None:
        key = self.table.selected_key()
        row = next((r for r in self.result["services"] if r["id"] == key), None)
        if row is None:
            return
        lines = [f"{row['name']}: down at most {row['tolerance_hours']:g} hours, {row['customers']} customer(s)",
                 f"Outages beyond it: {row['breaches_a_year']:.2f} a year expected, "
                 f"{row['excess_hours_a_year']:.1f} hours beyond it a year", ""]
        for r in row["risks"]:
            fo = f", fails over in {r['failover_hours']:g} hours" if r["failover_hours"] else ""
            if r["failover_failure"]:
                fo += f", the failover fails in {r['failover_failure']:.0%}"
            lines.append(f"{r['name']}: {r['events_a_year']:.2f} outages a year, {r['share_beyond']:.0%} of them "
                         f"beyond the tolerance{fo}")
        if not row["risks"]:
            lines.append("No risk with an outage duration takes this service down.")
        if row["not_assessable"]:
            lines.append("Not in the figures (no outage hours): " + ", ".join(row["not_assessable"]))
        self.detail.setPlainText("\n".join(lines))


class ResponseTimesDialog(QDialog):
    """FAIR-CAM's detection and response: per risk, the outage hours its controls' times imply."""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from .widgets import Table
        self.setWindowTitle("Detection and response")
        self.resize(900, 520)
        layout = QVBoxLayout(self)
        intro = QLabel("Implemented controls that detect and respond limit how long an outage lasts: at most the "
                       "fastest detection plus the fastest response, when both work. Compared with the outage hours "
                       "after controls the risk is estimated with.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.rows = svc.response_times()
        verdicts = {"agrees": "agrees", "no_estimate": "not in the estimate", "lower": "estimate lower",
                    "higher": "estimate higher", "incomplete": "time missing"}

        def hours(v):
            return "-" if v is None else f"{v:.1f}"
        table = Table(["Risk", "At most (hours)", "Works", "Before controls", "Implied", "Estimated", "Verdict"],
                      numeric=(1, 2, 3, 4, 5))
        table.fill([[r["risk"], hours(r.get("limit_hours")),
                     "-" if r.get("works") is None else f"{r['works']:.0%}", hours(r.get("outage_hours_before")),
                     hours(r.get("outage_hours_implied")), hours(r.get("outage_hours_stated")),
                     verdicts[r["verdict"]]] for r in self.rows],
                   keys=[r["risk_id"] for r in self.rows],
                   colors={(i, 6): "#b45309" for i, r in enumerate(self.rows) if r["verdict"] != "agrees"})
        layout.addWidget(table, 2)
        self.table = table
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setPlainText("No implemented control with a time to detect or respond acts on a risk with an "
                                 "outage." if not self.rows else "Select a risk.")
        layout.addWidget(self.detail, 1)
        table.itemSelectionChanged.connect(self.show_detail)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)

    def show_detail(self) -> None:
        key = self.table.selected_key()
        r = next((x for x in self.rows if x["risk_id"] == key), None)
        if r is None:
            return
        lines = [r["explanation"], ""]
        if r.get("limit_hours") is not None:
            lines.append(f"Detected by {r['detected_by']}, responded to by {r['responded_by']}: an outage lasts at "
                         f"most {r['limit_hours']:g} hours when both work ({r['works']:.0%} of the time).")
            lines.append(f"Outage cost per event: {r['outage_cost_before']:,.0f} before controls, "
                         f"{r['outage_cost_implied']:,.0f} with these times.")
        for c in r["controls"]:
            lines.append(f"  {c['name']}: detects within {c['detection_hours'] if c['detection_hours'] is not None else '-'}"
                         f" h, responds within {c['response_hours'] if c['response_hours'] is not None else '-'} h")
        self.detail.setPlainText("\n".join(lines))


class DoraMajorIncidentsDialog(QDialog):
    """
    How often an incident would be a major ICT-related incident: per risk that affects a critical service
    (as the financial entity), or per customer under DORA (as their ICT provider).
    """

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__(parent)
        from .widgets import Table
        self.svc = svc
        self.setWindowTitle("DORA major incidents")
        self.resize(940, 560)
        layout = QVBoxLayout(self)
        intro = QLabel("How often a single incident would be a major ICT-related incident: it affects a critical "
                       "service and meets at least two other criteria. Three of the six criteria are modelled "
                       "(clients affected, duration, economic impact).")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        row = QHBoxLayout()
        row.addWidget(QLabel("Perspective"))
        self.perspective = QComboBox()
        self.perspective.addItem("We are the financial entity", "entity")
        self.perspective.addItem("We are an ICT provider to financial entities", "provider")
        self.perspective.setCurrentIndex(1 if svc.dora_perspective == "provider" else 0)
        self.perspective.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.perspective)
        self.inherent = QCheckBox("Before controls")
        self.inherent.toggled.connect(self.refresh)
        row.addWidget(self.inherent)
        row.addStretch(1)
        layout.addLayout(row)
        self.table = Table(["Risk", "Critical services", "Share of all customers", "Share of incidents", "A year",
                            "Chance a year"], numeric=(2, 3, 4, 5))
        layout.addWidget(self.table, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.refresh()

    def refresh(self) -> None:
        r = self.svc.dora_major_incidents(residual=not self.inherent.isChecked(),
                                          perspective=self.perspective.currentData())
        t = r["thresholds"]
        economic = f"{t['economic_loss']:,.0f} {r['currency']}" if t["economic_loss"] is not None else "not set"
        lines = [f"Thresholds: economic impact above {economic}, more than {t['client_share']:.0%} of the clients that use the service, "
                 f"longer than {t['hours']:g} hours or a critical service down more than "
                 f"{t['critical_downtime_hours']:g} hours.", f"Not modelled: {', '.join(r['not_modelled'])}."]
        if r["perspective"] == "provider":
            self.table.set_headers(["Customer under DORA", "Critical function", "Incidents a year", "Long a year",
                                    "Major a year", "Duration threshold"], numeric=(2, 3, 4, 5))
            self.table.fill([[c["name"], "yes" if c["critical_function"] else "no",
                              f"{c['incidents_per_year']:.3f}", f"{c['long_per_year']:.3f}",
                              f"{c['major_per_year']:.3f}" if c["major_assessable"] else "-",
                              f"{c['duration_threshold_hours']:g} h"] for c in r["customers"]],
                            keys=[c["id"] for c in r["customers"]])
            for c in r["customers"]:
                if c["not_assessable"]:
                    lines.append(f"{c['name']}: not assessable (no outage hours): {', '.join(c['not_assessable'])}.")
        else:
            self.table.set_headers(["Risk", "Critical services", "Share of all customers", "Share of incidents", "A year",
                                    "Chance a year"], numeric=(2, 3, 4, 5))
            self.table.fill([[x["name"], ", ".join(x["critical_services"]), f"{x['client_share']:.0%}",
                              f"{x['share_of_events']:.1%}", f"{x['expected_per_year']:.3f}",
                              f"{x['prob_at_least_one']:.1%}"] for x in r["risks"]] +
                            [[x["name"], ", ".join(x["critical_services"]), f"{x['client_share']:.0%}",
                              "not assessable", "-", "-"] for x in r["not_assessable"]],
                            keys=[x["id"] for x in r["risks"]] + [x["id"] for x in r["not_assessable"]])
            tot = r["total"]
            once = f", about once in {tot['once_in_years']:.0f} years" if tot["once_in_years"] else ""
            lines.insert(0, f"Expected {tot['expected_per_year']:.3f} major incidents a year{once}; "
                            f"{tot['prob_at_least_one']:.1%} chance of at least one.\n")
            if tot["not_included"]:
                lines.insert(1, f"This is a lower bound: {tot['not_included']} risk(s) that cannot be assessed are "
                                "not in it.\n")
            for x in r["not_assessable"]:
                lines.append(f"{x['name']}: not assessable, {x['reason']}.")
        self.detail.setPlainText("\n".join(lines) + "\n\n" + r["note"])


class AssuranceReportsDialog(QDialog):
    """
    Suppliers' assurance reports (ISAE 3402, SOC 2): read a PDF into a draft to review, import a reviewed
    draft, and what a review of the suppliers would ask about.
    """

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None, can_edit: bool = True):
        super().__init__(parent)
        from .widgets import Table
        self.svc = svc
        self.setWindowTitle("Assurance reports")
        self.resize(980, 640)
        layout = QVBoxLayout(self)
        intro = QLabel("Read a report's PDF into a draft (JSON). Check and correct the draft: the supplier, the "
                       "opinion, the deviations, and which of our controls do each CUEC. Then import it; the PDF "
                       "is archived with it, and each tested control with deviations becomes a finding on the "
                       "supplier.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        bar = QHBoxLayout()
        self.read = QPushButton("Read a PDF…")
        self.read.setToolTip("Reads the report on this computer into a draft to review; nothing is stored")
        self.read.clicked.connect(self.read_pdf)
        self.load = QPushButton("Import a reviewed draft…")
        self.load.setProperty("primary", True)
        self.load.clicked.connect(self.import_draft)
        self.remove = QPushButton("Delete")
        self.remove.clicked.connect(self.delete)
        for w in (self.read, self.load, self.remove):
            w.setEnabled(can_edit)
            bar.addWidget(w)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.table = Table(["Supplier", "Report", "Standard", "Period end", "Opinion", "Deviations", "To look at"])
        self.table.itemSelectionChanged.connect(self.show_detail)
        layout.addWidget(self.table, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.refresh()

    def refresh(self) -> None:
        self.overview = self.svc.assurance_overview()
        rows = self.overview["reports"]
        self.table.fill([[r["supplier"] or "", r["name"], f"{r['standard'] or '?'} type {r['type'] or '?'}",
                          r["period_end"] or "", r["opinion"] or "",
                          f"{r['with_deviations']} of {r['tested']}", len(r["issues"])] for r in rows],
                        keys=[r["id"] for r in rows])
        missing = self.overview["suppliers_without_current_report"]
        self.detail.setPlainText("Critical and important suppliers without a current report: "
                                 + (", ".join(s["name"] for s in missing) if missing else "none."))

    def show_detail(self) -> None:
        key = self.table.selected_key()
        row = next((r for r in self.overview["reports"] if r["id"] == key), None)
        if row is None:
            return
        rate = row["deviation_rate"]
        lines = [f"{row['name']} ({row['supplier']})",
                 f"{row['standard'] or '?'} type {row['type'] or '?'}, {row['period_start'] or '?'} to "
                 f"{row['period_end'] or '?'}, auditor {row['auditor'] or '?'}, opinion {row['opinion'] or '?'}, "
                 f"status {row['status']}",
                 f"Bridge letter until: {row['bridge_letter_until'] or '-'}",
                 f"{row['with_deviations']} of {row['tested']} tested controls had deviations"
                 + (f" ({rate:.1%} of the items tested)" if rate is not None else ""), ""]
        lines += [f"To look at: {i}" for i in row["issues"]] + [""]
        lines += [f"CUEC: {c['text']}\n    our controls: {', '.join(c['controls']) or 'none'}" for c in row["cuecs"]]
        self.detail.setPlainText("\n".join(lines))

    def read_pdf(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        from ..domain import files
        from ..services.assurance import draft_text
        from .widgets import guarded
        path, _ = QFileDialog.getOpenFileName(self, "Read an assurance report", "", "PDF (*.pdf)")
        if not path:
            return
        import os
        content = guarded(self, lambda: files.read_at_most(path, files.MAX_UPLOAD_BYTES))
        draft = guarded(self, lambda: self.svc.extract_assurance_report(content, os.path.basename(path))) \
            if content is not None else None
        if not draft:
            return
        out, _ = QFileDialog.getSaveFileName(self, "Save the draft to review", os.path.splitext(path)[0] + ".json",
                                             "Draft (*.json)")
        if not out:
            return
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(draft_text(draft))
        unsure = [k for k, v in draft["found"].items() if not v["sure"]]
        QMessageBox.information(
            self, "Read an assurance report",
            f"{len(draft['controls'])} tested controls and {len(draft['cuecs'])} CUECs were read.\n\n"
            + "\n".join(f"To check: {n}" for n in draft["notes"])
            + (f"\nNot sure of: {', '.join(unsure)}." if unsure else "")
            + f"\n\nReview and correct {os.path.basename(out)}, then import it.")

    def import_draft(self) -> None:
        import os

        from PySide6.QtWidgets import QFileDialog

        from ..domain import files
        from .widgets import guarded
        path, _ = QFileDialog.getOpenFileName(self, "Import a reviewed draft", "", "Draft (*.json)")
        if not path:
            return
        text = guarded(self, lambda: files.read_at_most(path, files.MAX_UPLOAD_BYTES))
        shown = guarded(self, lambda: self.svc.preview_assurance_report(text)) if text is not None else None
        if not shown:
            return
        if shown["errors"]:
            QMessageBox.warning(self, "Import a reviewed draft", "The draft cannot be stored yet:\n\n"
                                + "\n".join(shown["errors"][:15]))
            return
        r = shown["report"]
        question = (f"{r['name']}: {shown['tested']} tested controls, {shown['with_deviations']} with deviations "
                    f"(they become findings on the supplier)."
                    + ("\nIt replaces the stored report of the same name and period." if shown["replaces"] else "")
                    + ("\n\n" + "\n".join(shown["warnings"]) if shown["warnings"] else "")
                    + "\n\nStore it?")
        if QMessageBox.question(self, "Import a reviewed draft", question) != QMessageBox.Yes:
            return
        pdf_path, _ = QFileDialog.getOpenFileName(self, "The PDF it was read from (to archive; Cancel to skip)", "",
                                                  "PDF (*.pdf)")
        pdf = guarded(self, lambda: files.read_at_most(pdf_path, files.MAX_UPLOAD_BYTES)) if pdf_path else None
        if guarded(self, lambda: self.svc.import_assurance_report(text, pdf, os.path.basename(pdf_path or "report.pdf"),
                                                                  shown["sha256"])):
            self.refresh()

    def delete(self) -> None:
        from .widgets import guarded
        key = self.table.selected_key()
        if key and QMessageBox.question(self, "Delete", "Delete this assurance report? Its findings and the "
                                        "archived PDF stay.") == QMessageBox.Yes:
            if guarded(self, lambda: self.svc.delete_assurance_report(key)) is not None:
                self.refresh()


class NeededFrequencyDialog(BaseDialog):
    """How often an event must happen before an investment pays: for the rare and large ones, where the
    likelihood is what nobody knows. Nothing is stored."""

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__("How often must it happen?", False, parent)
        self.svc = svc
        intro = QLabel("For a rare and large event, few data say how likely it is. Turn the question around: how often "
                       "must it happen before the investment pays for itself? Then judge whether that is realistic.")
        intro.setWordWrap(True)
        self.form.addRow(intro)

        def amount(value: float) -> QDoubleSpinBox:
            box = QDoubleSpinBox()
            box.setRange(1, 1e12)
            box.setDecimals(0)
            box.setGroupSeparatorShown(True)
            box.setSingleStep(100_000)
            box.setValue(value)
            box.valueChanged.connect(self.show_answer)
            return box
        self.answer = QLabel()
        self.answer.setWordWrap(True)
        self.cost = amount(500_000)
        self.loss = amount(50_000_000)
        self.effect = QSpinBox()
        self.effect.setRange(1, 100)
        self.effect.setSuffix(" %")
        self.effect.setValue(100)
        self.effect.setToolTip("How much of the loss the investment removes, on average")
        self.effect.valueChanged.connect(self.show_answer)
        self.form.addRow("What it costs a year", self.cost)
        self.form.addRow("What one event costs", self.loss)
        self.form.addRow("Share of the loss it removes", self.effect)
        self.form.addRow(self.answer)
        self.show_answer()
        self.finish()

    def show_answer(self, *_: Any) -> None:
        n = self.svc.needed_frequency(self.cost.value(), self.loss.value(), self.effect.value() / 100)
        self.answer.setText(f"It pays for itself if the event happens at least {often(n['events_a_year'])}.")


class CopulaDialog(BaseDialog):
    """
    How correlated risks' bad years are joined (domain/dependence.py): the Gaussian copula or the
    t-copula with its degrees of freedom, and tail stress. For this session; the configuration's
    analysis.copula is the lasting choice. The service checks the values.
    """

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__("Tail dependence", False, parent)
        current = svc.copula_info()
        intro = QLabel("The Gaussian copula links correlated risks less in the very worst years than practice "
                       "suggests. The t-copula puts more of their worst years together, the more so the fewer "
                       "its degrees of freedom. Tail stress moves every correlation towards 1 in 10% of the "
                       "years. Neither changes a risk's own losses; only how its bad years coincide with others'.")
        intro.setWordWrap(True)
        self.form.addRow(intro)
        self.kind = QComboBox()
        self.kind.addItem("Gaussian copula (the default)", "gaussian")
        self.kind.addItem("t-copula", "t")
        self.kind.setCurrentIndex(1 if current.get("copula") == "t" else 0)
        self.form.addRow("Copula", self.kind)
        self.nu = QDoubleSpinBox()
        low, high = current.get("degrees_of_freedom_range") or (2, 100)
        self.nu.setRange(float(low), float(high))
        self.nu.setDecimals(1)
        self.nu.setSingleStep(1)
        self.nu.setValue(float(current.get("degrees_of_freedom") or 4))
        self.nu.setToolTip("Fewer degrees of freedom: the worst years come together more often (4 is common).")
        self.form.addRow("Degrees of freedom", self.nu)
        self.stress = QSpinBox()
        self.stress.setRange(0, 100)
        self.stress.setSuffix(" %")
        self.stress.setValue(round(float(current.get("tail_stress") or 0) * 100))
        self.stress.setToolTip("How far every correlation moves towards 1 in the stressed years (0: no stress).")
        self.form.addRow("Tail stress", self.stress)
        reach = current["reach"]
        reached = QLabel(f"Only risks with a correlation are reached: {reach['risks']} of {reach['of']}, with "
                         f"{reach['share_of_expected_loss']:.0%} of the expected loss. The others stay independent also "
                         "in the worst years.")
        reached.setWordWrap(True)
        self.form.addRow(reached)
        note = QLabel("Stored runs keep the copula they were made with, and closed periods keep their figures.")
        note.setWordWrap(True)
        self.form.addRow(note)
        self.kind.currentIndexChanged.connect(self._follow)
        self._follow()
        self.finish()

    def _follow(self) -> None:
        self.nu.setEnabled(self.kind.currentData() == "t")

    def values(self) -> Tuple[str, Optional[float], float]:
        """(copula, degrees of freedom or None, tail stress 0-1)."""
        kind = str(self.kind.currentData())
        return kind, (self.nu.value() if kind == "t" else None), self.stress.value() / 100
