"""
The look of the desktop app: one palette and one style sheet, the same visual language as the web app
(riskmesh-web: src/index.css and src/lib/risk.ts). Widgets ask for a style by object name or by the
``role`` property (``muted``, ``warning``, ``error``, ``success``) instead of setting colours themselves.
"""

import os
import tempfile
from typing import Dict, Tuple

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QWidget

# -- palette (keep in step with the web app) ------------------------------------------------------------------

ACCENT = "#2563eb"
ACCENT_HOVER = "#1d4ed8"
ACCENT_SOFT = "#eff6ff"
NAVY = "#1e3a8a"
INK = "#0f172a"
TEXT = "#111827"
MUTED = "#64748b"
SUBTLE = "#94a3b8"
BORDER = "#e5e7eb"
INPUT_BORDER = "#d1d5db"
BACKGROUND = "#f6f7f9"
SURFACE = "#ffffff"
SURFACE_MUTED = "#f8fafc"
SIDEBAR = "#0f1b2d"
SIDEBAR_HOVER = "#1a2a42"
SIDEBAR_TEXT = "#cbd5e1"
SIDEBAR_MUTED = "#64748b"
DANGER = "#dc2626"
WARNING = "#b45309"
SUCCESS = "#15803d"

# categorical chart series, in order
SERIES = ["#2563eb", "#0d9488", "#7c3aed", "#d97706", "#db2777", "#64748b", "#0891b2", "#65a30d",
          "#ea580c", "#475569", "#a16207", "#1e3a8a"]

# risk levels: a soft background and a strong text of the same family (like the web app's score badges)
LEVEL_TINTS = {"Very High": "#fef2f2", "High": "#fff7ed", "Medium": "#fefce8", "Low": "#f0fdf4", "Very Low": "#f0fdf4"}

# the light status colours used in tables, and what they become: (background, text)
TINTS: Dict[str, Tuple[str, str]] = {
    "#fecaca": ("#fef2f2", "#b91c1c"),  # red: breached, overdue, very high
    "#fed7aa": ("#fff7ed", "#c2410c"),  # orange: high, late, new
    "#fef08a": ("#fefce8", "#a16207"),  # yellow: medium, due soon, partial
    "#bbf7d0": ("#f0fdf4", "#15803d"),  # green: within, passed, sent
    "#e5e7eb": ("#f3f4f6", "#374151"),  # grey: low severity
    "#f1f5f9": ("#f8fafc", "#475569"),  # grey: totals
}

FONT_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue", "Arial"]
FONT_SIZE = 10  # points


def tint(colour: str) -> Tuple[QColor, QColor]:
    """Background and text colour for a table cell that was given one of the light status colours."""
    bg, fg = TINTS.get(colour.lower(), (colour, TEXT))
    return QColor(bg), QColor(fg)


