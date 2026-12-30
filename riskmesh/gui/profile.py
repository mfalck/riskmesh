"""
The profile of one risk (or one of its events) as in a spreadsheet: the inputs beside its loss curve.
"""
import html
from typing import Any, Dict, Optional, Tuple

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..domain import curves
from ..domain.consequences import Severity
from ..services import RiskService
from .charts import BarChart, LossCurveChart
from .i18n import tr
from .theme import role
from .widgets import guarded, money_spin, show_error


def _rate_spin() -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(0, 1000)
    spin.setDecimals(4)
    spin.setSingleStep(0.1)
    return spin


def _events_per_year(freq: Dict[str, Any]) -> float:
    return float(freq["p"] if freq["type"] == "bernoulli" else freq["rate"])


class RiskProfile(QWidget):
    """
    One risk (or one of its events) as in a spreadsheet: the inputs - events a year, and the loss
    of one event as minimum, median and the downside (P90) - beside its loss curve, the density of
    one event's loss and the chances of 0, 1, 2 ... events. Changing an input recalculates at once
    (a what-if); Save writes the inputs to the risk.
    """
    saved = Signal()

    def __init__(self, svc: RiskService, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc = svc
        self.risk_id: Optional[str] = None
        self.can_edit = True
        self.stored: Optional[Tuple[Any, Any]] = None  # the stored (frequency, impact) shown
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.caption = QLabel("Select a risk to see its profile")
        self.caption.setObjectName("SectionTitle")
        self.part = QComboBox()
        self.part.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.part.currentIndexChanged.connect(self.load)
        self.after = QCheckBox("After controls")
        self.after.setChecked(True)
        self.after.toggled.connect(self.load)
        top.addWidget(self.caption, 1)
        top.addWidget(QLabel("Show"))
        top.addWidget(self.part)
        top.addWidget(self.after)
        lay.addLayout(top)

        inputs = QGridLayout()
        self.rate = _rate_spin()
        self.minimum = money_spin()
        self.median = money_spin()
        self.p90 = money_spin()
        for col, (label, spin) in enumerate((("Events a year", self.rate), ("Minimum loss", self.minimum),
                                             ("Median loss (P50)", self.median), ("Downside (P90)", self.p90))):
            inputs.addWidget(QLabel(label), 0, col)
            inputs.addWidget(spin, 1, col)
            spin.valueChanged.connect(self._edited)
        self.reset = QPushButton("Reset")
        self.reset.clicked.connect(self.load)
        self.save_button = QPushButton("Save")
        self.save_button.clicked.connect(self.save)
        inputs.addWidget(self.reset, 1, 4)
        inputs.addWidget(self.save_button, 1, 5)
        lay.addLayout(inputs)
        self.note = QLabel()
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        # what the observed events say about the estimate, one click from the calibrated value
        calib = QHBoxLayout()
        self.calibration_note = QLabel()
        self.calibration_note.setWordWrap(True)
        self.calibration_button = QPushButton("Calibration…")
        self.calibration_button.setToolTip("The calibrated value and its 90% interval from the observed events, "
                                           "and the decision on it")
        self.calibration_button.clicked.connect(self.review_calibration)
        calib.addWidget(self.calibration_note, 1)
        calib.addWidget(self.calibration_button)
        lay.addLayout(calib)
        self._show_calibration(None)

        charts = QHBoxLayout()
        self.curve = LossCurveChart()
        self.counts = BarChart("Events in a year", "Number of events")
        self.counts.setFixedWidth(280)
        charts.addWidget(self.curve, 1)
        charts.addWidget(self.counts)
        lay.addLayout(charts, 1)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.what_if)
        self._set_enabled(False)

    def _set_enabled(self, on: bool) -> None:
        for w in (self.rate, self.minimum, self.median, self.p90, self.reset, self.part, self.after):
            w.setEnabled(on)
        self.save_button.setEnabled(on and self.can_edit)

    def _show_calibration(self, check: Optional[Dict[str, Any]]) -> None:
        on = check is not None and check["status"] != "no_data"
        self.calibration_button.setVisible(on)
        self.calibration_note.setVisible(on)
        if not on or check is None:
            return
        if check["needs_review"]:
            role(self.calibration_note, "warning")
            self.calibration_note.setText("The observed events disagree with the estimate: to review.")
        else:
            role(self.calibration_note, "muted")
            self.calibration_note.setText("The observed events fit the estimate." if check["status"] == "fits"
                                          else "The observed events disagree with the estimate: decided.")

    def review_calibration(self) -> None:
        if not self.risk_id:
            return
        from .calibration import CalibrationReviewDialog
        dialog = CalibrationReviewDialog(self.svc, self.risk_id, self.can_edit, parent=self)
        if dialog.exec():
            self.load()
            self.saved.emit()

    def show_risk(self, risk_id: Optional[str]) -> None:
        self.risk_id = risk_id
        if not risk_id:
            self._show_calibration(None)
            self.caption.setText("Select a risk to see its profile")
            self.curve.set_curves(None)
            self.counts.set_bars([], [])
            self._set_enabled(False)
            return
        risk = self.svc.get_risk(risk_id)
        self.caption.setText(risk.name)
        self.part.blockSignals(True)
        self.part.clear()
        self.part.addItem("The whole risk", None)
        for e in risk.events or []:
            self.part.addItem(f"Event: {e['name']}", e["id"])
        self.part.blockSignals(False)
        self._set_enabled(True)
        self.load()

    def _fill(self, freq: Dict[str, Any], impact: Any, figures: Dict[str, Any]) -> None:
        spec = impact.impact if isinstance(impact, Severity) else impact
        if isinstance(spec, dict) and spec.get("dist") == "lognorm_min_p50_p90":
            values = (spec["min"], spec["p50"], spec["p90"])
        else:
            values = (float((spec or {}).get("min") or 0.0), figures["event"]["median"], figures["event"]["p90"])
        for w, v in zip((self.rate, self.minimum, self.median, self.p90), (_events_per_year(freq), *values)):
            w.blockSignals(True)
            w.setValue(float(v))
            w.blockSignals(False)

    def load(self, *_: Any) -> None:
        """The stored figures of the risk or event."""
        if not self.risk_id:
            return
        self.timer.stop()
        residual, event_id = self.after.isChecked(), self.part.currentData()
        try:
            self.stored = self.svc.risk_spec(self.risk_id, residual, event_id)
            figures = self.svc.risk_curves(self.risk_id, residual, event_id)
        except Exception as e:  # shown, not raised: the profile is a side panel
            self.note.setText(f"<span style='color:#b91c1c'>{html.escape(tr(str(e)))}</span>")
            self.curve.set_curves(None)
            self.counts.set_bars([], [])
            return
        self._fill(*self.stored, figures)
        try:
            self._show_calibration(self.svc.calibration_check(self.risk_id))
        except Exception:  # a side note: the profile shows without it
            self._show_calibration(None)
        self.note.setText("The stored estimate" + (" after controls." if residual else " before controls.")
                          + " Change an input to see what it would mean.")
        self._draw(figures)

    def _draw(self, figures: Dict[str, Any]) -> None:
        self.curve.set_curves(figures)
        counts = figures.get("counts") or []
        self.counts.set_bars([str(n) for n in range(len(counts))], counts)

    def inputs(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """The inputs as a frequency and a loss per event. ValueError if they do not make a curve."""
        lo, mid, high = self.minimum.value(), self.median.value(), self.p90.value()
        if not lo < mid < high:
            raise ValueError("The minimum must be below the median, and the median below the downside (P90).")
        return ({"type": "poisson", "rate": round(self.rate.value(), 6)},
                {"dist": "lognorm_min_p50_p90", "min": lo, "p50": mid, "p90": high})

    def _edited(self, *_: Any) -> None:
        self.timer.start()

    def what_if(self) -> None:
        if not self.risk_id or self.stored is None:
            return
        try:
            freq, impact = self.inputs()
            stored = self.stored[1]
            spec: Any = (Severity(impact, stored.duration, stored.terms, stored.share)
                         if isinstance(stored, Severity) else impact)
            figures = curves.risk_curves(freq, spec)
        except Exception as e:
            self.note.setText(f"<span style='color:#b91c1c'>{html.escape(tr(str(e)))}</span>")
            return
        self.note.setText("<b>What-if</b>: not saved. Save writes these inputs to the "
                          + ("event." if self.part.currentData() else "risk."))
        self._draw(figures)

    def save(self) -> None:
        if not self.risk_id or not self.can_edit:
            return
        try:
            freq, impact = self.inputs()
        except ValueError as e:
            show_error(self, e)
            return
        risk = self.svc.get_risk(self.risk_id)
        residual, event_id = self.after.isChecked(), self.part.currentData()
        if event_id is None:
            if risk.events:
                QMessageBox.information(self, "RiskMesh", "This risk's figures come from its events: "
                                        "choose an event to change it.")
                return
            after = residual and bool(risk.residual_frequency or risk.residual_impact)
            changes = {"residual_frequency": freq, "residual_impact": impact} if after else \
                {"frequency": freq, "impact": impact}
        else:
            events = [dict(e) for e in risk.events]
            event = next(e for e in events if e["id"] == event_id)
            if event.get("consequences"):
                QMessageBox.information(self, "RiskMesh", "This event's loss is the sum of its consequences: "
                                        "change them in the risk's dialog.")
                return
            after = residual and bool(event.get("residual_frequency") or event.get("residual_impact"))
            event.update({"residual_frequency": freq, "residual_impact": impact} if after else
                         {"frequency": freq, "impact": impact})
            changes = {"events": events}
        with self.svc.context(reason="Changed in the risk profile"):
            if guarded(self, lambda: self.svc.update_risk(self.risk_id, **changes)) is not None:
                self.load()
                self.saved.emit()
