"""
The desktop application in another language (Danish first).

The texts are written in English in the code. A language file (`locale/<code>.json`) maps each
English text to its translation; a text with `{}` is a pattern whose parts are kept, e.g.
"Unit: {}" -> "Enhed: {}", and `{#}` is a part that is only a number, an amount or a date, e.g.
"{#} high" -> "{#} høje". Use `{#}` wherever a number is shown: "{} of {}" would also translate the
"of" in "Approval of payments", which is somebody's own name for a control. Once a language is chosen, every window is translated
when it is shown and after each click or key, by walking its widgets: labels, buttons, group boxes,
tabs, table and tree headers and cells, combo items, placeholders, tool tips, menus and message boxes.
A text that is painted, shown in the status bar or set while nobody clicks is not reached by that: it is
given to `tr` where it is set. The choices of an input dialog are not translated either, because the text
chosen is what the dialog answers with.
A text that is not in the file stays as it is. A name that is the same as one of the application's
texts, such as a unit called "Suppliers", is kept where data is shown (cells, lists, choices and the
parts of patterns): the window says with `own_names` where the names come from. A list one can also
write in is not translated, because its text is what is stored. Stored values, API fields, the audit log and exported files are never translated.

tests/test_gui_i18n.py checks that every text the application shows with the demo data has a
translation, so a new text without one fails CI.
"""

import functools
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

LANGUAGES = {"en": "English", "da": "Dansk"}
LOCALE = Path(__file__).with_name("locale")
_language = "en"
_table: Dict[str, str] = {}
_patterns: List[Tuple[str, "re.Pattern[str]", str]] = []     # with a piece every match has: see _longest
_filter: Any = None
_originals: Dict[str, Callable[..., Any]] = {}
_file_dialogs: Dict[str, Callable[..., Any]] = {}
_cache: Dict[str, str] = {}        # what each text became: a window is walked after every click
CACHE_LIMIT = 100_000
_own: Set[str] = set()             # the names in the data that would otherwise be translated
_own_source: Optional[Callable[[], Iterable[str]]] = None   # where to read them, when they may have changed
PART = re.compile(r"\{#?\}")
# digits and signs, with a currency code and the short units of amounts: "1,0 mio. DKK – 20,0 mio. DKK", "25%", "–"
NUMBER = r"((?:[\W\d]|\b(?:[A-Z]{3}|t|mio)\b)+?)"


def language() -> str:
    return _language


def load(code: str) -> Dict[str, str]:
    path = LOCALE / f"{code}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        raise ValueError(f"{path} must map texts to texts.")
    return data


def _longest(text: str) -> str:
    """The longest fixed piece of a pattern: looking for it first is much faster than trying the pattern."""
    return max(PART.split(text), key=len)


@functools.cache
def _regex(text: str) -> "re.Pattern[str]":
    """What a pattern matches: `{}` is any text, `{#}` only a number."""
    kinds = [NUMBER if part == "{#}" else "(.*?)" for part in PART.findall(text)]
    fixed = [re.escape(piece) for piece in PART.split(text)]
    return re.compile("^" + "".join(a + b for a, b in zip(fixed, [*kinds, ""], strict=True)) + "$", re.S)


def set_language(code: Optional[str]) -> str:
    """Chooses the language (an unknown one is English) and translates windows from now on."""
    global _language, _table, _patterns, _own, _own_source
    code = (code or "en").strip().lower()[:2]
    if code not in LANGUAGES:
        code = "en"
    _language = code
    _table = {} if code == "en" else load(code)
    _patterns = []
    _own, _own_source = set(), None
    _cache.clear()
    for key, value in _table.items():
        if PART.search(key):
            _patterns.append((_longest(key), _regex(key), value))
    _patterns.sort(key=lambda p: -len(p[1].pattern.replace(NUMBER, "(.*?)")))   # the most specific first
    _install()
    return code


def own_names(source: Callable[[], Iterable[str]]) -> None:
    """The data may have changed: `source` gives the names in it, read when a window is next translated."""
    global _own_source
    _own_source = source


def _read_own_names() -> None:
    global _own, _own_source
    if _own_source is None:
        return
    source, _own_source = _own_source, None
    names = {name.strip() for name in source() if name}
    _own, before = set(), _own
    if before:
        _cache.clear()         # its texts were made with the names of before
    _own = {name for name in names if _translate(name) != name}
    if _own:
        _cache.clear()


def tr(text: Any, data: bool = False) -> Any:
    """The text in the chosen language, or as it is. `data`: it is shown where names are, so a name is kept."""
    if data and isinstance(text, str) and text.strip() in _own:
        return text
    if _language == "en" or not isinstance(text, str) or not text.strip():
        return text
    hit = _cache.get(text)
    if hit is None:
        hit = _translate(text)
        if len(_cache) >= CACHE_LIMIT:
            _cache.clear()
        _cache[text] = hit
    return hit


LEAD = re.compile(r"[\s+\-•↳]*")


