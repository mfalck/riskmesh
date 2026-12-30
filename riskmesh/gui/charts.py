"""
Charts for the desktop application, drawn with QPainter: the loss curve of a risk (cumulative
distribution of the annual loss with the density of one event's loss), the chances of 0, 1, 2 ...
events, the quantitative heat map, a treemap of where the expected loss comes from, the curve of
a sum of risks with its fitted lognormal and gamma, and simple bars.

Everything they show is calculated elsewhere (domain/curves.py, domain/heatmap.py); these only draw.
"""
import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme
from .i18n import tr

DARK = QColor(theme.NAVY)       # cumulative curves
LIGHT = QColor(theme.ACCENT)     # densities
GRID = QColor(theme.BORDER)
AXIS = QColor(theme.MUTED)
TEXT = QColor(theme.TEXT)
ORANGE = QColor(theme.SERIES[3])
GREEN = QColor("#16a34a")
RED = QColor(theme.DANGER)
Z90 = 1.645  # a 90% interval is this many standard errors either side
# categorical series: the same order as the web app's charts
PALETTE = list(theme.SERIES)


def short(value: float) -> str:
    """1.2k, 3.4M ... for axis labels."""
    v = abs(value)
    for limit, suffix in ((1e9, "bn"), (1e6, "M"), (1e3, "k")):
        if v >= limit:
            text = f"{value / limit:.3g}"
            return text + suffix
    return f"{value:.3g}"


def nice_ticks(lo: float, hi: float, count: int = 5) -> List[float]:
    """Round numbers between lo and hi for a linear axis."""
    if hi <= lo:
        return [lo]
    raw = (hi - lo) / count
    mag = 10 ** math.floor(math.log10(raw))
    step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw), default=raw)
    start = math.ceil(lo / step) * step
    out, v = [], start
    while v <= hi + step * 1e-9:
        out.append(round(v, 10))
        v += step
    return out


class Axis:
    """Maps values to pixels on a linear or log scale."""

    def __init__(self, lo: float, hi: float, a: float, b: float, log: bool = False):
        self.log = log
        if log:
            lo, hi = math.log10(max(lo, 1e-300)), math.log10(max(hi, 1e-300))
        if hi <= lo:
            hi = lo + 1
        self.lo, self.hi, self.a, self.b = lo, hi, a, b

    def __call__(self, value: float) -> float:
        v = math.log10(max(value, 1e-300)) if self.log else value
        return self.a + (v - self.lo) / (self.hi - self.lo) * (self.b - self.a)

    def ticks(self) -> List[float]:
        if self.log:
            return [10.0 ** k for k in range(math.ceil(self.lo - 1e-9), math.floor(self.hi + 1e-9) + 1)]
        return nice_ticks(self.lo, self.hi)


