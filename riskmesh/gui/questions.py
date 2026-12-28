"""
The pages under *Further questions*: what breaks the limit, the weak links, what will be fixed too late, common causes and
the weight of each expert's estimates. They only read; nothing is stored (see services/questions.py).
"""
import os
from typing import Any, Dict, List

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QSplitter,
)

from ..domain import files
from .i18n import tr
from .pages import Page
from .widgets import Table, guarded, heading, money, money_spin

RED, GREEN = "#fecaca", "#bbf7d0"
FEATURE_NAMES = {"severity": "Its severity", "open_on_host": "Others open on the same machine",
                 "host_late": "The machine's earlier share late", "same_late": "The weakness' earlier share late",
                 "found_that_day": "How many were found that day"}


def percent(value: Any, digits: int = 1) -> str:
    return "–" if value is None else f"{value:.{digits}%}"


class QuestionPage(Page):
    """A heading, what the page answers, a row of choices, tables below each other and the result in sentences."""

    def _top(self, title: str, intro: str) -> QHBoxLayout:
        self.layout_.addWidget(heading(title))
        text = QLabel(intro)
        text.setWordWrap(True)
        self.layout_.addWidget(text)
        bar = QHBoxLayout()
        self.layout_.addLayout(bar)
        self.said = QLabel()
        self.said.setWordWrap(True)
        self.layout_.addWidget(self.said)
        return bar

    def _tables(self, *tables: Table) -> None:
        split = QSplitter(Qt.Vertical)
        for t in tables:
            split.addWidget(t)
        self.layout_.addWidget(split, 1)


class ReverseStressPage(QuestionPage):
    """What it takes before a loss that must not happen happens."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        bar = self._top("What breaks the limit", "Which years cost more than you can bear, and how much worse than estimated "
                        "must things be before it happens more often than you accept?")
        self.limit = money_spin()
        self.limit.setSpecialValueText(tr("From the appetite"))
        self.accepted = QDoubleSpinBox()
        self.accepted.setRange(0, 50)
        self.accepted.setDecimals(2)
        self.accepted.setSuffix(" %")
        self.accepted.setSpecialValueText(tr("From the appetite, else 1 %"))
        run = QPushButton("Calculate")
        run.setProperty("primary", True)
        run.clicked.connect(self.calculate)
        for w in (QLabel("Loss a year that must not be reached"), self.limit, QLabel("Accepted in"), self.accepted,
                  QLabel("of the years"), run):
            bar.addWidget(w)
        bar.addStretch(1)
        self.ways = Table(["What reaches the limit together", "Share of those years", "Chance a year"], numeric=[1, 2])
        self.risks = Table(["Risk", "Part of the loss in those years", "Needed to reach it", "Reaches it alone",
                            "Times as large before it is too often"], numeric=[1, 2, 3, 4])
        self.risks.setToolTip("Needed to reach it: in how many of those years the limit would have held without this risk. "
                              "Times as large: this risk's losses alone, the others as estimated.")
        self._tables(self.ways, self.risks)

    def refresh(self) -> None:
        self.said.setText("Choose the limit and calculate. It takes a few seconds.")
        self.ways.fill([])
        self.risks.fill([])

    def calculate(self) -> None:
        o = guarded(self, lambda: self.svc.reverse_stress_test(self.limit.value() or None,
                                                               self.accepted.value() / 100 or None))
        if not o:
            return
        self.ways.fill([[" + ".join(s["risks"]), percent(s["share"]), percent(s["chance"], 2)] for s in o["stories"]])
        self.risks.fill([[r["name"], percent(r["share_of_loss"]), percent(r["decisive"]), percent(r["chance_alone"], 2),
                          "never" if r["factor"] is None else f"{r['factor']:.1f}"] for r in o["risks"]])
        first = [f"Limit: {money(o['limit'])}"] + ([f"Appetite: {o['appetite']}"] if o["appetite"] else [])
        self.said.setText("\n".join(first + o["said"] + [o["note"]]))


class WeakLinksPage(QuestionPage):
    """Which supplier, subcontractor or asset takes most down with it."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        self._top("Weak links", "Which supplier, subcontractor or asset takes most services down when it fails? Counted through "
                  "the links you have registered, also through subcontractors, and with working backups taken into account.")
        self.table = Table(["Supplier or asset", "Services down", "Of them through others", "Critical", "Customers",
                            "Saved by a backup", "Which"], numeric=[1, 2, 3, 4, 5])
        self.pairs = Table(["Two that take a service down together", "Services down", "Critical", "Which"], numeric=[1, 2])
        self.between = Table(["Where most passes through", "Share of the ways to a customer"], numeric=[1])
        self._tables(self.table, self.pairs, self.between)

    def refresh(self) -> None:
        o = guarded(self, self.svc.weak_links)
        if not o:
            return
        self.table.fill([[r["name"], r["services"], r["through_others"], r["critical_services"], r["customers"],
                          r["backed_up"], ", ".join(r["service_names"])] for r in o["rows"]],
                        colors={(i, 2): RED for i, r in enumerate(o["rows"]) if r["hidden"]})
        self.pairs.fill([[" + ".join(p["names"]), p["services"], p["critical_services"], ", ".join(p["service_names"])]
                         for p in o["pairs"]])
        self.between.fill([[b["name"], percent(b["share"])] for b in o["between"]])
        said = o["said"] + ([] if o["pairs_complete"] else ["There are too many pairs to try them all."])
        self.said.setText("\n".join(said))