def role(widget: QWidget, name: str) -> QWidget:
    """Gives a widget a style role from the style sheet (muted, warning, error, success, hint)."""
    widget.setProperty("role", name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    return widget


def muted_label(text: str = "") -> QLabel:
    return role(QLabel(text), "muted")


STYLE_SHEET = f"""
QMainWindow, QDialog {{ background: {BACKGROUND}; }}
QWidget {{ color: {TEXT}; }}
QToolTip {{ background: {INK}; color: white; border: none; padding: 5px 8px; border-radius: 4px; }}

/* sidebar */
#Sidebar {{ background: {SIDEBAR}; }}
#Brand {{ color: white; font-size: 11.5pt; font-weight: 600; }}
#BrandSub {{ color: {SIDEBAR_MUTED}; font-size: 8pt; }}
#Nav {{ background: transparent; border: none; outline: 0; color: {SIDEBAR_TEXT}; }}
#Nav::item {{ padding: 0 10px; margin: 0 8px; border-radius: 6px; border-left: 2px solid transparent; }}
#Nav::item:hover {{ background: {SIDEBAR_HOVER}; color: white; }}
#Nav::item:selected {{ background: rgba(37, 99, 235, 0.22); color: white; border-left: 2px solid {ACCENT}; }}
#Nav {{ show-decoration-selected: 0; }}
#Nav::branch, #Nav::branch:selected, #Nav::branch:hover {{ background: transparent; border: none; }}
#NavSearch {{ background: {SIDEBAR_HOVER}; color: white; border: 1px solid #26374f; border-radius: 6px; padding: 5px 8px; }}
#NavSearch:focus {{ border: 1px solid {ACCENT}; }}
#AllPages {{ color: {SIDEBAR_TEXT}; background: transparent; border: none; text-align: left; padding: 4px 18px; }}
#AllPages:hover {{ color: white; }}
#SidebarFooter {{ color: {SIDEBAR_MUTED}; font-size: 8pt; }}

/* the way down to the unit shown */
#Crumb {{ border: none; background: transparent; padding: 2px 6px; color: {ACCENT}; font-weight: 600; }}
#Crumb:hover {{ text-decoration: underline; }}
#Crumb:disabled {{ color: {INK}; background: transparent; border: none; }}

#PageScroll, #PageScroll > QWidget > QStackedWidget {{ background: transparent; }}

/* page header */
#PageTitle {{ font-size: 15pt; font-weight: 600; color: {INK}; }}
#PageSubtitle {{ color: {MUTED}; }}
#SectionTitle {{ font-weight: 600; color: {INK}; margin-top: 4px; }}

/* key-figure cards */
#Card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; }}
#CardCaption {{ color: {MUTED}; font-size: 9pt; }}
#CardValue {{ color: {INK}; font-size: 18pt; font-weight: 600; }}
#CardHint {{ color: {MUTED}; font-size: 8pt; }}

/* text roles */
QLabel[role="muted"], QLabel[role="hint"] {{ color: {MUTED}; }}
QLabel[role="warning"] {{ color: {WARNING}; }}
QLabel[role="error"] {{ color: {DANGER}; }}
QLabel[role="success"] {{ color: {SUCCESS}; }}

/* buttons */
QPushButton {{
    background: {SURFACE}; border: 1px solid {INPUT_BORDER}; border-radius: 6px;
    padding: 5px 12px; min-height: 18px;
}}
QPushButton:hover {{ background: {SURFACE_MUTED}; border-color: {SUBTLE}; }}
QPushButton:pressed {{ background: #eef2f7; }}
QPushButton:disabled {{ color: {SUBTLE}; background: {SURFACE_MUTED}; border-color: {BORDER}; }}
QPushButton:default, QPushButton[primary="true"] {{
    background: {ACCENT}; color: white; border: 1px solid {ACCENT};
}}
QPushButton:default:hover, QPushButton[primary="true"]:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
QPushButton[primary="true"]:disabled {{ background: #93c5fd; border-color: #93c5fd; color: white; }}

/* inputs */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QPlainTextEdit, QTextEdit {{
    background: {SURFACE}; border: 1px solid {INPUT_BORDER}; border-radius: 6px; padding: 4px 8px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus,
QPlainTextEdit:focus, QTextEdit:focus {{ border: 1px solid {ACCENT}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background: {SURFACE_MUTED}; color: {SUBTLE};
}}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url(@ARROWS@/down.png); width: 10px; height: 10px; }}
QComboBox::down-arrow:disabled {{ image: url(@ARROWS@/down-disabled.png); }}
QAbstractSpinBox {{ padding-right: 20px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
    subcontrol-origin: border; width: 18px; border: none; border-left: 1px solid {BORDER}; background: transparent;
}}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 6px; }}
QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 6px; }}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {SURFACE_MUTED}; }}
QAbstractSpinBox::up-arrow {{ image: url(@ARROWS@/up.png); width: 8px; height: 8px; }}
QAbstractSpinBox::down-arrow {{ image: url(@ARROWS@/down.png); width: 8px; height: 8px; }}
QAbstractSpinBox::up-arrow:disabled, QAbstractSpinBox::up-arrow:off {{ image: url(@ARROWS@/up-disabled.png); }}
QAbstractSpinBox::down-arrow:disabled, QAbstractSpinBox::down-arrow:off {{ image: url(@ARROWS@/down-disabled.png); }}
QComboBox QAbstractItemView {{
    background: {SURFACE}; border: 1px solid {BORDER}; selection-background-color: {ACCENT_SOFT};
    selection-color: {INK}; outline: 0;
}}
QCheckBox {{ spacing: 6px; }}

/* tables and trees */
QTableView, QTreeView, QListView {{
    background: {SURFACE}; alternate-background-color: #fafbfc; border: 1px solid {BORDER}; border-radius: 8px;
    gridline-color: #eef0f3; selection-background-color: {ACCENT_SOFT}; selection-color: {INK};
}}
QTableView, QTreeView {{ outline: 0; }}
QTableView::item, QTreeView::item {{ padding: 4px 6px; }}
QHeaderView::section {{
    background: {SURFACE_MUTED}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
    border-right: 1px solid #eef0f3; padding: 6px 8px; font-weight: 600; font-size: 9pt;
}}
QHeaderView::section:last {{ border-right: none; }}
QTableCornerButton::section {{ background: {SURFACE_MUTED}; border: none; }}

/* tabs and group boxes */
QTabWidget::pane {{ border: 1px solid {BORDER}; border-radius: 8px; background: {SURFACE}; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {MUTED}; padding: 7px 14px; border: none; border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: {INK}; border-bottom: 2px solid {ACCENT}; font-weight: 600; }}
QTabBar::tab:hover:!selected {{ color: {INK}; }}
QGroupBox {{
    background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; margin-top: 14px; padding: 10px 8px 8px 8px;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {INK}; font-weight: 600; }}

/* scroll bars */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: #cbd5e1; border-radius: 3px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {SUBTLE}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* menus, status bar, splitters */
QMenuBar {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; padding: 2px 4px; }}
QMenuBar::item {{ padding: 4px 10px; border-radius: 4px; }}
QMenuBar::item:selected {{ background: {SURFACE_MUTED}; }}
QMenu {{ background: {SURFACE}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 5px 24px 5px 12px; border-radius: 4px; }}
QMenu::item:selected {{ background: {ACCENT_SOFT}; color: {INK}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}
QStatusBar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QStatusBar QLabel {{ color: {MUTED}; padding: 0 6px; }}
QSplitter::handle {{ background: transparent; }}
QProgressBar {{ border: 1px solid {BORDER}; border-radius: 4px; background: {SURFACE_MUTED}; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
"""


def app_font() -> QFont:
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSize(FONT_SIZE)
    return font


def apply_theme(app: QApplication) -> None:
    """Fusion style, the RiskMesh palette and style sheet, and the app font and icon."""
    app.setStyle("Fusion")
    pal = app.palette()
    for group in (QPalette.Active, QPalette.Inactive):
        pal.setColor(group, QPalette.Window, QColor(BACKGROUND))
        pal.setColor(group, QPalette.Base, QColor(SURFACE))
        pal.setColor(group, QPalette.AlternateBase, QColor("#fafbfc"))
        pal.setColor(group, QPalette.Text, QColor(TEXT))
        pal.setColor(group, QPalette.WindowText, QColor(TEXT))
        pal.setColor(group, QPalette.ButtonText, QColor(TEXT))
        pal.setColor(group, QPalette.Highlight, QColor(ACCENT))
        pal.setColor(group, QPalette.HighlightedText, QColor("white"))
        pal.setColor(group, QPalette.Link, QColor(ACCENT))
        pal.setColor(group, QPalette.PlaceholderText, QColor(SUBTLE))
    app.setPalette(pal)
    app.setFont(app_font())
    app.setStyleSheet(STYLE_SHEET.replace("@ARROWS@", _arrow_images()))
    app.setWindowIcon(QIcon(brand_pixmap(64)))


def _arrow_images() -> str:
    """Small chevrons for combo and spin boxes (a style sheet that styles them loses Fusion's own arrows)."""
    folder = os.path.join(tempfile.gettempdir(), "riskmesh-theme")
    os.makedirs(folder, exist_ok=True)
    for name, up, colour in (("down", False, MUTED), ("up", True, MUTED),
                             ("down-disabled", False, "#cbd5e1"), ("up-disabled", True, "#cbd5e1")):
        path = os.path.join(folder, f"{name}.png")
        if os.path.exists(path):
            continue
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(colour), 4)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        points = [QPointF(6, 21), QPointF(16, 11), QPointF(26, 21)] if up else             [QPointF(6, 11), QPointF(16, 21), QPointF(26, 11)]
        p.drawPolyline(points)
        p.end()
        pixmap.save(path, "PNG")
    return folder.replace("\\", "/")


# the RiskMesh mark: four linked nodes on the accent colour (the same drawing as the web app's BrandMark)
BRAND_SVG = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
<rect width="32" height="32" rx="8" fill="{ACCENT}"/>
<g stroke="#fff" stroke-opacity="0.75" stroke-width="1.6" fill="none"><path d="M9 10 L22 9 L23 22 L10 23 Z"/>
<path d="M9 10 L23 22 M22 9 L10 23" stroke-opacity="0.45"/></g>
<g fill="#fff"><circle cx="9" cy="10" r="2.6"/><circle cx="22" cy="9" r="2.6"/><circle cx="23" cy="22" r="2.6"/>
<circle cx="10" cy="23" r="2.6"/></g></svg>"""


def brand_pixmap(size: int) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    try:
        from PySide6.QtSvg import QSvgRenderer
    except ImportError:  # QtSvg is optional: a plain accent square
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(ACCENT))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(0, 0, size, size), size / 4, size / 4)
        p.end()
        return pixmap
    renderer = QSvgRenderer(QByteArray(BRAND_SVG.encode()))
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    return pixmap


NAV_ROW = QSize(0, 30)  # the height of a page in the sidebar
NAV_GROUP = QSize(0, 30)  # the height of a group's heading in the sidebar