class ChartBase(QWidget):
    """A white chart with a title, a plot area and helpers to draw axes."""
    MARGINS = (64, 34, 64, 48)  # left, top, right, bottom

    def __init__(self, title: str = "", parent: Optional[QWidget] = None, height: int = 300):
        super().__init__(parent)
        self.title = title
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.message = "No data"

    def plot_rect(self) -> QRectF:
        left, top, right, bottom = self.MARGINS
        return QRectF(left, top, max(self.width() - left - right, 10), max(self.height() - top - bottom, 10))

    def begin(self) -> QPainter:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # a white card on the page background, like the web app's chart cards
        p.fillRect(self.rect(), self.palette().window())
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.setBrush(QColor(theme.SURFACE))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        p.setBrush(Qt.NoBrush)
        font = QFont(self.font())
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        p.setPen(QColor(theme.INK))
        p.drawText(QRectF(12, 7, self.width() - 24, 22), Qt.AlignLeft | Qt.AlignVCenter, tr(self.title))
        p.setFont(self.font())
        return p

    def empty(self, p: QPainter) -> None:
        p.setPen(AXIS)
        p.drawText(self.plot_rect(), Qt.AlignCenter, tr(self.message))

    def draw_x_axis(self, p: QPainter, axis: Axis, label: str, fmt: Callable[[float], str] = short) -> None:
        r = self.plot_rect()
        for t in axis.ticks():
            x = axis(t)
            if r.left() - 0.5 <= x <= r.right() + 0.5:
                p.setPen(QPen(GRID, 1))
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                p.setPen(AXIS)
                p.drawText(QRectF(x - 40, r.bottom() + 4, 80, 16), Qt.AlignHCenter, fmt(t))
        p.setPen(QPen(AXIS, 1))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        p.drawText(QRectF(r.left(), r.bottom() + 22, r.width(), 18), Qt.AlignHCenter, tr(label))

    def draw_y_axis(self, p: QPainter, axis: Axis, label: str, right: bool = False,
                    fmt: Callable[[float], str] = short, grid: bool = True, colour: QColor = AXIS) -> None:
        r = self.plot_rect()
        for t in axis.ticks():
            y = axis(t)
            if r.top() - 0.5 <= y <= r.bottom() + 0.5:
                if grid:
                    p.setPen(QPen(GRID, 1))
                    p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
                p.setPen(colour)
                box = QRectF(r.right() + 4, y - 8, 56, 16) if right else QRectF(0, y - 8, r.left() - 6, 16)
                p.drawText(box, (Qt.AlignLeft if right else Qt.AlignRight) | Qt.AlignVCenter, fmt(t))
        p.setPen(QPen(colour, 1))
        x = r.right() if right else r.left()
        p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
        p.save()
        p.translate(self.width() - 8 if right else 12, r.center().y())
        p.rotate(90 if right else -90)
        p.drawText(QRectF(-r.height() / 2, -8, r.height(), 16), Qt.AlignHCenter, tr(label))
        p.restore()

    def legend(self, p: QPainter, items: Sequence[Tuple[str, QColor, bool]]) -> None:
        """(label, colour, dashed) in the top right corner of the plot."""
        r = self.plot_rect()
        fm = QFontMetrics(p.font())
        items = [(tr(label), colour, dashed) for label, colour, dashed in items]
        width = max(fm.horizontalAdvance(label) for label, _, _ in items) + 34
        box = QRectF(r.right() - width - 6, r.top() + 6, width, 18 * len(items) + 6)
        p.setPen(QPen(GRID))
        p.setBrush(QColor(255, 255, 255, 220))
        p.drawRect(box)
        for i, (label, colour, dashed) in enumerate(items):
            y = box.top() + 12 + 18 * i
            p.setPen(QPen(colour, 2, Qt.DashLine if dashed else Qt.SolidLine))
            p.drawLine(QPointF(box.left() + 6, y), QPointF(box.left() + 24, y))
            p.setPen(TEXT)
            p.drawText(QRectF(box.left() + 28, y - 8, width, 16), Qt.AlignVCenter, label)
        p.setBrush(Qt.NoBrush)

    @staticmethod
    def line(p: QPainter, xs: Sequence[float], ys: Sequence[float], x: Axis, y: Axis, pen: QPen) -> None:
        path = QPainterPath()
        for i, (a, b) in enumerate(zip(xs, ys)):
            point = QPointF(x(a), y(b))
            if i == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        p.setPen(pen)
        p.drawPath(path)

    def picture(self) -> QImage:
        """The chart as an image (for tests and saving)."""
        image = QImage(self.size(), QImage.Format_ARGB32)
        image.fill(QColor("white"))
        self.render(image)
        return image


