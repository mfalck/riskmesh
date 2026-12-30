"""The controls that AssuranceMesh does not conclude to work, as the desktop program shows them
(services/effectiveness.py)."""

from typing import Any, Dict, List, Optional

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..domain.models import Control
from ..services.effectiveness import DIMENSION, DOUBT, STATE, label
from .i18n import tr
from .theme import role
from .widgets import Table, guarded, money

COLOUR = {"effective": "#bbf7d0", "ineffective": "#fecaca"}


def _where(row: Dict[str, Any], said: str) -> str:
    """What is concluded, when and where: "Not effective · 2026-05-01 · Data centre B"."""
    return " · ".join(str(x) for x in (tr(said), row.get("assessed_on"), row.get("place")) if x)


def remarks(row: Dict[str, Any]) -> List[str]:
    """Why the conclusion does not hold or may not, and where the control is not assessed."""
    places = row.get("not_assessed_in") or []
    codes = dict.fromkeys([*(row.get("why") or []), *(row.get("doubts") or [])])
    return [tr(DOUBT.get(d, d.replace("_", " ").lower())) for d in codes] \
        + ([tr("not assessed in") + " " + ", ".join(places)] if places else [])


def control_text(c: Control) -> str:
    """The latest conclusion in each dimension on one control, a line each, and whether it counts; empty when none."""
    lines = []
    for key, name in DIMENSION.items():
        d = c.conclusions.get(key)
        if d:
            said = "; ".join(remarks(d))
            period = f" ({d['period_start']} – {d['period_end']})" if d.get("period_start") and d.get("period_end") else ""
            lines.append(f"{tr(name)}: {_where(d, label(d['conclusion']))}{period}" + (f" ({said})" if said else ""))
    if (c.conclusions.get("OPERATING_EFFECTIVENESS") or {}).get("proven_until"):
        lines.append(tr(f"There is proof that it ran until {c.conclusions['OPERATING_EFFECTIVENESS']['proven_until']}."))
    a = c.assurance
    if a:
        what = f"In the figures: {STATE[a['state']]}, 0% of its effect counts." if not a["factor"] else \
            f"In the figures: its effect counts until {c.assurance_override['expires']}, by an override." \
            if a["effective_factor_source"] == "override_note" else "In the figures: its effect counts."
        lines.append(tr(what))
    return "\n".join(lines)


def warnings(found: Dict[str, Any]) -> List[str]:
    """What the pages say about them, a line each."""
    def names(rows: List[Dict[str, Any]]) -> str:
        return ", ".join(x["name"] for x in rows[:5]) + (" …" if len(rows) > 5 else "")
    zero = [c for c in found["controls"] if not c["counts"] and not c["risks"]]
    still = [c for c in found["controls"] if not c["counts"] and c["risks"]]
    by_override = [c for c in found["controls"] if c["counts"]]
    return [text + names(rows) for text, rows in (
        ("Not concluded effective, so they count 0%: ", zero),
        ("Not concluded effective, but still in an estimate that is lower than the verified controls support: ", still),
        ("Not concluded effective, but they count by an override: ", by_override),
        ("Their conclusion or override has run out since the figures were made: ", found["due"])) if rows]


def open_dialog(page: Any) -> None:
    dialog = UnprovenDialog(page.svc, page)
    dialog.exec()
    if dialog.moved:
        page.changed()


