"""
The page to click through the organisation on: each unit with the risks of every unit below it, how bad a bad year
is, and how the controls stand (services/unit_view.py).
"""
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QStyledItemDelegate,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..services.effectiveness import DOUBT, STATE
from ..services.unit_view import FAILS, NOT_SHOWN, STANDING, WORKS, WORKS_PARTLY
from .charts import TreemapChart
from .i18n import tr
from .pages import Page
from .theme import ACCENT, BORDER, role
from .widgets import Card, Table, busy, compact, guarded, heading, money

STANDS = {FAILS: "Does not work", NOT_SHOWN: "Not shown to work", WORKS_PARTLY: "Works partly", WORKS: "Works"}
STRIP = {WORKS: "#16a34a", WORKS_PARTLY: "#eab308", NOT_SHOWN: "#94a3b8", FAILS: "#dc2626"}
TINT = {WORKS: "#bbf7d0", WORKS_PARTLY: "#fef08a", NOT_SHOWN: "#e5e7eb", FAILS: "#fecaca"}
TESTS = {"PASSED": "The latest test passed", "PARTIAL": "The latest test passed in part",
         "FAILED": "The latest test failed", "NOT_TESTED": "Never tested"}
FEW_RISKS = 40       # up to this many, the bad year is worked out without being asked for
PARTS = Qt.UserRole + 1


class _Strip(QStyledItemDelegate):
    """Paints a cell's [(share, colour), ...] as one thin bar; the rest of it is grey."""

    def paint(self, painter: QPainter, option: Any, index: Any) -> None:
        super().paint(painter, option, index)
        parts = index.data(PARTS)
        if not parts:
            return
        r = option.rect.adjusted(8, 0, -8, 0)
        bar = QRectF(r.left(), r.center().y() - 3, max(r.width(), 1), 7)
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(BORDER))
        painter.drawRect(bar)
        x = bar.left()
        for share, colour in parts:
            width = bar.width() * share
            painter.setBrush(QColor(colour))
            painter.drawRect(QRectF(x, bar.top(), width, bar.height()))
            x += width
        painter.restore()

    def sizeHint(self, option: Any, index: Any) -> QSize:
        return QSize(90, 30)


def _why(control: Dict[str, Any]) -> str:
    """What it stands on: AssuranceMesh's conclusion with its reasons, or the latest test."""
    text = TESTS.get(control["basis"])
    if text is None:
        text = "; ".join([tr(STATE.get(control["basis"], control["basis"])),
                          *(tr(DOUBT.get(w, w)) for w in control["why"])])
    return text