class LossCurveChart(ChartBase):
    """
    The annual loss of a risk: its cumulative distribution (dark, left axis), which starts at the
    chance of no event, and the density of the loss of one event (light, right axis), with the
    expected annual loss, VaR and CVaR at 10% written below.
    """
    MARGINS = (64, 34, 70, 70)

    def __init__(self, title: str = "Loss curve and the loss of one event", parent: Optional[QWidget] = None):
        super().__init__(title, parent, height=320)
        self.curves: Optional[Dict[str, Any]] = None
        self.fits = False

    def set_curves(self, curves: Optional[Dict[str, Any]], fits: bool = False) -> None:
        """risk_curves() or, with fits=True, sum_curves() of domain/curves.py."""
        self.curves, self.fits = curves, fits
        self.update()

    def paintEvent(self, event) -> None:
        p = self.begin()
        c = self.curves
        if not c or len(c.get("x", [])) < 2:
            self.empty(p)
            p.end()
            return
        r = self.plot_rect()
        xs = c["x"]
        x = Axis(xs[0], xs[-1], r.left(), r.right())
        y = Axis(0, 1, r.bottom(), r.top())
        density = c.get("pdf") if self.fits else c.get("event_pdf")
        top = max(density or [0]) or 1.0
        y2 = Axis(0, top * 1.1, r.bottom(), r.top())
        self.draw_x_axis(p, x, "Annual loss" if self.fits else "Annual loss / loss of one event")
        self.draw_y_axis(p, y, "Cumulative probability", fmt=lambda v: f"{v:.1f}", colour=DARK)
        self.draw_y_axis(p, y2, "Density", right=True, fmt=lambda v: "", grid=False, colour=LIGHT)
        if density:
            self.line(p, xs, density, x, y2, QPen(LIGHT, 2.2))
        self.line(p, xs, c["cdf"], x, y, QPen(DARK, 2.6))
        items = [("Cumulative (annual loss)", DARK, False),
                 ("Density of the annual loss, given a loss" if self.fits else "Density, loss of one event",
                  LIGHT, False)]
        if self.fits and c.get("lognormal_cdf"):
            self.line(p, xs, c["lognormal_cdf"], x, y, QPen(ORANGE, 1.6, Qt.DashLine))
            self.line(p, xs, c["gamma_cdf"], x, y, QPen(GREEN, 1.6, Qt.DashLine))
            items += [("Lognormal, same mean and variance", ORANGE, True),
                      ("Gamma, same mean and variance", GREEN, True)]
        # the expected loss and the VaR at 10% as markers on the x axis
        for value, colour, label in ((c["expected_annual_loss"], RED, "Expected"), (c["var_10"], DARK, "VaR 10%")):
            if xs[0] <= value <= xs[-1]:
                p.setPen(QPen(colour, 1, Qt.DotLine))
                p.drawLine(QPointF(x(value), r.top()), QPointF(x(value), r.bottom()))
                p.setPen(colour)
                p.drawText(QRectF(x(value) + 3, r.top() + 2, 80, 14), Qt.AlignLeft, tr(label))
        self.legend(p, items)
        p.setPen(TEXT)
        text = (f"Expected annual loss: {short(c['expected_annual_loss'])}     Value at Risk at 10%: "
                f"{short(c['var_10'])}     Conditional Value at Risk at 10%: {short(c['cvar_10'])}     "
                f"No loss in {c['p_no_loss']:.0%} of years")
        p.drawText(QRectF(0, self.height() - 22, self.width(), 18), Qt.AlignHCenter, tr(text))
        p.end()


class EventChart(ChartBase):
    """
    The loss of one event as an estimate gives it (curves.event_preview): its density, with the
    mean, the percentiles that were given and P99 marked, so the tail it assumes can be seen.
    """
    MARGINS = (56, 16, 40, 24)

    def __init__(self, title: str = "", parent: Optional[QWidget] = None):
        super().__init__(title, parent, height=170)
        self.preview: Optional[Dict[str, Any]] = None
        self.given: Sequence[Tuple[str, float]] = ()

    def set_preview(self, preview: Optional[Dict[str, Any]], given: Sequence[Tuple[str, float]] = ()) -> None:
        """given: the (label, amount) points the estimate was made from, e.g. [("P50", 40000)]."""
        self.preview, self.given = preview, given
        self.update()

    def paintEvent(self, event) -> None:
        p = self.begin()
        c = self.preview
        if not c or len(c.get("x", [])) < 2:
            self.empty(p)
            p.end()
            return
        r = self.plot_rect()
        xs = c["x"]
        x = Axis(xs[0], xs[-1], r.left(), r.right())
        y = Axis(0, (max(c["pdf"]) or 1.0) * 1.1, r.bottom(), r.top())
        self.draw_x_axis(p, x, "Loss of one event")
        self.line(p, xs, c["pdf"], x, y, QPen(LIGHT, 2.2))
        marks = [*((label, value, DARK) for label, value in self.given), ("Mean", c["mean"], RED),
                 ("P99", c["p99"], ORANGE)]
        for i, (label, value, colour) in enumerate(marks):
            if xs[0] <= value <= xs[-1]:
                p.setPen(QPen(colour, 1, Qt.DotLine))
                p.drawLine(QPointF(x(value), r.top()), QPointF(x(value), r.bottom()))
                p.setPen(colour)
                p.drawText(QRectF(x(value) + 3, r.top() + 2 + 13 * (i % 3), 80, 14), Qt.AlignLeft, tr(label))
        p.end()


