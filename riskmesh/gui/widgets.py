"""Shared helpers for the desktop GUI: formatting, tables, error handling, distribution editors."""

import html
import re
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from PySide6.QtCore import QObject, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..domain.decisions import how_often
from ..domain.errors import DomainError
from .i18n import tr, translate
from .theme import NAV_GROUP, NAV_ROW, SIDEBAR_MUTED, SIDEBAR_TEXT, tint

LEVEL_COLORS = {"Very High": "#fecaca", "High": "#fed7aa", "Medium": "#fef08a", "Low": "#bbf7d0", "Very Low": "#bbf7d0"}


# the open workspace's currency (ISO 4217), shown after every amount; set by the main window
CURRENCY = ""


def _coded(text: str) -> str:
    return f"{text} {CURRENCY}" if CURRENCY else text


def money(value: Optional[float]) -> str:
    """1234567.8 -> '1.234.568 DKK' (Danish thousands separator, the workspace's currency)."""
    if value is None:
        return "–"
    return _coded(f"{value:,.0f}".replace(",", "."))


def danish_amounts(text: str) -> str:
    """A text of a service, with its amounts ("1,234,567") in the form of the amounts around it ("1.234.567")."""
    return re.sub(r"(?<![\d.,])[1-9]\d{0,2}(?:,\d{3})+(?![\d,])", lambda m: m[0].replace(",", "."), text or "")


def often(events: Optional[float]) -> str:
    """0.12 -> 'every 8,3 years' (the numbers in the Danish form, as amounts)."""
    return how_often(events).translate(str.maketrans(".,", ",."))


def kri_number(value: float) -> str:
    """A measured value with the digits that matter, in the Danish form, as amounts."""
    from ..services.kri_outlook import short_number
    return short_number(value).replace(".", ",")


def compact(value: Optional[float]) -> str:
    if value is None:
        return "–"
    a = abs(value)
    if a >= 1e9:
        return _coded(f"{value / 1e9:.1f} mia.".replace(".", ",", 1))
    if a >= 1e6:
        return _coded(f"{value / 1e6:.1f} mio.".replace(".", ",", 1))
    if a >= 1e3:
        return _coded(f"{value / 1e3:.0f} t.")
    return money(value)


def title(text: Optional[str]) -> str:
    return (text or "").replace("_", " ").capitalize()


def score_level(score: float) -> str:
    return ("Very High" if score >= 16 else "High" if score >= 9 else "Medium" if score >= 4
            else "Low" if score >= 2 else "Very Low")


def describe_frequency(f: Optional[Dict[str, Any]]) -> str:
    if not f:
        return "–"
    if f["type"] == "negbin":
        from ..domain.risk_model import rate_p90_of
        return f"{f['rate']:g} / year (up to {rate_p90_of(f):.2g})"
    return f"{f['rate']:g} / year" if f["type"] == "poisson" else f"{f['p'] * 100:g}% chance"


def describe_impact(i: Optional[Dict[str, Any]]) -> str:
    if not i:
        return "–"
    d = i.get("dist")
    if d == "lognorm_p10_p90":
        return f"{compact(i['p10'])} – {compact(i['p90'])}"
    if d == "lognorm_percentiles":
        start = f"{compact(i['min'])} + " if i.get("min") else ""
        return f"{start}P{i['p_low']:g} {compact(i['low'])}, P{i['p_high']:g} {compact(i['high'])}"
    if d == "lognorm_min_p50_p90":
        return f"{compact(i['min'])} + median {compact(i['p50'])}, P90 {compact(i['p90'])}"
    if d in ("pert", "triangular"):
        return f"{compact(i['min'])} / {compact(i['mode'])} / {compact(i['max'])}"
    if d == "uniform":
        return f"{compact(i['min'])} – {compact(i['max'])}"
    if d == "fixed":
        return compact(i["value"])
    if d == "primary_secondary":
        return f"{describe_impact(i['primary'])} + {i['probability'] * 100:g}%: {describe_impact(i['secondary'])}"
    if d == "mixture" and any(p.get("failed") for p in i["parts"]):   # a control that fails in some events
        whole = sum(float(p["weight"]) for p in i["parts"])
        failed = sum(float(p["weight"]) for p in i["parts"] if p.get("failed"))
        return f"{describe_impact(i['parts'][0]['impact'])}, higher in {failed / whole:.0%} (a control fails)"
    return str(d)