class UnitRisksPage(Page):
    """A tree to click in, and beside it the unit chosen with everything below it."""

    def __init__(self, svc: Any, on_change: Callable[[], None]):
        super().__init__(svc, on_change)
        self.unit_id: Optional[str] = None
        self.data: Dict[str, Any] = {}
        self.open_risk: Optional[Callable[[str], None]] = None     # set by the window: shows it on the Risks page
        self.layout_.addWidget(heading("Risks by unit"))
        self.path = QHBoxLayout()
        self.path.setSpacing(2)
        self.layout_.addLayout(self.path)

        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(12)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Unit", "Risks", "Expected loss / year", "Share", "Controls"])
        self.tree.setItemDelegateForColumn(3, _Strip(self.tree))
        self.tree.setItemDelegateForColumn(4, _Strip(self.tree))
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.currentItemChanged.connect(self._chosen)
        left = QWidget()
        beside = QVBoxLayout(left)
        beside.setContentsMargins(0, 0, 0, 0)
        beside.addWidget(self.tree, 1)
        colours = role(QLabel("Controls: green works, yellow works partly, grey is not shown to work, red does not work."),
                       "muted")
        colours.setWordWrap(True)
        beside.addWidget(colours)
        split.addWidget(left)

        right = QWidget()
        column = QVBoxLayout(right)
        column.setContentsMargins(0, 0, 0, 0)
        grid = QGridLayout()
        self.cards = {key: Card(caption) for key, caption in (
            ("loss", "Expected loss / year after controls"), ("controls", "Controls shown to work"),
            ("p90", "Exceeded one year in ten"), ("p99", "Exceeded one year in a hundred"))}
        for i, card in enumerate(self.cards.values()):
            grid.addWidget(card, i // 2, i % 2)
        column.addLayout(grid)
        self.calculate = QPushButton("Work out the bad years")
        self.calculate.clicked.connect(lambda: self._bad_year(asked=True))
        column.addWidget(self.calculate, 0, Qt.AlignLeft)
        self.limits = QLabel()
        self.limits.setTextFormat(Qt.PlainText)
        self.limits.setWordWrap(True)
        column.addWidget(self.limits)
        self.notes = role(QLabel(), "muted")
        self.notes.setWordWrap(True)
        column.addWidget(self.notes)
        self.tabs = QTabWidget()
        self.treemap = TreemapChart("Expected loss a year by part: click one to go down")
        self.treemap.item_clicked.connect(self._part)
        self.risks = Table(["Risk", "Unit", "Before controls", "After controls", "Weakest control"], numeric=[2, 3])
        self.risks.doubleClicked.connect(lambda *_: self._part(self.risks.selected_key()))
        self.controls = Table(["Control", "Status", "Why", "Date", "Risks here"], numeric=[4])
        self.tabs.addTab(self.treemap, "Where the loss comes from")
        self.tabs.addTab(self.risks, "Risks")
        self.tabs.addTab(self.controls, "Controls")
        column.addWidget(self.tabs, 1)
        split.addWidget(right)
        split.setSizes([560, 600])
        split.setStretchFactor(1, 1)
        self.layout_.addWidget(split, 1)

    # -- the tree --------------------------------------------------------------------------

    def refresh(self) -> None:
        self.data = guarded(self, self.svc.risks_by_unit) or {}
        if not self.data:
            return
        rows = self.data["units"]
        if self.unit_id not in rows:       # closed or deleted since
            self.unit_id = None
        shut = self._shut()
        self.tree.blockSignals(True)
        self.tree.clear()
        whole = rows[None]["loss_after"]

        def add(uid: Optional[str], parent: Any) -> None:
            row = rows[uid]
            item = QTreeWidgetItem([row["name"], str(row["risks"]), compact(row["loss_after"]), "", ""])
            item.setData(0, Qt.UserRole, uid)
            item.setToolTip(0, row["name"])
            item.setToolTip(2, money(row["loss_after"]))
            for col in (1, 2):
                item.setTextAlignment(col, Qt.AlignRight | Qt.AlignVCenter)
            share = row["loss_after"] / whole if whole > 0 else 0.0
            item.setData(3, PARTS, [(min(max(share, 0.0), 1.0), ACCENT)])
            item.setToolTip(3, f"{share:.0%} of the whole organisation's expected loss")
            n = sum(row["controls"].values())
            if n:
                item.setData(4, PARTS, [(row["controls"][s] / n, STRIP[s]) for s in reversed(STANDING)])
                item.setToolTip(4, self._counts(row))
            else:
                item.setToolTip(4, "No implemented control acts on these risks")
            if parent is None:
                self.tree.addTopLevelItem(item)
            else:
                parent.addChild(item)
            for child in row["children"]:
                add(child, item)
            item.setExpanded(uid not in shut)
        add(None, None)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in (1, 2):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        for col in (3, 4):
            self.tree.setColumnWidth(col, 72)
        self.tree.setCurrentItem(self._item(self.unit_id))
        self.tree.blockSignals(False)
        self.show_unit()

    def _items(self) -> List[QTreeWidgetItem]:
        out = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        for item in out:                   # grows while it is walked
            out.extend(item.child(i) for i in range(item.childCount()))
        return out

    def _shut(self) -> set:
        return {i.data(0, Qt.UserRole) for i in self._items() if i.childCount() and not i.isExpanded()}

    def _item(self, uid: Optional[str]) -> Optional[QTreeWidgetItem]:
        return next((i for i in self._items() if i.data(0, Qt.UserRole) == uid), None)

    def _chosen(self, item: Optional[QTreeWidgetItem], _previous: Any = None) -> None:
        if item is not None:
            self.unit_id = item.data(0, Qt.UserRole)
            self.show_unit()

    def go(self, uid: Optional[str]) -> None:
        """To a unit; None is the whole organisation."""
        item = self._item(uid)
        if item is not None:
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)

    def _part(self, key: Optional[str]) -> None:
        if key in self.data["units"] and key is not None:
            self.go(key)
        elif key in self.data["risks"] and self.open_risk is not None:
            self.open_risk(key)
        elif key == "own":
            self.tabs.setCurrentWidget(self.risks)

    # -- the unit chosen -------------------------------------------------------------------

    @staticmethod
    def _counts(row: Dict[str, Any]) -> str:
        c = row["controls"]
        return (f"{c[WORKS]} work, {c[WORKS_PARTLY]} partly, {c[NOT_SHOWN]} not shown to work, "
                f"{c[FAILS]} do not work")

    def show_unit(self) -> None:
        row, risks, controls = self.data["units"][self.unit_id], self.data["risks"], self.data["controls"]
        self._show_path()
        self.cards["loss"].set(compact(row["loss_after"]), f"{compact(row['loss_before'])} before controls")
        n = sum(row["controls"].values())
        self.cards["controls"].set(f"{row['controls'][WORKS]} of {n}" if n else "–", " · ".join(
            [self._counts(row)] * bool(n) + [f"{row['without_controls']} risks without an implemented control"]))
        top = row
        while len(top["children"]) == 1 and not top["own_risks"]:     # a single unit with everything: what is in it
            top = self.data["units"][top["children"][0]]
        if top["children"]:
            parts = [(c, self.data["units"][c]["name"], self.data["units"][c]["loss_after"]) for c in top["children"]]
            if top["own_risks"]:
                parts.append(("own", f"{top['name']} {tr('(own risks)')}" if top["id"] else tr("(no unit)"),
                              top["own_loss"]))
        else:
            parts = [(i, risks[i]["name"], risks[i]["loss_after"]) for i in top["risk_ids"]]
        self.treemap.set_items(parts)

        mine = sorted((risks[i] for i in row["risk_ids"]), key=lambda r: -r["loss_after"])
        rows, colours = [], {}
        for k, r in enumerate(mine):
            worst = min((controls[c]["standing"] for c in r["control_ids"]), key=STANDING.index, default=None)
            unit = self.data["units"].get(r["business_unit_id"])
            rows.append([r["name"], unit["name"] if unit else "", money(r["loss_before"]), money(r["loss_after"]),
                         STANDS[worst] if worst else "No control"])
            if worst:
                colours[(k, 4)] = TINT[worst]
        self.risks.fill(rows, keys=[r["id"] for r in mine], colors=colours)
        here = set(row["risk_ids"])
        acts = sorted((controls[c] for c in row["control_ids"]), key=lambda c: STANDING.index(c["standing"]))
        self.controls.fill([[c["name"], STANDS[c["standing"]], _why(c), c["date"] or "",
                             len(here.intersection(c["risk_ids"]))] for c in acts], keys=[c["id"] for c in acts],
                           colors={(k, 1): TINT[c["standing"]] for k, c in enumerate(acts)})
        self.tabs.setTabText(1, f"Risks: {len(mine)}")
        self.tabs.setTabText(2, f"Controls: {len(acts)}")
        self._bad_year()

    def _bad_year(self, asked: bool = False) -> None:
        few = asked or len(self.data["units"][self.unit_id]["risk_ids"]) <= FEW_RISKS
        self.calculate.setVisible(not few)
        self.limits.setVisible(False)
        self.notes.setVisible(False)
        for key in ("p90", "p99"):
            self.cards[key].set("–", "")
        if not few:
            return
        with busy():
            d = guarded(self, lambda: self.svc.unit_bad_year(self.unit_id))
        if d is None or d["after"] is None:
            return
        for key in ("p90", "p99"):
            self.cards[key].set(compact(d["after"][key]), f"{compact(d['before'][key])} before controls")
        over = [a["name"] for a in d["limits"] if a["breached"]]
        if d["limits"]:
            role(self.limits, "error" if over else "success")
            self.limits.setText(f"Above the limit: {', '.join(over)}" if over else
                                f"Within the limit: {', '.join(a['name'] for a in d['limits'])}")
            self.limits.setVisible(True)
        notes = [tr("A bad year is worked out for these risks together. The units' own figures are not added up, because "
                    "they rarely have their bad year at the same time.")]
        if d["if_they_work"]:
            notes.insert(0, tr(f"The expected loss would be {money(d['if_they_work'])} lower if the controls that are "
                               "not concluded to work did."))
        if d["note"]:
            notes.append(tr(d["note"]))
        self.notes.setText("\n".join(notes))
        self.notes.setVisible(True)

    def _show_path(self) -> None:
        """The units above the chosen one, each a button that goes there."""
        while self.path.count():
            old = self.path.takeAt(0).widget()
            if old is not None:
                old.hide()
                old.deleteLater()
        steps, uid = [], self.unit_id
        while uid is not None:
            steps.append(uid)
            uid = self.data["units"][uid]["parent_id"]
        for k, step in enumerate([None, *reversed(steps)]):
            if k:
                self.path.addWidget(role(QLabel("›"), "muted"))
            button = QPushButton(self.data["units"][step]["name"])
            button.setObjectName("Crumb")
            button.setEnabled(step != self.unit_id)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _=False, to=step: self.go(to))
            self.path.addWidget(button)
        self.path.addStretch()