class OverrideDialog(QDialog):
    """Why the effect of a control that is not concluded effective is to count, and until when."""

    def __init__(self, name: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("Let it count for a while")
        form = QFormLayout(self)
        about = QLabel(f"The effect of '{name}' will count although AssuranceMesh does not conclude that it works. It "
                       "ends on the day you choose, or before that if the conclusion changes.")
        about.setWordWrap(True)
        form.addRow(about)
        self.reason = QPlainTextEdit()
        form.addRow("Reason (required)", self.reason)
        self.until = QDateEdit(QDate.currentDate().addMonths(3))
        self.until.setMinimumDate(QDate.currentDate().addDays(1))
        self.until.setCalendarPopup(True)
        self.until.setDisplayFormat("yyyy-MM-dd")
        form.addRow("The last day it counts", self.until)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class UnprovenDialog(QDialog):
    """The implemented controls that are not concluded effective: 0%, by an override, or still in an estimate."""

    def __init__(self, svc: Any, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.svc, self.moved = svc, False
        self.setWindowTitle("Not concluded effective")
        self.resize(1150, 600)
        layout = QVBoxLayout(self)
        self.said = QLabel()
        self.said.setWordWrap(True)
        layout.addWidget(self.said)
        self.table = Table(["Control", "Conclusion", "Risk", "Loss a year", "Without the effect", "In the figures",
                            "Remarks"], numeric=[3, 4])
        layout.addWidget(self.table, 1)
        self.work = QLabel()
        self.work.setWordWrap(True)
        layout.addWidget(self.work)
        self.doubt = QLabel()
        self.doubt.setWordWrap(True)
        layout.addWidget(self.doubt)
        note = QLabel("A control counts only while AssuranceMesh concludes that it works. Estimates entered by hand do not "
                      "follow: assess those risks again.")
        note.setWordWrap(True)
        role(note, "muted")
        layout.addWidget(note)
        bar = QHBoxLayout()
        self.override = QPushButton("Let it count for a while…")
        self.override.clicked.connect(self.set_override)
        self.withdraw = QPushButton("End the override")
        self.withdraw.clicked.connect(self.end_override)
        self.apply = QPushButton("Bring the figures up to date")
        self.apply.setToolTip("Conclusions that have become too old, and overrides that have run out, no longer count")
        self.apply.clicked.connect(lambda: self.done_with(self.svc.follow_assurance))
        for b in (self.override, self.withdraw, self.apply):
            bar.addWidget(b)
        bar.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        bar.addWidget(buttons)
        layout.addLayout(bar)
        self.table.itemSelectionChanged.connect(self.choose)
        self.refresh()

    def refresh(self) -> None:
        found = self.svc.unproven_effects()
        self.rows = {c["id"]: c for c in found["controls"]}
        rows: List[List[Any]] = []
        keys, colors = [], {}
        for c in found["controls"]:
            o = c["override"]
            first = "; ".join(remarks(c))
            still = f"counts until {o['expires']}: {o['reason']}" if o else "still in the estimate"
            lines = [[r["name"], money(r["eal"]), money(r["eal_without"]), still] for r in c["risks"]] \
                + [[name, "", "", "0%"] for name in c["taken_out"]]
            if c["driver_taken_back"]:
                lines.append([f"Driver: {c['driver_taken_back']}", "", "", "0%"])
            for i, line in enumerate(lines):
                colors[(len(rows), 1)] = COLOUR.get(c["state"], "#fef08a")
                rows.append([c["name"], _where(c, STATE[c["state"]]), *line, first if i == 0 else ""])
                keys.append(c["id"])
        self.table.fill(rows, keys=keys, colors=colors)
        t = found["total"]
        self.said.setText(tr(
            f"The effect of {sum(1 for c in found['controls'] if c['risks'])} controls that are not concluded effective is in "
            f"the figures all the same. All the risks together: expected loss {money(t['eal']).strip()} a year, without "
            f"those effects {money(t['eal_without']).strip()}. P99 {money(t['p99']).strip()}, without "
            f"{money(t['p99_without']).strip()}." if t else
            "0% of the effect of these controls is in the figures." if rows else
            "Every control whose effect counts in the figures is concluded effective, or no conclusions are known."))
        work = found["if_they_work"]
        self.work.setText("\n".join([tr("If those that count 0% did work, the expected loss a year would be lower by:")] + [
            f"{tr(STATE[x['state']])} ({len(x['controls'])}): {money(x['lower']).strip()}" for x in work["by_state"]]
            + ([f"{tr('All together')}: {money(work['lower']).strip()}"] if len(work["by_state"]) > 1 else []))
            if work else "")
        self.work.setVisible(bool(work))
        lines_ = [f"{c['name']}: {'; '.join(remarks(c))}" for c in found["in_doubt"]]
        self.doubt.setText("\n".join([tr("They count, but look again:"), *lines_]) if lines_ else "")
        self.doubt.setVisible(bool(lines_))
        self.apply.setVisible(bool(found["due"]))
        self.choose()

    def choose(self) -> None:
        c = self.rows.get(self.table.selected_key() or "")
        self.override.setEnabled(bool(c and not c["counts"] and c["state"] != "ineffective"))
        self.withdraw.setEnabled(bool(c and c["override"]))

    def done_with(self, work: Any) -> None:
        if guarded(self, work) is not None:
            self.moved = True
            self.refresh()

    def set_override(self) -> None:
        c = self.rows[self.table.selected_key()]
        ask = OverrideDialog(c["name"], self)
        if ask.exec() == QDialog.Accepted:
            self.done_with(lambda: self.svc.set_assurance_override(
                c["id"], ask.reason.toPlainText(), ask.until.date().toString("yyyy-MM-dd")))

    def end_override(self) -> None:
        key = self.table.selected_key()
        self.done_with(lambda: self.svc.withdraw_assurance_override(key))