def show_error(parent: Optional[QWidget], error: Exception) -> None:
    # a message can quote names from the data, which Qt would read as markup: escaped, as rich text.
    # Translated before that: the texts of the language file are not escaped
    text = html.escape(tr(str(error))).replace("\n", "<br>")
    QMessageBox.warning(parent, "RiskMesh", f"<p>{text}</p>")


@contextmanager
def busy():
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


class Background(QObject):
    """
    One long closing calculation of a page. It runs in a thread, so the window is not frozen, but a
    dialog (with Stop) blocks the window: a change of the data would make the calculation useless.
    Connect to methods only, never to lambdas that use self (see dialogs.py).
    """

    def __init__(self, page: QWidget):
        super().__init__(page)
        self.page = page
        self.work: Optional[Future[Any]] = None
        self.worker: Optional[ThreadPoolExecutor] = None
        self.stopped: Optional[threading.Event] = None
        self.progress: Optional[QProgressDialog] = None
        self.finished: Optional[Callable[[Future[Any]], None]] = None
        self.how_far = (0, "")
        self.poll = QTimer(self)
        self.poll.setInterval(200)
        self.poll.timeout.connect(self._check)

    def start(self, title_text: str, calculate: Callable[[Callable[[], bool], Callable[[int, str], None]], Any],
              finished: Callable[[Future[Any]], None]) -> None:
        """
        Runs calculate(stop, report_progress) and gives its future to `finished`. Does nothing
        if a calculation is already running.
        """
        if self.work is not None:
            return
        self.finished = finished
        self.stopped = threading.Event()
        self.how_far = (0, "Starting")
        self.progress = QProgressDialog("Calculating…", "Stop", 0, 0, self.page)
        self.progress.setWindowTitle(title_text)
        self.progress.setWindowModality(Qt.WindowModal)
        self.progress.setMinimumDuration(0)
        self.progress.canceled.connect(self._stop_clicked)
        self.worker = ThreadPoolExecutor(1, thread_name_prefix="riskmesh-closing")
        self.work = self.worker.submit(calculate, self.stopped.is_set, self._report_progress)
        self.progress.show()
        self.poll.start()

    def _report_progress(self, done: int, what: str) -> None:
        """Called in the thread, where nothing of Qt may be used: the timer shows it."""
        self.how_far = (done, what.capitalize())

    def _stop_clicked(self) -> None:
        if self.stopped is not None:
            self.stopped.set()

    def _check(self) -> None:
        if self.work is None or self.progress is None:
            return
        if self.work.done():
            finished = self.finished
            work = self._end()
            if finished is not None:
                finished(work)
                translate(self.page.window())     # what it wrote came after the last click
        elif self.stopped is not None and self.stopped.is_set():
            self.progress.setLabelText(tr("Stopping…"))
            self.progress.show()  # Stop hides the dialog, but the calculation is not over yet
        else:
            done, what = self.how_far
            self.progress.setLabelText(tr(f"{what}: {done} blocks. Nothing is closed meanwhile."))

    def _end(self) -> Future[Any]:
        """Waits for the thread, removes everything that belongs to the calculation, and returns it."""
        assert self.work is not None and self.worker is not None and self.progress is not None
        work = self.work
        self.poll.stop()
        self.worker.shutdown()
        self.progress.canceled.disconnect(self._stop_clicked)
        self.progress.close()
        self.progress.deleteLater()
        self.work = self.worker = self.progress = self.stopped = self.finished = None
        return work

    def stop(self) -> None:
        """Before the window closes: the calculation uses its storage, so it must be over."""
        if self.stopped is not None:
            self.stopped.set()
            self._end()


def guarded(parent: QWidget, fn: Callable[[], Any]) -> Any:
    """Runs fn and shows domain/validation errors as a message instead of crashing."""
    try:
        with busy():
            return fn()
    except (DomainError, ValueError, OSError) as e:
        show_error(parent, e)
        return None


def _number(text: str) -> float:
    """'1.234.568' / '63%' / '#4' -> number for sorting (Danish thousands separator)."""
    cleaned = re.sub(r"[^\d,\-]", "", text).replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return float("-inf")