class BarChart(ChartBase):
    """Bars with a label under each: e.g. the chance of 0, 1, 2 ... events, or of each level of a scale."""
    MARGINS = (56, 34, 20, 48)

    def __init__(self, title: str = "", x_label: str = "", y_label: str = "Probability",
                 parent: Optional[QWidget] = None, percent: bool = True):
        super().__init__(title, parent, height=220)
        self.labels: List[str] = []
        self.values: List[float] = []
        self.x_label, self.y_label, self.percent = x_label, y_label, percent

    def set_bars(self, labels: Sequence[str], values: Sequence[float]) -> None:
        self.labels, self.values = list(labels), [float(v) for v in values]
        self.update()

    def paintEvent(self, event) -> None:
        p = self.begin()
        if not self.values:
            self.empty(p)
            p.end()
            return
        r = self.plot_rect()
        top = max(self.values) or 1.0
        y = Axis(0, top * 1.1, r.bottom(), r.top())
        self.draw_y_axis(p, y, self.y_label, fmt=(lambda v: f"{v:.0%}") if self.percent else short)
        n = len(self.values)
        slot = r.width() / n
        p.setPen(Qt.NoPen)
        for i, v in enumerate(self.values):
            bar = QRectF(r.left() + i * slot + slot * 0.15, y(v), slot * 0.7, r.bottom() - y(v))
            p.setBrush(DARK)
            p.drawRect(bar)
        p.setPen(AXIS)
        step = max(1, math.ceil(n / 20))
        for i, label in enumerate(self.labels):
            if i % step == 0:
                p.drawText(QRectF(r.left() + i * slot - 20, r.bottom() + 4, slot + 40, 16), Qt.AlignHCenter, label)
        p.drawLine(r.bottomLeft(), r.bottomRight())
        p.drawText(QRectF(r.left(), r.bottom() + 22, r.width(), 18), Qt.AlignHCenter, tr(self.x_label))
        p.end()


class TornadoChart(ChartBase):
    """
    One bar per input, from the figure with the input moved down to the figure with it moved up, around
    the base figure (a vertical line). The widest bar first.
    """
    MARGINS = (220, 34, 24, 48)

    def __init__(self, title: str = "", parent: Optional[QWidget] = None):
        super().__init__(title, parent, height=260)
        self.rows: List[Tuple[str, float, float]] = []
        self.base = 0.0
        self.x_label = ""

    def set_rows(self, rows: Sequence[Tuple[str, float, float]], base: float, x_label: str = "") -> None:
        """rows: (label, figure with the input down, figure with it up)."""
        self.rows, self.base, self.x_label = list(rows), float(base), x_label
        self.update()

    def paintEvent(self, event) -> None:
        p = self.begin()
        if not self.rows:
            self.empty(p)
            p.end()
            return
        r = self.plot_rect()
        lo = min([self.base] + [min(a, b) for _, a, b in self.rows])
        hi = max([self.base] + [max(a, b) for _, a, b in self.rows])
        pad = (hi - lo) * 0.05 or abs(self.base) * 0.05 or 1.0
        x = Axis(lo - pad, hi + pad, r.left(), r.right())
        self.draw_x_axis(p, x, self.x_label)
        slot = r.height() / len(self.rows)
        for i, (label, down, up) in enumerate(self.rows):
            top = r.top() + i * slot + slot * 0.18
            height = slot * 0.64
            for value, colour in ((down, GREEN), (up, RED)):
                a, b = sorted((x(self.base), x(value)))
                p.setPen(Qt.NoPen)
                p.setBrush(colour)
                p.drawRect(QRectF(a, top, max(b - a, 1.0), height))
            p.setPen(TEXT)
            p.drawText(QRectF(4, top - 4, r.left() - 10, height + 8), Qt.AlignRight | Qt.AlignVCenter,
                       QFontMetrics(self.font()).elidedText(label, Qt.ElideRight, int(r.left() - 14)))
        p.setPen(QPen(DARK, 1.5))
        p.drawLine(QPointF(x(self.base), r.top()), QPointF(x(self.base), r.bottom()))
        p.end()