def tr_lines(text: str) -> str:
    """The text of a panel: each line on its own, with what stands before it (an indent, a dash) kept."""
    out = []
    for line in text.split("\n"):
        start = LEAD.match(line).end()     # type: ignore[union-attr]
        whole = tr(line, data=True)
        out.append(whole if whole != line else line[:start] + tr(line[start:], data=True))
    return "\n".join(out)


@functools.cache
def _texts(code: str) -> Tuple[Dict[str, str], List[Tuple[str, "re.Pattern[str]", str]]]:
    table = load(code)
    patterns = [(_longest(k), _regex(k), v) for k, v in table.items() if PART.search(k)]
    return table, sorted(patterns, key=lambda p: -len(p[1].pattern.replace(NUMBER, "(.*?)")))


def translated(text: str, code: str) -> str:
    """One text in a language, whatever language the windows are in (for reports); what stands in a pattern is kept."""
    if code == "en" or code not in LANGUAGES:
        return text
    table, patterns = _texts(code)
    if text in table:
        return table[text]
    for piece, regex, value in patterns:
        m = regex.match(text) if piece in text else None
        if m:
            parts = iter(m.groups())
            return PART.sub(lambda _, parts=parts: next(parts), value)
    return text


def _translate(text: str) -> str:
    hit = _table.get(text)
    if hit is not None:
        return hit
    stripped = text.strip()
    if stripped != text and stripped in _table:
        return text.replace(stripped, _table[stripped])
    for piece, regex, value in _patterns:
        m = regex.match(text) if piece in text else None
        if m:
            parts = iter(_part(g) for g in m.groups())
            return PART.sub(lambda _, parts=parts: next(parts), value)
    if "<br>" in text:
        return "<br>".join(tr(line) for line in text.split("<br>"))
    if "\n" in text:
        lines = text.split("\n")
        out = [tr(line) for line in lines]
        if out != lines:
            return "\n".join(out)
    return text


def _part(text: str) -> str:
    """What stands in a pattern: a name, a text of ours, or several of ours with commas between them."""
    if ", " in text and tr(text, data=True) == text:
        pieces = text.split(", ")
        if all(p in _table and p not in _own for p in pieces):
            return ", ".join(_table[p] for p in pieces)
    return str(tr(text, data=True))


def missing(text: str) -> bool:
    """Whether a text shown in the chosen language has no translation (for the CI check)."""
    if text in _table or tr(text) != text:
        return False
    if any(piece in text and regex.match(text) for piece, regex, _ in _patterns):
        return False
    # already translated: the text is a translation, or made from one of the patterns
    for value in _table.values():
        if value == text:
            return False
        if PART.search(value) and _longest(value) in text and _regex(value).match(text):
            return False
    # several lines, each translated on its own
    lines = [line for line in text.split("\n") if line.strip()]
    return len(lines) < 2 or any(missing(line) for line in lines)


# -- walking the widgets ----------------------------------------------------------------------------

def translate(root: Any) -> None:
    """Translates a window (or any widget) and everything in it."""
    if _language == "en" or root is None:
        return
    from PySide6.QtWidgets import (
        QAbstractButton,
        QAbstractSpinBox,
        QComboBox,
        QGroupBox,
        QInputDialog,
        QLabel,
        QLineEdit,
        QListWidget,
        QMainWindow,
        QMenu,
        QPlainTextEdit,
        QTableWidget,
        QTabWidget,
        QTreeWidget,
        QWidget,
    )
    try:
        widgets = [root, *root.findChildren(QWidget)]
    except RuntimeError:     # the window is gone
        return
    _read_own_names()
    for w in widgets:
        try:
            _set(w.toolTip, w.setToolTip)
            if w.isWindow():
                _set(w.windowTitle, w.setWindowTitle)
            if isinstance(w, (QLabel, QAbstractButton)):
                _set(w.text, w.setText)
            elif isinstance(w, QGroupBox):
                _set(w.title, w.setTitle)
            elif isinstance(w, (QLineEdit, QPlainTextEdit)):
                _set(w.placeholderText, w.setPlaceholderText)
                if isinstance(w, QPlainTextEdit) and w.isReadOnly() and w.toPlainText():
                    text = w.toPlainText()          # what the application says, not what someone writes
                    new = tr_lines(text)
                    if new != text:
                        w.setPlainText(new)
            elif callable(getattr(w, "chart", None)):       # a QChartView
                _translate_chart(w.chart())
            elif isinstance(w, QAbstractSpinBox):
                _set(w.specialValueText, w.setSpecialValueText)
                if hasattr(w, "suffix"):
                    _set(w.suffix, w.setSuffix)
            elif isinstance(w, QComboBox):
                if isinstance(w.window(), QInputDialog):     # its answer is the text chosen
                    continue
                for i in range(0 if w.isEditable() else w.count()):
                    # a person, unit or risk to choose has its id with it; the application's own choices often not
                    _set(lambda i=i, w=w: w.itemText(i), lambda t, i=i, w=w: w.setItemText(i, t),
                         data=w.itemData(i) is not None)
            elif isinstance(w, QTabWidget):
                for i in range(w.count()):
                    _set(lambda i=i, w=w: w.tabText(i), lambda t, i=i, w=w: w.setTabText(i, t))
            elif isinstance(w, QTableWidget):
                changed = False
                for c in range(w.columnCount()):
                    item = w.horizontalHeaderItem(c)
                    if item is not None:
                        changed |= _set(item.text, item.setText)
                for r in range(w.rowCount()):
                    for c in range(w.columnCount()):
                        item = w.item(r, c)
                        if item is not None:
                            changed |= _set(item.text, item.setText, data=True)
                if changed and hasattr(w, "fit"):       # its widths were those of the English texts
                    w.fit()
            elif isinstance(w, QTreeWidget):
                data = w.objectName() != "Nav"     # the sidebar shows only the application's own pages
                head = w.headerItem()
                for c in range(head.columnCount()):
                    _set(lambda c=c, h=head: h.text(c), lambda t, c=c, h=head: h.setText(c, t))
                stack = [w.topLevelItem(i) for i in range(w.topLevelItemCount())]
                while stack:
                    item = stack.pop()
                    for c in range(item.columnCount()):
                        _set(lambda c=c, item=item: item.text(c), lambda t, c=c, item=item: item.setText(c, t),
                             data=data)
                    stack.extend(item.child(i) for i in range(item.childCount()))
            elif isinstance(w, QListWidget):
                for i in range(w.count()):
                    item = w.item(i)
                    _set(item.text, item.setText, data=True)
            if isinstance(w, QMainWindow):
                for action in w.menuBar().actions():
                    _set(action.text, action.setText)
            if isinstance(w, QMenu):
                for action in w.actions():
                    _set(action.text, action.setText)
                    _set(action.toolTip, action.setToolTip)
        except RuntimeError:
            continue


