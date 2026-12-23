"""
Calibration in the workflow: one risk's observed events against its estimate (services/evidence.py),
with the calibrated value and its interval, and the decision - apply it, or keep the estimate - each
with a reason for the audit log. Nothing changes without one of the two buttons.
"""
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..services import RiskService
from .theme import muted_label
from .widgets import guarded, money

STATUS = {
    "disagrees": "The observed events disagree with the estimate.",
    "fits": "The observed events fit the estimate.",
    "kept": "Decided since the last observed event: off the review list until new events are recorded.",
    "no_data": "No events of our own are recorded for this risk yet.",
}
REASONS = {
    "frequency_above": "The estimate is above the calibrated 90% interval: fewer events happened than it expects.",
    "frequency_below": "The estimate is below the calibrated 90% interval: more events happened than it expects.",
    "tail_heavier": "The largest observed losses have a heavier tail than the estimate.",
    "outage_cost": "The model puts the observed outages at a cost far from what they cost.",
}
DECISIONS = {"kept": "kept", "applied": "applied"}
FIELDS = {"frequency": "Events a year", "residual_frequency": "Events a year after controls"}


def rate(value: Optional[float]) -> str:
    return "-" if value is None else f"{value:.3f}"


def status_text(check: Dict[str, Any]) -> str:
    """For a table: to review, or the last decision."""
    if check["needs_review"]:
        return "to review"
    review = check.get("review") or {}
    return DECISIONS.get(review.get("decision", ""), check["status"])


class CalibrationReviewDialog(QDialog):
    """One risk: what its events say, the calibrated value and interval, and the decision on it."""

    def __init__(self, svc: RiskService, risk_id: str, can_edit: bool = True, expert_years: float = 2.0,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc, self.risk_id, self.expert_years = svc, risk_id, expert_years
        c = svc.calibration_check(risk_id, expert_years)
        self.check = c
        self.setWindowTitle(f"Calibration: {c['risk']}")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        status = QLabel(STATUS[c["status"]])
        font = status.font()
        font.setBold(True)
        status.setFont(font)
        status.setWordWrap(True)
        lay.addWidget(status)
        for r in c["reasons"]:
            line = QLabel(REASONS.get(r["kind"], r["text"]))
            line.setWordWrap(True)
            lay.addWidget(line)
        form = QFormLayout()
        form.addRow(FIELDS.get(c["frequency_field"], c["frequency_field"]), QLabel(rate(c["current_rate"])))
        form.addRow("Calibrated", QLabel(rate(c["calibrated_rate"])))
        form.addRow("90% interval", QLabel(f"{rate(c['interval'][0])} – {rate(c['interval'][1])}"))
        form.addRow("Observed a year", QLabel(rate(c["observed_rate"])))
        form.addRow("Observed events", QLabel(str(c["events"])))
        form.addRow("Years of data", QLabel(f"{c['years']:.1f}"))
        form.addRow("Data since", QLabel(c["since"] or "-"))
        if c["suggested_impact"] and c["current_impact"]:
            now, new = c["current_impact"], c["suggested_impact"]
            form.addRow("Loss per event P10 – P90", QLabel(
                f"{money(now['p10']).strip()} – {money(now['p90']).strip()}  →  "
                f"{money(new['p10']).strip()} – {money(new['p90']).strip()}"))
        outage = c.get("outage") or {}
        bt = outage.get("backtest") or {}
        if bt.get("count"):
            form.addRow("Observed outages: model – actual", QLabel(
                f"{money(bt['predicted']).strip()} – {money(bt['observed']).strip()}  ({bt['count']})"))
        if bt.get("penalties_count"):
            form.addRow("Penalties: model – paid", QLabel(
                f"{money(bt['predicted_penalties']).strip()} – {money(bt['penalties_paid']).strip()}"))
        now, new = outage.get("current_duration") or {}, outage.get("suggested_duration")
        if new and now.get("dist") == "lognorm_p10_p90":
            form.addRow("Outage hours P10 – P90", QLabel(f"{now['p10']:g} – {now['p90']:g}  →  "
                                                         f"{new['p10']:g} – {new['p90']:g}"))
        lay.addLayout(form)
        review = c.get("review")
        if review:
            last = QLabel(f"Last decision: {DECISIONS.get(review.get('decision'), '-')} {review.get('date') or ''}"
                          f" – {review.get('reason') or '-'}")
            last.setTextFormat(Qt.PlainText)   # the reason is someone's text, not markup
            last.setWordWrap(True)
            lay.addWidget(last)
        for note in (c["reopened"], c["apply_blocked"], c["incidents_note"]):
            if note:
                label = muted_label(note)
                label.setWordWrap(True)
                lay.addWidget(label)
        self.with_loss = QCheckBox("Also apply the calibrated loss per event")
        self.with_loss.setVisible(bool(c["suggested_impact"]))
        lay.addWidget(self.with_loss)
        self.with_outage = QCheckBox("Also apply the calibrated outage duration")
        self.with_outage.setVisible(bool(new))
        lay.addWidget(self.with_outage)
        self.reason = QLineEdit()
        self.reason.setPlaceholderText("Why: recorded in the audit log (required)")
        lay.addWidget(self.reason)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.apply_button = QPushButton("Apply the calibrated value")
        self.keep_button = QPushButton("Keep the estimate")
        self.apply_button.setEnabled(can_edit and not c["apply_blocked"] and c["status"] != "no_data")
        self.keep_button.setEnabled(can_edit and c["status"] != "no_data")
        self.reason.setEnabled(can_edit)
        buttons.addButton(self.apply_button, QDialogButtonBox.ActionRole)
        buttons.addButton(self.keep_button, QDialogButtonBox.ActionRole)
        self.apply_button.clicked.connect(self.apply)
        self.keep_button.clicked.connect(self.keep)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _reason(self) -> Optional[str]:
        reason = self.reason.text().strip()
        if not reason:
            QMessageBox.information(self, "Calibration", "Give a reason: it is recorded in the audit log.")
            return None
        return reason

    def apply(self) -> None:
        reason = self._reason()
        if reason and guarded(self, lambda: self.svc.apply_calibration(
                self.risk_id, impact=self.with_loss.isChecked(), outage=self.with_outage.isChecked(),
                expert_years=self.expert_years, reason=reason)):
            self.accept()

    def keep(self) -> None:
        reason = self._reason()
        if reason and guarded(self, lambda: self.svc.keep_estimate(self.risk_id, reason,
                                                                    expert_years=self.expert_years)):
            self.accept()