class HeatMapChart(ChartBase):
    """
    The quantitative heat map: each risk by its mean loss per event (x) and expected events a year (y),
    both on log scales, over a background that goes from green to red with the expected annual loss.
    The diagonals are the lines of equal expected annual loss; an optional appetite line is drawn
    in black. Clicking a risk emits its id.

    The tail version puts each risk's contribution to the total's CVaR on the y axis and its events a
    year on the x axis: the risks that make the bad years are at the top, frequent or rare.
    """
    MARGINS = (70, 34, 24, 52)
    LABELS = 12
    risk_clicked = Signal(str)

    def __init__(self, title: str = "Quantitative heat map", parent: Optional[QWidget] = None):
        super().__init__(title, parent, height=460)
        self.points: List[Dict[str, Any]] = []
        self.appetite: Optional[float] = None
        self.selected: Optional[str] = None
        self.tail = False
        self.keys = ("mean_event_loss", "events_per_year")
        self._hits: List[Tuple[QRectF, str]] = []
        self.setMouseTracking(True)

    def set_points(self, points: Sequence[Dict[str, Any]], appetite: Optional[float] = None,
                   tail: bool = False) -> None:
        """
        Points with id, name, events_per_year, mean_event_loss, expected_annual_loss (and with
        tail=True tail_contribution, which is then on the y axis against events a year).
        """
        self.tail = tail
        self.keys = ("events_per_year", "tail_contribution") if tail else ("mean_event_loss", "events_per_year")
        self.points = [q for q in points if all((q.get(k) or 0) > 0 for k in self.keys)]
        self.appetite = appetite
        self.update()

    def ranges(self) -> Tuple[Tuple[float, float], Tuple[float, float]]:
        xs = [q[self.keys[0]] for q in self.points]
        ys = [q[self.keys[1]] for q in self.points]

        def decades(vs: List[float]) -> Tuple[float, float]:
            lo, hi = 10.0 ** math.floor(math.log10(min(vs))), 10.0 ** math.ceil(math.log10(max(vs)))
            return (lo, hi * 10) if hi <= lo else (lo, hi)
        return decades(xs), decades(ys)

    def paintEvent(self, event) -> None:
        p = self.begin()
        if not self.points:
            self.empty(p)
            p.end()
            return
        r = self.plot_rect()
        (x0, x1), (y0, y1) = self.ranges()
        x = Axis(x0, x1, r.left(), r.right(), log=True)
        y = Axis(y0, y1, r.bottom(), r.top(), log=True)
        # the background: green where little is lost a year, red where much is (it follows the diagonals)
        gradient = QLinearGradient(r.bottomLeft(), r.topLeft() if self.tail else r.topRight())
        gradient.setColorAt(0.0, QColor("#86efac"))
        gradient.setColorAt(0.5, QColor("#fde68a"))
        gradient.setColorAt(1.0, QColor("#fca5a5"))
        p.fillRect(r, QBrush(gradient))
        if self.tail:
            self.draw_x_axis(p, x, "Events a year", fmt=lambda v: f"{v:g}")
            self.draw_y_axis(p, y, "Contribution to CVaR")
        else:
            self.draw_x_axis(p, x, "Mean loss of one event")
            self.draw_y_axis(p, y, "Events a year", fmt=lambda v: f"{v:g}")
        p.save()
        p.setClipRect(r)
        low, high = math.floor(math.log10(x0 * y0)), math.ceil(math.log10(x1 * y1))
        for k in range(low, high + 1) if not self.tail else ():
            value = 10.0 ** k
            p.setPen(QPen(QColor(30, 58, 138, 140), 1, Qt.DashLine))
            p.drawLine(QPointF(x(value / y0), y(y0)), QPointF(x(value / y1), y(y1)))
            lx = min(max(value / y1, x0), x1)
            ly = value / lx
            if y0 <= ly <= y1:
                p.setPen(QColor(30, 58, 138))
                p.drawText(QPointF(x(lx) + 4, y(ly) + 12), tr(short(value) + "/yr"))
        if self.appetite and not self.tail:
            p.setPen(QPen(QColor("black"), 2.4))
            p.drawLine(QPointF(x(self.appetite / y0), y(y0)), QPointF(x(self.appetite / y1), y(y1)))
        if self.tail:  # simulated contributions: their 90% interval
            p.setPen(QPen(QColor(17, 24, 39, 170), 1.5))
            for q in self.points:
                se = q.get("tail_std_error")
                if se:
                    c, cx = q["tail_contribution"], x(q["events_per_year"])
                    top, bottom = y(min(c + Z90 * se, y1)), y(max(c - Z90 * se, y0))
                    p.drawLine(QPointF(cx, top), QPointF(cx, bottom))
                    for end in (top, bottom):
                        p.drawLine(QPointF(cx - 4, end), QPointF(cx + 4, end))
        p.restore()
        self._hits = []
        # names only on the largest risks (and the selected one): the rest are in the tooltips
        size = "tail_contribution" if self.tail else "expected_annual_loss"
        named = {q["id"] for q in sorted(self.points, key=lambda q: -q[size])[:self.LABELS]}
        for q in self.points:
            cx, cy = x(q[self.keys[0]]), y(q[self.keys[1]])
            radius = 7 if q["id"] != self.selected else 10
            p.setPen(QPen(QColor("white"), 2))
            if q.get("kind") == "unit":  # an organisation: its risks together
                p.setBrush(ORANGE)
                p.drawRect(QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius))
            else:
                p.setBrush(QColor(PALETTE[0]) if q["id"] != self.selected else QColor("black"))
                p.drawEllipse(QPointF(cx, cy), radius, radius)
            self._hits.append((QRectF(cx - 10, cy - 10, 20, 20), q["id"]))
        self._draw_labels(p, x, y, named)
        p.setBrush(Qt.NoBrush)
        if not self.tail:
            self.legend(p, [("Equal expected annual loss", QColor(30, 58, 138), True)]
                        + ([("Appetite", QColor("black"), False)] if self.appetite else []))
        p.end()


    def _draw_labels(self, p: QPainter, x: Callable[[float], float], y: Callable[[float], float],
                     named: set) -> None:
        """Names right of their point, or left if that is taken by a name or a point; a name that
        fits nowhere is left out (it is in the tooltip).

        The selected risk and organisations go first, then the largest risks."""
        fm = p.fontMetrics()
        r = self.plot_rect()
        placed: List[QRectF] = []
        dots = [QRectF(x(q[self.keys[0]]) - 7, y(q[self.keys[1]]) - 7, 14, 14) for q in self.points]
        order = sorted(
            (q for q in self.points if q["id"] in named or q["id"] == self.selected or q.get("kind") == "unit"),
            key=lambda q: (q["id"] != self.selected, q.get("kind") != "unit"))
        p.setPen(TEXT)
        for q in order:
            text = str(q.get("name") or "")[:28]
            cx, cy = x(q[self.keys[0]]), y(q[self.keys[1]])
            radius = 10 if q["id"] == self.selected else 7
            w, h = fm.horizontalAdvance(text), fm.height()
            for left in (cx + radius + 3, cx - radius - 3 - w):
                box = QRectF(left, cy - h / 2, w, h)
                if r.contains(box) and not any(box.intersects(o) for o in placed + dots):
                    placed.append(box)
                    p.drawText(box, Qt.AlignLeft | Qt.AlignVCenter, text)
                    break
    def mousePressEvent(self, event) -> None:
        for box, rid in self._hits:
            if box.contains(event.position()):
                self.selected = rid
                self.update()
                self.risk_clicked.emit(rid)
                return

    def mouseMoveEvent(self, event) -> None:
        for box, rid in self._hits:
            if box.contains(event.position()):
                q = next(q for q in self.points if q["id"] == rid)
                self.setToolTip(f"{q.get('name')}\n{q['events_per_year']:.3g} events a year\n"
                                f"{short(q['mean_event_loss'])} per event (mean)\n"
                                f"{short(q['expected_annual_loss'])} a year"
                                + (f"\n{short(q['tail_contribution'])} of the CVaR" if self.tail else "")
                                + (f" +/- {short(Z90 * q['tail_std_error'])} (90%)"
                                   if self.tail and q.get("tail_std_error") else ""))
                return
        self.setToolTip("")