class _NumericItem(QTableWidgetItem):
    def __lt__(self, other: QTableWidgetItem) -> bool:
        return _number(self.text()) < _number(other.text())


class Table(QTableWidget):
    """
    Read-only table filled from rows of values; row data kept in Qt.UserRole of column 0.
    Rows keep the order they are given in until the user clicks a column header;
    numeric columns then sort by value, not text.
    """

    def __init__(self, headers: Sequence[str], parent: Optional[QWidget] = None, numeric: Iterable[int] = ()):
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(list(headers))
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(30)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.horizontalHeader().setHighlightSections(False)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.horizontalHeader().setStretchLastSection(False)
        self.numeric = set(numeric)

    def set_headers(self, headers: Sequence[str], numeric: Iterable[int] = ()) -> None:
        """New columns (for a table that shows different things in different views)."""
        self.setRowCount(0)
        self.setColumnCount(len(headers))
        self.setHorizontalHeaderLabels(list(headers))
        self.numeric = set(numeric)

    def fill(self, rows: List[Sequence[Any]], keys: Optional[List[Any]] = None,
             colors: Optional[Dict[tuple, str]] = None) -> None:
        self.setSortingEnabled(False)
        self.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)  # keep the given order
        self.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                text = "" if value is None else str(value)
                item = _NumericItem(text) if c in self.numeric else QTableWidgetItem(text)
                if c in self.numeric:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if colors and colors.get((r, c)):
                    background, foreground = tint(colors[(r, c)])
                    item.setBackground(background)
                    item.setForeground(foreground)
                if c == 0 and keys is not None:
                    item.setData(Qt.UserRole, keys[r])
                self.setItem(r, c, item)
        self.fit()
        self.setSortingEnabled(True)

    def fit(self) -> None:
        """Columns as wide as what is in them (again when it is translated); names get the spare width."""
        self.resizeColumnsToContents()
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)

    def selected_key(self) -> Any:
        row = self.currentRow()
        if row < 0:
            return None
        item = self.item(row, 0)
        return item.data(Qt.UserRole) if item else None