class LateFixesPage(QuestionPage):
    """Which open vulnerabilities will probably not be fixed in time."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        bar = self._top("Fixed too late", "Which open vulnerabilities will probably not be fixed in time? Learnt from your own "
                        "scans, and only shown when it has done better on your own past than a simple guess.")
        self.within = QSpinBox()
        self.within.setRange(1, 365)
        self.within.setValue(30)
        self.within.setSuffix(tr(" days"))
        self.within.setKeyboardTracking(False)
        self.within.valueChanged.connect(self.refresh)
        bar.addWidget(QLabel("In time is within"))
        bar.addWidget(self.within)
        bar.addStretch(1)
        self.table = Table(["Vulnerability", "Machine", "Severity", "Chance it is late", "Days open", "Days left"],
                           numeric=[3, 4, 5])
        self.shares = Table(["Severity", "Outcome known", "Late", "Share late"], numeric=[1, 2, 3])
        self.weights = Table(["What it goes by", "Odds of being late, per ordinary step"], numeric=[1])
        self.weights.setToolTip("Above 1: more of it makes it more likely to be late. A step is one standard deviation.")
        self._tables(self.table, self.shares, self.weights)

    def refresh(self) -> None:
        o = guarded(self, lambda: self.svc.late_vulnerabilities(self.within.value(), 500))
        if not o:
            return
        self.table.fill([[v["title"], v["host"], v["severity"], percent(v["chance"], 0), v["days_open"], v["days_left"]]
                         for v in o["open"]],
                        colors={(i, 3): RED for i, v in enumerate(o["open"]) if v["chance"] >= 0.5})
        self.shares.fill([[s["severity"], s["known"], s["late"], percent(s["share"], 0)] for s in o["shares"]])
        self.weights.fill([[FEATURE_NAMES[w["what"]], f"{w['odds']:.2f}"] for w in o["weights"]])
        self.said.setText("\n".join(o["said"] or ["There are no vulnerability scans."]))


class CommonCausesPage(QuestionPage):
    """What one event says about the others, through the causes they share."""

    CHOICES = {"risk": (("Happened this year", "happened"), ("Did not happen", "not_happened")),
               "driver": (("Is having a bad year", "bad_years"), ("Is not having a bad year", "good_years"))}

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        bar = self._top("Common causes", "How often do several risks happen in the same year, because they share a cause? And "
                        "when one has happened: which others are now more likely?")
        self.what = QComboBox()
        self.what.setMinimumWidth(260)
        self.what.currentIndexChanged.connect(self._answers)
        self.answer = QComboBox()
        add = QPushButton("Add")
        add.setProperty("primary", True)
        add.clicked.connect(self.add)
        clear = QPushButton("Start over")
        clear.clicked.connect(self.start_over)
        for w in (QLabel("What you know"), self.what, self.answer, add, clear):
            bar.addWidget(w)
        bar.addStretch(1)
        self.given: Dict[str, List[str]] = {}
        self.table = Table(["Risk", "Usual chance a year", "Chance now", "Usual expected loss", "Expected loss now", "Causes"],
                           numeric=[1, 2, 3, 4])
        self.drivers = Table(["Cause", "Usual chance of a bad year", "Chance now"], numeric=[1, 2])
        self._tables(self.table, self.drivers)

    def _answers(self) -> None:
        key = self.what.currentData()
        self.answer.clear()
        for text, value in self.CHOICES[key[0]] if key else ():
            self.answer.addItem(text, value)

    def add(self) -> None:
        key = self.what.currentData()
        if not key:
            return
        for ids in self.given.values():     # the latest word counts
            if key[1] in ids:
                ids.remove(key[1])
        self.given.setdefault(self.answer.currentData(), []).append(key[1])
        self._show()

    def start_over(self) -> None:
        self.given = {}
        self._show()

    def refresh(self) -> None:
        here = self.what.currentData()
        there = ([("risk", r.id, r.name) for r in sorted(self.svc.list_risks(), key=lambda r: r.name.lower())]
                 + [("driver", d.id, d.name) for d in self.svc.list_drivers()])
        self.what.blockSignals(True)
        self.what.clear()
        for kind, ident, name in there:
            self.what.addItem(name, (kind, ident))
        self.what.setCurrentIndex(next((i for i, t in enumerate(there) if here and t[:2] == tuple(here)), 0))
        self.what.blockSignals(False)
        self._answers()
        known = {t[1] for t in there}
        self.given = {k: [i for i in ids if i in known] for k, ids in self.given.items()}
        if any(t[0] == "risk" for t in there):
            self._show()
        else:
            self.table.fill([])
            self.drivers.fill([])
            self.said.setText("There are no risks to analyse.")

    def _show(self) -> None:
        o = guarded(self, lambda: self.svc.common_causes(**self.given))
        if not o:
            self.given = {}
            return
        words = {"HAPPENED": "happened", "NOT_HAPPENED": "did not happen", "BAD": "bad year", "GOOD": "not a bad year"}
        asked = o["chance_of_what_was_seen"] is not None

        def now(r: Dict[str, Any], value: Any) -> str:
            return words[r["seen"]] if r["seen"] else value if asked else ""
        self.table.fill([[r["name"], percent(r["before"]), now(r, percent(r["after"])), money(r["loss_before"]),
                          "" if r["seen"] or not asked else money(r["loss_after"]), ", ".join(r["driver_names"])]
                         for r in o["risks"]],
                        colors={(i, 2): RED for i, r in enumerate(o["risks"])
                                if r["after"] is not None and r["after"] > r["before"] * 1.25})
        self.drivers.fill([[d["name"], percent(d["before"]), now(d, percent(d["after"]))] for d in o["drivers"]],
                          colors={(i, 2): RED for i, d in enumerate(o["drivers"])
                                  if not d["seen"] and d["after"] > d["before"] * 1.25})
        self.said.setText("\n".join(o["said"] + [o["note"]]))


class ExpertWeightsPage(QuestionPage):
    """Whose estimates should weigh most, by how their ranges held on questions with a known answer."""

    def __init__(self, svc, on_change):
        super().__init__(svc, on_change)
        bar = self._top("Weight of the experts", "Whose estimates should weigh most? Ask each expert for a low, middle and high "
                        "value to at least 10 questions you know the answer to, and to those you want to know. The weight "
                        "follows from how well their ranges held, and how narrow they were.")
        read = QPushButton("Open answers…")
        read.setProperty("primary", True)
        read.clicked.connect(self.open_answers)
        template = QPushButton("Save a template…")
        template.clicked.connect(self.save_template)
        bar.addWidget(read)
        bar.addWidget(template)
        bar.addStretch(1)
        self.table = Table(["Expert", "Weight", "Ranges that held", "Fits what they said", "Narrowness"], numeric=[1, 2, 3, 4])
        self.table.setToolTip("Fits what they said: how likely it is to see this if their ranges are right (1 is best, below "
                              "0.05 is poor). Narrowness: higher is narrower.")
        self.answers = Table(["Question", "Known answer", "Low", "Middle", "High", "Middle if all count equally"],
                             numeric=[1, 2, 3, 4, 5])
        self._tables(self.table, self.answers)

    def refresh(self) -> None:
        if not self.said.text():
            self.said.setText("Nothing is stored: the file is read again each time.")

    def save_template(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save a template", "experts.csv", "CSV (*.csv)")
        if path:
            guarded(self, lambda: files_write(path, self.svc.expert_template()))

    def open_answers(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open answers", "", "Experts' answers (*.csv *.xlsx)")
        if path:
            self.read(path)

    def read(self, path: str) -> None:
        o = guarded(self, lambda: self.svc.expert_weights(files.read_at_most(path, files.MAX_UPLOAD_BYTES),
                                                          os.path.basename(path)))
        if not o:
            return
        self.table.fill([[e["name"], percent(e["weight"], 0), f"{e['within']} / {o['known']}", f"{e['calibration']:.3f}",
                          f"{e['information']:.2f}"] for e in o["experts"]],
                        colors={(i, 1): GREEN for i, e in enumerate(o["experts"]) if e["weight"] > 0})
        ask = sorted(o["questions"], key=lambda q: q["answer"] is not None)
        self.answers.fill([[q["question"], "" if q["answer"] is None else f"{q['answer']:g}",
                            *(f"{v:.4g}" for v in q["combined"]), f"{q['even'][1]:.4g}"] for q in ask])
        self.said.setText("\n".join(o["said"]))


def files_write(path: str, text: str) -> bool:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:    # with the mark Excel needs to read the letters
        f.write(text)
    return True