def _worst(row: List[float], side: float) -> float:
    """The worst aspect ratio of a row of areas laid along a side (squarified treemap)."""
    s = sum(row)
    if s <= 0 or side <= 0:
        return float("inf")
    return max(max(side * side * a / (s * s), s * s / (side * side * a)) for a in row if a > 0)


def squarify(values: Sequence[float], rect: QRectF) -> List[QRectF]:
    """Rectangles with areas in proportion to the values (squarified treemap), in the given order."""
    total = sum(values)
    if total <= 0 or not values:
        return [QRectF() for _ in values]
    scale = rect.width() * rect.height() / total
    areas = [v * scale for v in values]
    out: List[QRectF] = []
    r = QRectF(rect)
    i = 0
    while i < len(areas):
        side = min(r.width(), r.height())
        row = [areas[i]]
        i += 1
        while i < len(areas) and _worst(row + [areas[i]], side) <= _worst(row, side):
            row.append(areas[i])
            i += 1
        s = sum(row)
        if r.width() >= r.height():
            w = s / r.height() if r.height() else 0
            yy = r.top()
            for a in row:
                h = a / w if w else 0
                out.append(QRectF(r.left(), yy, w, h))
                yy += h
            r = QRectF(r.left() + w, r.top(), r.width() - w, r.height())
        else:
            h = s / r.width() if r.width() else 0
            xx = r.left()
            for a in row:
                w = a / h if h else 0
                out.append(QRectF(xx, r.top(), w, h))
                xx += w
            r = QRectF(r.left(), r.top() + h, r.width(), r.height() - h)
    return out