def _translate_chart(chart: Any) -> None:
    if chart is None:
        return
    _set(chart.title, chart.setTitle)
    for part in chart.axes():
        _set(part.titleText, part.setTitleText)
    for part in chart.series():
        _set(part.name, part.setName, data=True)


def _set(get: Callable[[], str], put: Callable[[str], Any], data: bool = False) -> bool:
    """Whether the text was changed."""
    text = get()
    if text:
        new = tr(text, data)
        if new != text:
            put(new)
            return True
    return False


def _install() -> None:
    """Translates windows when shown and after clicks and keys; message boxes and file dialogs as they are made."""
    global _filter
    try:
        from PySide6.QtCore import QEvent, QObject, QTimer
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget
    except ImportError:
        return
    if not _originals:
        for name in ("information", "warning", "critical", "question", "about"):
            _originals[name] = getattr(QMessageBox, name)
    for name, original in _originals.items():
        if _language == "en":
            setattr(QMessageBox, name, original)
        else:
            setattr(QMessageBox, name, staticmethod(_translated_box(original)))
    if not _file_dialogs:
        for name in ("getOpenFileName", "getSaveFileName"):
            _file_dialogs[name] = getattr(QFileDialog, name)
    for name, original in _file_dialogs.items():       # the system's own window: there are no widgets to walk
        setattr(QFileDialog, name, original if _language == "en" else staticmethod(_translated_file_dialog(original)))
    app = QApplication.instance()
    if app is None:
        return
    if _filter is None:
        class Translator(QObject):
            def __init__(self) -> None:
                super().__init__()
                self.pending: Set[int] = set()

            def eventFilter(self, obj: Any, event: Any) -> bool:
                if _language != "en" and event.type() in (QEvent.Show, QEvent.MouseButtonRelease,
                                                          QEvent.KeyRelease) and isinstance(obj, QWidget):
                    win = obj.window()
                    key = id(win)
                    if key not in self.pending:
                        self.pending.add(key)

                        def run(win: Any = win, key: int = key) -> None:
                            self.pending.discard(key)
                            translate(win)
                        QTimer.singleShot(0, run)
                return False
        _filter = Translator()
        app.installEventFilter(_filter)


def _translated_box(original: Callable[..., Any]) -> Callable[..., Any]:
    def box(parent: Any, title: Any, text: Any, *args: Any, **kwargs: Any) -> Any:
        return original(parent, tr(title), tr(text), *args, **kwargs)
    return box


def _translated_file_dialog(original: Callable[..., Any]) -> Callable[..., Any]:
    def dialog(parent: Any = None, caption: str = "", path: str = "", kinds: str = "", *args: Any, **kwargs: Any) -> Any:
        return original(parent, tr(caption), path, ";;".join(tr(k) for k in kinds.split(";;")), *args, **kwargs)
    return dialog


def remembered() -> Optional[str]:
    """The language this person chose in the application (per user of the computer), if any."""
    try:
        from PySide6.QtCore import QSettings
    except ImportError:
        return None
    value = QSettings("RiskMesh", "RiskMesh").value("language")
    return str(value) if value else None


def remember(code: str) -> None:
    from PySide6.QtCore import QSettings
    QSettings("RiskMesh", "RiskMesh").setValue("language", code)
