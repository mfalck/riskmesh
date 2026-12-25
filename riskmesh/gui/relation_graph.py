"""
A drawing of what an item is linked to: the item in the middle, what stands behind it to the left and what it
touches to the right, one column per step. It draws the result of `RiskService.dependencies` as it is, one
shortest way to each item, so it shows nothing the lists do not; it only reads, and no figure depends on it.
"""

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
)

from . import theme
from .i18n import tr

WIDTH, HEIGHT = 190.0, 46.0         # one item
COLUMN, ROW = 300.0, 66.0           # the distance between columns (steps) and between items in a column
FAILED = ("TEST_FAILED", "SERIOUS_FINDING", "REPORT_OPINION")

Key = Tuple[str, str]               # (side, id): an item may stand both behind and ahead of the chosen one


def _fitted(text: QGraphicsSimpleTextItem, full: str) -> None:
    """The text, shortened with … to fit inside an item."""
    text.setText(QFontMetricsF(text.font()).elidedText(full, Qt.TextElideMode.ElideRight, WIDTH - 14))


class RelationNode(QGraphicsRectItem):
    """One item: its name, and its kind beneath. Double-click to follow it."""

    def __init__(self, item_id: str, name: str, kind: str, colour: str, fill: str, dashed: bool, tip: str):
        super().__init__(-WIDTH / 2, -HEIGHT / 2, WIDTH, HEIGHT)
        self.item_id = item_id
        self.name = name
        pen = QPen(QColor(colour), 1.6)
        if dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
        self.setPen(pen)
        self.setBrush(QBrush(QColor(fill)))
        self.setToolTip(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(2)
        title = QGraphicsSimpleTextItem(self)
        bold = QFont(title.font())
        bold.setBold(True)
        title.setFont(bold)
        _fitted(title, name)
        title.setBrush(QBrush(QColor(theme.TEXT)))
        sub = QGraphicsSimpleTextItem(self)
        _fitted(sub, kind)
        sub.setBrush(QBrush(QColor(theme.MUTED)))
        for text, y in ((title, -HEIGHT / 2 + 5), (sub, 2)):
            text.setPos(-text.boundingRect().width() / 2, y)


class RelationView(QGraphicsView):
    """The drawing. `followed` gives the id of an item that was double-clicked."""

    followed = Signal(str)

    def __init__(self, kinds: Dict[str, str], attention: Dict[str, str], parent: Any = None):
        super().__init__(parent)
        self.kinds = kinds                # kind -> the English text, as on the page
        self.attention = attention        # code -> the English text
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QBrush(QColor(theme.SURFACE_MUTED)))
        self.nodes: Dict[Key, RelationNode] = {}
        self.edges: List[Tuple[str, str, str]] = []     # (from id, to id, words), in the links' direction
        self.zoomed = False

    # -- drawing -----------------------------------------------------------------------------------

    def clear(self) -> None:
        self.scene().clear()
        self.nodes, self.edges = {}, []

    def draw(self, found: Optional[Dict[str, Any]]) -> None:
        """Draws the answer of `dependencies(item_id)`, or nothing."""
        self.clear()
        if not found:
            return
        item = found["item"]
        centre: Key = ("", item["id"])
        self.nodes[centre] = self._node(item, middle=True)
        self.nodes[centre].setPos(0, 0)
        for side, rows, sign in (("behind", found["behind"], -1), ("affects", found["affects"], 1)):
            self._side(side, rows, sign, centre)
        self.setSceneRect(self.scene().itemsBoundingRect().adjusted(-40, -40, 40, 40))
        self.zoomed = False
        self.fit()

    def _side(self, side: str, rows: List[Dict[str, Any]], sign: int, centre: Key) -> None:
        """One column per step; in a column the items follow the order of those they hang on, to keep lines apart."""
        parent: Dict[Key, Key] = {}
        words: Dict[Key, str] = {}
        columns: Dict[int, List[Dict[str, Any]]] = {}
        for r in rows:
            key = (side, r["id"])
            step = r["path"][-1] if sign > 0 else r["path"][0]      # the link between it and the one before it
            near = step["from_id"] if sign > 0 else step["to_id"]
            parent[key] = centre if near == centre[1] else (side, near)
            words[key] = step["words"]
            columns.setdefault(r["distance"], []).append(r)
        for distance in sorted(columns):
            placed = sorted(columns[distance], key=lambda r: self._y(parent[(side, r["id"])]))
            top = -(len(placed) - 1) * ROW / 2
            for n, r in enumerate(placed):
                key = (side, r["id"])
                node = self._node(r)
                node.setPos(sign * distance * COLUMN, top + n * ROW)
                self.nodes[key] = node
                a, b = (self.nodes[parent[key]], node) if sign > 0 else (node, self.nodes[parent[key]])
                self._edge(a, b, words[key])
                self.edges.append((a.item_id, b.item_id, words[key]))

    def _y(self, key: Key) -> float:
        node = self.nodes.get(key)
        return node.pos().y() if node is not None else 0.0

    def _node(self, r: Dict[str, Any], middle: bool = False) -> RelationNode:
        codes = list(r.get("attention") or ())
        failed = any(c in FAILED for c in codes)
        colour = theme.DANGER if failed else theme.WARNING if codes else theme.ACCENT if middle else theme.SUBTLE
        fill = theme.ACCENT_SOFT if middle else theme.SURFACE
        kind = tr(self.kinds[r["kind"]])
        lines = [r["name"], kind]
        if r.get("distance"):
            lines.append(tr(f"Steps: {r['distance']}"))
        lines += [tr(self.attention[c]) for c in codes]
        if r.get("backed_up"):
            lines.append(tr("Covered by a backup supplier"))
        node = RelationNode(r["id"], r["name"], kind, colour, fill, bool(r.get("backed_up")), "\n".join(lines))
        self.scene().addItem(node)
        return node

    def _edge(self, a: RelationNode, b: RelationNode, words: str) -> None:
        """A line with an arrow from a to b, in the link's direction, with the link's words on it."""
        scene = self.scene()
        start = a.pos() + QPointF(WIDTH / 2, 0) if a.pos().x() < b.pos().x() else a.pos() - QPointF(WIDTH / 2, 0)
        end = b.pos() - QPointF(WIDTH / 2, 0) if a.pos().x() < b.pos().x() else b.pos() + QPointF(WIDTH / 2, 0)
        path = QPainterPath(start)
        middle = (start.x() + end.x()) / 2
        path.cubicTo(QPointF(middle, start.y()), QPointF(middle, end.y()), end)
        line = QGraphicsPathItem(path)
        line.setPen(QPen(QColor(theme.SUBTLE), 1.2))
        line.setZValue(0)
        scene.addItem(line)
        towards = 1 if end.x() > start.x() else -1
        head = QPolygonF([end, end + QPointF(-9 * towards, -4.5), end + QPointF(-9 * towards, 4.5)])
        arrow = scene.addPolygon(head, QPen(QColor(theme.SUBTLE)), QBrush(QColor(theme.SUBTLE)))
        arrow.setZValue(1)
        label = QGraphicsSimpleTextItem(tr(words))
        small = QFont(label.font())
        small.setPointSizeF(max(6.0, small.pointSizeF() * 0.85))
        label.setFont(small)
        label.setBrush(QBrush(QColor(theme.MUTED)))
        at = path.pointAtPercent(0.7)      # nearer the item it points to: lines that fan out are apart there
        box = label.boundingRect()
        label.setPos(at.x() - box.width() / 2, at.y() - box.height() - 1)
        label.setZValue(1)
        scene.addItem(label)

    # -- looking at it -----------------------------------------------------------------------------

    def fit(self) -> None:
        """The whole drawing in the window, never larger than its natural size."""
        rect: QRectF = self.sceneRect()
        if rect.isEmpty():
            return
        self.resetTransform()
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        if self.transform().m11() > 1:
            self.resetTransform()
        self.zoomed = False

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if not self.zoomed:
            self.fit()

    def wheelEvent(self, event: Any) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
            self.scale(factor, factor)
            self.zoomed = True
            event.accept()
        else:
            super().wheelEvent(event)

    def node_at(self, point: Any) -> Optional[RelationNode]:
        for item in self.items(point):
            while item is not None and not isinstance(item, RelationNode):
                item = item.parentItem()
            if isinstance(item, RelationNode):
                return item
        return None

    def mouseDoubleClickEvent(self, event: Any) -> None:
        node = self.node_at(event.position().toPoint())
        if node is not None:
            self.followed.emit(node.item_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)