class TreemapChart(ChartBase):
    """Where the expected annual loss comes from: a rectangle per part, its area in proportion. Click to open."""
    MARGINS = (8, 34, 8, 8)
    item_clicked = Signal(str)

    def __init__(self, title: str = "Expected annual loss by part", parent: Optional[QWidget] = None):
        super().__init__(title, parent, height=300)
        self.items: List[Tuple[str, str, float]] = []
        self._boxes: List[Tuple[QRectF, str]] = []

    def set_items(self, items: Sequence[Tuple[str, str, float]]) -> None:
        """(id, label, value), largest first."""
        self.items = sorted([i for i in items if i[2] > 0], key=lambda i: -i[2])
        self.update()

    def paintEvent(self, event) -> None:
        p = self.begin()
        if not self.items:
            self.empty(p)
            p.end()
            return
        total = sum(v for _, _, v in self.items)
        boxes = squarify([v for _, _, v in self.items], self.plot_rect())
        self._boxes = []
        for k, ((iid, label, value), box) in enumerate(zip(self.items, boxes)):
            p.setPen(QPen(QColor("white"), 2))
            p.setBrush(QColor(PALETTE[k % len(PALETTE)]))
            p.drawRect(box)
            p.setPen(QColor("white"))
            text = f"{label}\n{short(value)} ({value / total:.0%})"
            if box.width() > 50 and box.height() > 30:
                p.drawText(box.adjusted(4, 4, -4, -4), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, text)
            self._boxes.append((box, iid))
        p.setBrush(Qt.NoBrush)
        p.end()

    def mousePressEvent(self, event) -> None:
        for box, iid in self._boxes:
            if box.contains(event.position()):
                self.item_clicked.emit(iid)
                return