class Card(QFrame):
    """A key-figure tile: small caption, big value, hint."""

    def __init__(self, caption: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("Card")  # styled by theme.STYLE_SHEET
        self.setAttribute(Qt.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(2)
        self.caption = QLabel(caption)
        self.caption.setObjectName("CardCaption")
        self.value = QLabel("–")
        self.value.setObjectName("CardValue")
        self.hint = QLabel("")
        self.hint.setObjectName("CardHint")
        self.hint.setWordWrap(True)
        for w in (self.caption, self.value, self.hint):
            layout.addWidget(w)

    def set(self, value: str, hint: str = "") -> None:
        self.value.setText(value)
        self.hint.setText(hint)


def heading(text: str) -> QLabel:
    """The title of a page (styled by theme.STYLE_SHEET, like the web app's page header)."""
    label = QLabel(text)
    label.setObjectName("PageTitle")
    return label


def money_spin(value: float = 0.0) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(0, 1e12)
    spin.setDecimals(0)
    spin.setSingleStep(10_000)
    spin.setGroupSeparatorShown(True)
    spin.setValue(value)
    return spin


HOURS_DEFAULTS = {"p10": 1, "p90": 24, "min": 1, "mode": 4, "max": 48, "value": 8}


PERCENT_FIELDS = ("p_low", "p_high")


def percent_spin(value: float = 50.0) -> QDoubleSpinBox:
    """A percentile such as 50 or 80 (P50, P80)."""
    spin = QDoubleSpinBox()
    spin.setRange(1, 99)
    spin.setDecimals(1)
    spin.setSingleStep(5)
    spin.setPrefix("P")
    spin.setValue(value)
    return spin


def hours_spin(value: float = 0.0) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(0, 24 * 365)
    spin.setDecimals(1)
    spin.setSingleStep(1)
    spin.setSuffix(" h")
    spin.setValue(value)
    return spin


class FrequencyEditor(QWidget):
    """Events per year (Poisson) or chance per year (Bernoulli)."""
    changed = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        self.kind = QComboBox()
        self.kind.addItem("Events per year (can repeat)", "poisson")
        self.kind.addItem("Chance per year (at most once)", "bernoulli")
        self.value = QDoubleSpinBox()
        self.value.setDecimals(3)
        self.value.setRange(0, 1000)
        self.value_label = QLabel()
        form.addRow("Frequency model", self.kind)
        form.addRow(self.value_label, self.value)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.value.valueChanged.connect(self.changed)
        self._kind_changed()

    def _kind_changed(self) -> None:
        if self.kind.currentData() == "poisson":
            self.value_label.setText("Average events / year")
            self.value.setRange(0, 1000)
            self.value.setSuffix("")
        else:
            self.value_label.setText("Probability / year")
            self.value.setRange(0, 100)
            self.value.setSuffix(" %")
        self.changed.emit()

    def set_spec(self, spec: Dict[str, Any]) -> None:
        # a negative binomial is shown as its mean rate; its uncertainty (shape) is kept on save
        self._shape = spec.get("shape") if spec["type"] == "negbin" else None
        repeats = spec["type"] in ("poisson", "negbin")
        self.kind.setCurrentIndex(0 if repeats else 1)
        self.value.setValue(spec["rate"] if repeats else spec["p"] * 100)

    def spec(self) -> Dict[str, Any]:
        if self.kind.currentData() == "poisson":
            if getattr(self, "_shape", None):
                return {"type": "negbin", "rate": self.value.value(), "shape": self._shape}
            return {"type": "poisson", "rate": self.value.value()}
        return {"type": "bernoulli", "p": self.value.value() / 100}


IMPACT_FIELDS = {
    "lognorm_min_p50_p90": [("min", "Minimum", 0), ("p50", "Median (P50)", 40_000),
                            ("p90", "Downside (P90)", 100_000)],
    "lognorm_p10_p90": [("p10", "Low estimate (P10)", 50_000), ("p90", "High estimate (P90)", 1_000_000)],
    "lognorm_percentiles": [("min", "Minimum (no event costs less)", 0), ("p_low", "Lower percentile", 50),
                            ("low", "Loss at the lower percentile", 40_000), ("p_high", "Upper percentile", 80),
                            ("high", "Loss at the upper percentile", 90_000)],
    "pert": [("min", "Minimum", 10_000), ("mode", "Most likely", 100_000), ("max", "Maximum", 1_000_000)],
    "triangular": [("min", "Minimum", 10_000), ("mode", "Most likely", 100_000), ("max", "Maximum", 1_000_000)],
    "uniform": [("min", "Minimum", 10_000), ("max", "Maximum", 100_000)],
    "fixed": [("value", "Loss", 100_000)],
}
IMPACT_LABELS = {
    "lognorm_min_p50_p90": "Minimum, median and downside (lognormal)",
    "lognorm_p10_p90": "Range: low / high estimate (lognormal)",
    "lognorm_percentiles": "Two percentiles, e.g. P50 and P80 (lognormal)",
    "pert": "Three-point estimate (PERT)",
    "triangular": "Three-point estimate (triangular)",
    "uniform": "Anywhere between min and max",
    "fixed": "Fixed amount",
}


class ImpactEditor(QWidget):
    """Loss per event (or, with hours=True, outage duration): one page of fields per distribution type."""
    changed = Signal()

    def __init__(self, parent: Optional[QWidget] = None, caption: str = "Loss per event", hours: bool = False):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        top = QFormLayout()
        self.kind = QComboBox()
        for key, label in IMPACT_LABELS.items():
            self.kind.addItem(label.replace("amount", "duration") if hours else label, key)
        top.addRow(caption, self.kind)
        layout.addLayout(top)
        self.pages = QStackedWidget()
        self.fields: Dict[str, Dict[str, QDoubleSpinBox]] = {}
        for key, specs in IMPACT_FIELDS.items():
            page = QWidget()
            form = QFormLayout(page)
            form.setContentsMargins(0, 0, 0, 0)
            self.fields[key] = {}
            for name, label, default in specs:
                if name in PERCENT_FIELDS:
                    spin = percent_spin(default)
                else:
                    spin = hours_spin(HOURS_DEFAULTS.get(name, 4)) if hours else money_spin(default)
                spin.valueChanged.connect(self.changed)
                form.addRow(label, spin)
                self.fields[key][name] = spin
            self.pages.addWidget(page)
        layout.addWidget(self.pages)
        # an estimate from two percentiles shows the curve through them at once: its mean and P99
        # are what the lognormal assumes about the tail, which two points cannot confirm
        self.preview: Optional[QWidget] = None
        if not hours:
            from .charts import EventChart
            self.preview = QWidget()
            box = QVBoxLayout(self.preview)
            box.setContentsMargins(0, 4, 0, 0)
            self.chart = EventChart()
            self.figures = QLabel()
            self.figures.setWordWrap(True)
            box.addWidget(self.chart)
            box.addWidget(self.figures)
            layout.addWidget(self.preview)
            self.changed.connect(self._preview)
        self.custom: Optional[Dict[str, Any]] = None
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self._preview()

    def _kind_changed(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.changed.emit()

    def _preview(self) -> None:
        if self.preview is None:
            return
        shown = self.custom is None and self.kind.currentData() == "lognorm_percentiles"
        self.preview.setVisible(shown)
        if not shown:
            return
        from ..domain.curves import event_preview
        spec = self.spec()
        given = [(f"P{spec['p_low']:g}", spec["low"]), (f"P{spec['p_high']:g}", spec["high"])]
        try:
            figures = event_preview(spec)
        except (ValueError, ArithmeticError) as e:
            self.chart.set_preview(None)
            self.figures.setText(f"<span style='color:#b91c1c'>{html.escape(tr(str(e)))}</span>")
            return
        self.chart.set_preview(figures, given)
        self.figures.setText(
            f"Mean {compact(figures['mean'])} · P90 {compact(figures['p90'])} · P99 {compact(figures['p99'])}<br>"
            "The curve goes through the two points; the tail above them is the lognormal's assumption, which "
            "two points cannot confirm. Give the loss of one event, not of a whole year.")
    def set_spec(self, spec: Dict[str, Any]) -> None:
        key = spec.get("dist")
        if key not in IMPACT_FIELDS:  # e.g. a scipy distribution entered via the API: keep it untouched
            self.custom = dict(spec)
            self.kind.setEnabled(False)
            self.pages.setEnabled(False)
            self.kind.setToolTip(f"Custom distribution '{key}' - edit it via the API or CLI")
            return
        self.kind.setCurrentIndex(list(IMPACT_FIELDS).index(key))
        for name, spin in self.fields[key].items():
            spin.blockSignals(True)
            spin.setValue(float(spec[name]))
            spin.blockSignals(False)
        self._preview()

    def spec(self) -> Dict[str, Any]:
        if self.custom is not None:
            return dict(self.custom)
        key = self.kind.currentData()
        return {"dist": key, **{name: spin.value() for name, spin in self.fields[key].items()}}


class DependenceBox(QCheckBox):
    """
    "With dependence": whether a page takes it into account when the risks depend on each other
    (correlations, drivers that vary from year to year; see RiskService.engine_for), or adds them up
    exactly as if independent.
    It starts from the interactive calculation mode, and follows it when that is changed. A page that
    tells whether the appetite or a tolerance holds starts from the reports' mode instead (purpose
    "reports"): a verdict the board acts on should not leave out that bad years come together.
    """
    def __init__(self, svc: Any, on_change: Callable[[], Any], purpose: str = "interactive"):
        super().__init__("With dependence")
        self.svc = svc
        self.purpose = purpose
        self.setToolTip("Correlations and drivers that vary from year to year count: exactly where only "
                        "drivers make the risks depend on each other, otherwise simulated. Slower; without it "
                        "the figures treat the risks as independent.")
        self.setChecked(svc.calculation.get(purpose) == "full")
        self.toggled.connect(lambda _: on_change())

    def follow(self, full: bool) -> None:
        """The interactive mode was changed: take it over without recalculating twice."""
        if self.purpose != "interactive":
            return
        self.blockSignals(True)
        self.setChecked(full)
        self.blockSignals(False)


class PageStack(QStackedWidget):
    """The pages, as large as the one shown needs: a wide one does not make the window wide on all the others."""

    def __init__(self) -> None:
        super().__init__()
        self.currentChanged.connect(lambda _index: self.updateGeometry())

    def sizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()


# the pictures of the sidebar's groups, as lines on a 20 x 20 square
NAV_ICONS: Dict[str, List[List[tuple]]] = {
    "Status": [[(3, 17), (3, 11)], [(8, 17), (8, 4)], [(13, 17), (13, 8)], [(18, 17), (18, 2)]],
    "Risk register": [[(10, 2), (17, 5), (17, 10), (14, 15), (10, 18), (6, 15), (3, 10), (3, 5), (10, 2)]],
    "Events and data": [[(2, 11), (6, 11), (9, 4), (12, 17), (15, 11), (18, 11)]],
    "Calculations": [[(4, 2), (16, 2), (16, 18), (4, 18), (4, 2)], [(7, 6), (13, 6)], [(7, 11), (8, 11)],
                     [(12, 11), (13, 11)], [(7, 15), (8, 15)], [(12, 15), (13, 15)]],
    "Reporting": [[(4, 2), (12, 2), (16, 6), (16, 18), (4, 18), (4, 2)], [(7, 10), (13, 10)], [(7, 14), (13, 14)]],
    "Setup": [[(2, 6), (18, 6)], [(2, 14), (18, 14)], [(7, 3), (7, 9)], [(13, 11), (13, 17)]]}


class NavTree(QTreeWidget):
    """
    The sidebar: the pages in groups that fold open and shut with a click, and in a group its pages and perhaps some
    submenus, given as (title, pages) among them. One group is open at a time, so that the list stays short.

    A page is still addressed by its row: its place in the flat list of pages, group after group,
    so ``setCurrentRow`` and ``currentRowChanged`` work as they did on the plain list."""

    currentRowChanged = Signal(int)

    def __init__(self, groups: Sequence, open_groups: Iterable[str],
                 on_toggle: Optional[Callable[[List[str]], None]] = None) -> None:
        super().__init__()
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(16)  # the pages a little in from their group
        self.setExpandsOnDoubleClick(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.NoFocus)
        self.on_toggle = on_toggle
        self._rows: List[QTreeWidgetItem] = []
        self._heads: List[QTreeWidgetItem] = []
        self._subs: List[QTreeWidgetItem] = []
        self._places: List[tuple] = []           # the menu as it is with every page: (parent, its items)
        self._usual: Optional[set] = None        # the pages shown when not all are
        self._found: Optional[str] = None        # what is searched for
        self._before: List[str] = []             # the groups open before the search

        def fold(title: str) -> QTreeWidgetItem:
            head = QTreeWidgetItem([title])
            head.setFlags(Qt.ItemIsEnabled)          # opens and shuts; never the current page
            head.setData(0, Qt.UserRole, title)      # its English name, whatever the language shown
            head.setSizeHint(0, NAV_GROUP)
            return head
        for title, pages in groups:
            head = fold(title)
            font = head.font(0)
            font.setBold(True)
            head.setFont(0, font)
            head.setIcon(0, _nav_icon(title))
            self.addTopLevelItem(head)
            self._heads.append(head)
            items = []
            for page in pages:
                if isinstance(page, tuple):
                    sub = fold(page[0])
                    self._subs.append(sub)
                    inside = [self._page(name) for name in page[1]]
                    self._places.append((sub, inside))
                    items.append(sub)
                else:
                    items.append(self._page(page))
            self._places.insert(0, (head, items))    # a group before what is in it
        self._arrange()
        self._open(open_groups)
        self.itemClicked.connect(self._clicked)
        self.currentItemChanged.connect(self._changed)

    def _page(self, name: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([name])
        item.setSizeHint(0, NAV_ROW)
        self._rows.append(item)
        return item

    def _arrange(self) -> None:
        """Every page in its place, or, when only a few are shown, straight under their group without the submenus."""
        here = self.currentItem()
        self.blockSignals(True)
        for parent in [*self._subs, *self._heads]:
            parent.takeChildren()
        for parent, items in self._places:
            parent.addChildren(items)
        if self._usual is not None and self._found is None:
            for sub in self._subs:
                sub.parent().addChildren(sub.takeChildren())
        if here is not None:
            self.setCurrentItem(here)
        self.blockSignals(False)

    def _open(self, titles: Iterable[str]) -> None:
        wanted = set(titles)
        for head in [*self._heads, *self._subs]:
            head.setExpanded(head.data(0, Qt.UserRole) in wanted)

    def count(self) -> int:
        return len(self._rows)

    def currentRow(self) -> int:
        item = self.currentItem()
        return self._rows.index(item) if item in self._rows else -1

    def show_only(self, rows: Optional[Iterable[int]], open_groups: Iterable[str] = ()) -> None:
        """
        Only these pages, all in open groups; None: every page, with these groups open. The page one is on stays, and
        one that is opened from elsewhere comes back (setCurrentRow).
        """
        self._usual = None if rows is None else set(rows)
        here = self.currentRow()
        self._arrange()
        for row, item in enumerate(self._rows):
            item.setHidden(self._usual is not None and row not in self._usual and row != here)
        self._hide_empty()
        if self._usual is None:
            self._open(open_groups)
            self._open_to(self.currentItem())
        else:
            self._open(head.data(0, Qt.UserRole) for head in self._heads)

    def _hide_empty(self) -> None:
        for head in [*self._subs, *self._heads]:
            head.setHidden(all(head.child(i).isHidden() for i in range(head.childCount())))

    def find(self, text: str) -> None:
        """Only the pages with the text in their name, from every group; nothing to look for: as it was."""
        text = text.strip().lower()
        if not text:
            if self._found is not None:
                self._found = None
                usual = self._usual
                self.show_only(usual, self._before)
            return
        if self._found is None:
            self._before = self.open_groups()
            self._found = text
            self._arrange()
        self._found = text
        for item in self._rows:
            item.setHidden(text not in item.text(0).lower())
        self._hide_empty()
        for head in [*self._heads, *self._subs]:
            head.setExpanded(True)

    def first_found(self) -> int:
        """The row of the first page a search shows, or -1."""
        return next((i for i, item in enumerate(self._rows) if not item.isHidden()), -1)

    def setCurrentRow(self, row: int) -> None:
        item = self._rows[row]
        item.setHidden(False)
        parent = item.parent()
        while parent is not None:
            parent.setHidden(False)
            parent = parent.parent()
        self._open_to(item)          # a page is never hidden in a shut group
        self.setCurrentItem(item)

    def _open_to(self, item: Optional[QTreeWidgetItem]) -> None:
        """The groups an item is in, open; with every page shown the other groups shut."""
        above = []
        while item is not None and item.parent() is not None:
            item = item.parent()
            above.append(item)
        for head in above:
            head.setExpanded(True)
        if above and self._usual is None and self._found is None:
            for head in self._heads:
                head.setExpanded(head is above[-1])

    def open_groups(self) -> List[str]:
        """The open groups and submenus by their English names, so the choice survives a change of language."""
        return [head.data(0, Qt.UserRole) for head in [*self._heads, *self._subs] if head.isExpanded()]

    def _clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        if item in self._heads or item in self._subs:
            opens = not item.isExpanded()
            item.setExpanded(opens)
            if self._usual is None and self._found is None:     # with few pages it is not the lasting choice
                if opens and item in self._heads:
                    for head in self._heads:
                        head.setExpanded(head is item)
                if self.on_toggle is not None:
                    self.on_toggle(self.open_groups())

    def _changed(self, current: Optional[QTreeWidgetItem], _previous: Any) -> None:
        if current in self._rows:
            self.currentRowChanged.emit(self._rows.index(current))

    def drawBranches(self, painter: Any, rect: Any, index: Any) -> None:
        """Nothing before the names: the selected page would otherwise be marked there too."""

    def drawRow(self, painter: Any, option: Any, index: Any) -> None:
        """A group and a submenu have an arrow at the right: down when open."""
        super().drawRow(painter, option, index)
        item = self.itemFromIndex(index)
        if item not in self._heads and item not in self._subs:
            return
        x, y = self.viewport().width() - 22, option.rect.center().y() + 0.5
        points = [(-4, -2), (0, 2), (4, -2)] if item.isExpanded() else [(-2, -4), (2, 0), (-2, 4)]
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(SIDEBAR_MUTED), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline(QPolygonF([QPointF(x + a, y + b) for a, b in points]))
        painter.restore()


def _nav_icon(group: str) -> QIcon:
    pix = QPixmap(40, 40)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(2, 2)
    painter.setPen(QPen(QColor(SIDEBAR_TEXT), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    for line in NAV_ICONS.get(group, []):
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in line]))
    painter.end()
    return QIcon(pix)
