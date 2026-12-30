"""The desktop application in Danish (offscreen): every text it shows with the demo data has a translation.
A new text without one in riskmesh/gui/locale/da.json fails here."""

import inspect
import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from riskmesh.config import Settings  # noqa: E402
from riskmesh.gui import i18n  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def danish(app):
    i18n.set_language("da")
    yield
    i18n.set_language("en")


def test_texts_patterns_and_lines(danish):
    assert i18n.tr("New risk") == "Ny risiko"
    assert i18n.tr("7 risks, a year") == "7 risici, om året"
    assert i18n.tr("Unit: Finance") == "Enhed: Finance"                   # the name is data: kept
    assert i18n.tr("Risks\nControls") == "Risici\nKontroller"
    assert i18n.tr("Some name nobody translates") == "Some name nobody translates"
    assert i18n.tr(None) is None and i18n.tr("") == ""


def test_numbers_are_translated_but_not_names_that_look_alike(danish):
    for text, expected in {
            "3 of 7": "3 af 7", "3 high": "3 høje", "5 years": "5 år", "3.00 years": "3.00 år", "12 h": "12 t",
            "4 of 10 controls implemented": "4 af 10 kontroller implementeret",
            "in 3 risks with 1,0 mio. DKK expected loss a year in all": "i 3 risici med 1,0 mio. DKK forventet tab om året i alt",
            "Not tested since 2026-08-11": "Ikke testet siden 2026-08-11",
            "Unit: Head of Finance": "Enhed: Head of Finance"}.items():
        assert i18n.tr(text) == expected
    for name in ("Four-eyes approval of payments", "Loss of key personnel", "Digital services", "Cost is high",
                 "Once in 20 years", "99.5% of daily deliveries before 10:00", "Audit passed 2 times", "3 of 40 payments"):
        assert i18n.tr(name) == name


def test_no_name_or_description_in_the_demo_data_is_changed(danish):
    from riskmesh.domain.models import ENTITY_TYPES
    from riskmesh.services import RiskService
    from riskmesh.services.demo import seed_demo
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    own = {text for cls in ENTITY_TYPES for e in svc.repo.list(cls) for key, text in e.to_dict().items()
           if key in ("name", "title", "description", "statement", "indicator", "kpi", "likelihood") and text}
    assert "Four-eyes approval of payments" in own
    assert {text: i18n.tr(text) for text in own if i18n.tr(text) != text} == {}


def cells(table, column):
    return [table.item(r, column).text() for r in range(table.rowCount())]


def test_names_that_are_also_texts_of_the_application_are_kept(danish):
    from riskmesh.gui.app import MainWindow
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    w.svc.create_business_unit("Suppliers")
    supplier = w.svc.create_supplier("Controls")
    assert i18n.tr("Suppliers") != "Suppliers" and i18n.tr("Controls") != "Controls"
    w.refresh_all()
    w.nav.setCurrentRow(w.PAGES.index("Third parties"))
    i18n.translate(w)
    page = w.pages[w.PAGES.index("Third parties")]
    assert cells(page.table, 0) == ["Controls"]                                    # the supplier's name
    assert page.table.horizontalHeaderItem(0).text() == i18n.tr("Supplier")       # the application's own texts
    assert page.kind.itemText(0) == i18n.tr("Suppliers")
    assert i18n.tr("Unit: Suppliers") == "Enhed: Suppliers"
    group = next(w.nav.topLevelItem(i) for i in range(w.nav.topLevelItemCount())
                 if w.nav.topLevelItem(i).data(0, 0x0100) == "Risk register")
    assert i18n.tr("Controls") in {group.child(i).text(0) for i in range(group.childCount())}
    from riskmesh.gui.pages import unit_filter_combo
    combo = QtWidgets.QComboBox()
    unit_filter_combo(w.svc, combo)
    i18n.translate(combo)
    assert [combo.itemText(i) for i in range(combo.count())] == [i18n.tr("All organisations"), "Suppliers"]
    # another name: the word is the application's again
    w.svc.update_supplier(supplier.id, name="Hosting ApS")
    w.refresh_all()
    i18n.translate(w)
    assert cells(page.table, 0) == ["Hosting ApS"]
    assert i18n.tr("Controls", data=True) == i18n.tr("Controls") != "Controls"
    w.close()


def test_a_choice_one_can_also_write_is_stored_as_it_was(danish):
    from riskmesh.gui.dialogs import CustomerDialog
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    assert i18n.tr("public") != "public"
    dialog = CustomerDialog(RiskService(MemoryRepository()))
    i18n.translate(dialog)
    dialog.sector.setCurrentIndex(2)
    assert dialog.values()["sector"] == "public"


def test_third_parties_in_danish_shows_what_is_chosen(danish):
    from riskmesh.gui.pages import ThirdPartyPage
    from riskmesh.services import RiskService
    from riskmesh.services.demo import seed_demo
    from riskmesh.storage import MemoryRepository
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    page = ThirdPartyPage(svc, lambda: None)
    for position, expected in enumerate((svc.list_suppliers(), svc.list_services(), svc.list_customers())):
        i18n.translate(page)
        page.kind.setCurrentIndex(position)
        page.refresh()
        assert sorted(cells(page.table, 0)) == sorted(e.name for e in expected)
        page._ops(), page._dialog()


def test_every_third_party_finding_is_in_danish(danish):
    """Read from the code, as no data set gives them all."""
    import ast
    import itertools
    import textwrap

    from riskmesh.services.third_party import ThirdParty
    code = ast.parse(textwrap.dedent(inspect.getsource(ThirdParty.third_party_findings)))

    def text(node):
        if isinstance(node, ast.JoinedStr):
            return "".join(v.value if isinstance(v, ast.Constant) else "2027-01-04" for v in node.values)
        return node.value if isinstance(node, ast.Constant) else ""
    found = [text(n.args[3]) for n in ast.walk(code) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "add"]
    gaps = ("how long the failover takes", "how often it fails")
    lacks = ("audit rights", "exit support", "incident notification deadline")
    found = [t for t in found if t and not t.startswith("Backed up")]
    assert len(found) >= 18
    found += [f"Backed up, but not {t}: the figures take the failover as immediate and faultless where it is not given"
              for t in (*gaps, " or ".join(gaps))]
    found += ["DORA customer, contract lacks: " + ", ".join(some)
              for n in (1, 2, 3) for some in itertools.combinations(lacks, n)]
    assert [t for t in found if i18n.tr(t) == t] == []


@pytest.mark.parametrize("name", ["Third parties", "Controls", "Objectives", "Owners", "Appetite"])
def test_the_lists_are_in_danish(danish, name):
    from riskmesh.domain.models import ENTITY_TYPES
    from riskmesh.gui.app import MainWindow
    from riskmesh.services.demo import seed_demo
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.refresh_all()
    w.nav.setCurrentRow(w.PAGES.index(name))
    data = {str(v).strip() for cls in ENTITY_TYPES for e in w.svc.repo.list(cls) for v in e.to_dict().values()}
    i18n.translate(w)
    shown = {t.item(r, c).text().strip() for t in w.pages[w.PAGES.index(name)].findChildren(QtWidgets.QTableWidget)
             for r in range(t.rowCount()) for c in range(t.columnCount()) if t.item(r, c)}
    w.close()
    assert len(shown) > 5
    assert [t for t in sorted(shown - data) if re.search("[a-z]{2}", t) and i18n.missing(t)] == []


def test_columns_are_as_wide_as_the_danish_texts(danish):
    from riskmesh.gui.widgets import Table
    table = Table(["Name", "Type", "Name"])
    table.fill([["Example Hosting", "risk", "x"], ["Other", "supplier", "y"]])
    before = table.columnWidth(1)
    table.item(1, 1).setText("no")
    table.fit()
    narrow = table.columnWidth(1)
    table.item(1, 1).setText("supplier")
    i18n.translate(table)
    assert table.item(1, 1).text() == "leverandør" and table.columnWidth(1) > max(before, narrow)


def test_english_is_left_as_it_is(app):
    i18n.set_language("en")
    assert i18n.tr("New risk") == "New risk"
    assert QtWidgets.QMessageBox.information.__name__ != "box"
    assert i18n.set_language("xx") == "en"


def test_the_language_file_is_well_formed():
    table = i18n.load("da")
    assert all(i18n.PART.findall(k) == i18n.PART.findall(v) for k, v in table.items())
    assert all(v.strip() for v in table.values())


def panel_texts(root):
    """What the application writes in its text panels, line by line, and in its charts."""
    out = set()
    for w in root.findChildren(QtWidgets.QPlainTextEdit):
        if w.isReadOnly():
            out |= {line[i18n.LEAD.match(line).end():] for line in w.toPlainText().split("\n")}
    for w in root.findChildren(QtWidgets.QWidget):
        chart = w.chart() if callable(getattr(w, "chart", None)) else None
        if chart is not None:
            out |= {chart.title(), *(a.titleText() for a in chart.axes()), *(s.name() for s in chart.series())}
    return out


def test_the_panels_the_charts_and_the_run_are_in_danish(danish, monkeypatch):
    """What a page writes when something is chosen or calculated: not there when the page opens."""
    from riskmesh.domain.models import ENTITY_TYPES
    from riskmesh.gui.app import MainWindow
    from riskmesh.gui.pages import DashboardPage
    from riskmesh.services.demo import seed_demo
    monkeypatch.setattr(DashboardPage, "_store", lambda self, value: None)
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.refresh_all()
    page = {name: w.pages[i] for i, name in enumerate(w.PAGES)}
    said = set()

    def read(p):
        i18n.translate(p)
        said.update(panel_texts(p))
    third = page["Third parties"]
    for kind in range(3):
        third.kind.setCurrentIndex(kind)
        third.refresh()
        third.table.setCurrentCell(0, 0)
        third.show_exposure()
        read(third)
        if kind < 2:
            third.run_stress()
            read(third)
    third.run_concentration()
    read(third)
    plan = page["Decisions"]
    plan.refresh()
    for budget, appetite in ((100_000, False), (100_000, True), (1_000_000, True)):
        plan.budget.setValue(budget)
        plan.for_appetite.setChecked(appetite)
        plan.run_plan()
        read(plan)
    for name in ("Objectives", "Threats", "KRIs", "Risk events", "Findings", "Scenarios"):
        page[name].refresh()
        for t in page[name].findChildren(QtWidgets.QTableWidget):
            for row in range(min(t.rowCount(), 3)):
                t.setCurrentCell(row, 0)
                read(page[name])
    analysis = page["Analysis"]
    analysis.run(True)
    read(analysis)
    said |= {analysis.run_info.text(), *analysis.appetite_info.text().split("<br>")}
    data = {str(v) for cls in ENTITY_TYPES for e in w.svc.repo.list(cls) for v in e.to_dict().values()
            if isinstance(v, str)}
    w.close()
    done = set(i18n.load("da").values())
    english = re.compile(r"\b(the|of|with|and|is|are|depends|fails|costs?|saves|within|outside|budget of|expected loss|"
                         r"data has|today|level|supplier|unit|high|critical|found|loss)\b", re.IGNORECASE)

    def left(text):
        for name in sorted((d for d in data if len(d) > 3), key=len, reverse=True):
            text = text.replace(name, " ")
        return english.search(re.sub("<[^>]+>", " ", text))
    assert len(said) > 80
    english_left = sorted(t for t in said if t not in data and t not in done and left(t))
    assert not english_left, "\n".join(english_left)


def test_a_role_overview_and_the_refusal_of_another_programs_data(danish):
    """The amounts in a card's remark are written as the card's own, and a refusal names the field in words."""
    from riskmesh.gui.widgets import danish_amounts
    assert danish_amounts("expected loss then 1,863,989") == "expected loss then 1.863.989"
    assert danish_amounts("1,5 and 12,34 and 2026-12") == "1,5 and 12,34 and 2026-12"
    said = ("Kept in ContractMesh: the suppliers of Service 'Customer portal'. Change it there; "
            "`riskmesh sync` brings it here.")
    assert "Ret det dér" in i18n.tr(said) and "Customer portal" in i18n.tr(said)


def visible_texts(root):
    out = set()
    widgets = [root, *root.findChildren(QtWidgets.QWidget)]
    for w in widgets:
        for getter in ("text", "title", "placeholderText", "toolTip"):
            f = getattr(w, getter, None)
            if callable(f):
                try:
                    t = f()
                except TypeError:
                    continue
                if isinstance(t, str):
                    out.add(t)
        if isinstance(w, QtWidgets.QComboBox):
            out.update(w.itemText(i) for i in range(w.count()))
        if isinstance(w, QtWidgets.QTabWidget):
            out.update(w.tabText(i) for i in range(w.count()))
        if isinstance(w, QtWidgets.QTableWidget):
            for c in range(w.columnCount()):
                item = w.horizontalHeaderItem(c)
                if item is not None:
                    out.add(item.text())
        if isinstance(w, QtWidgets.QTreeWidget):
            head = w.headerItem()
            out.update(head.text(c) for c in range(head.columnCount()))
        if isinstance(w, QtWidgets.QListWidget) and w.objectName() == "Nav":
            out.update(w.item(i).text() for i in range(w.count()))
    return out


def test_every_text_the_application_shows_is_translated(danish, monkeypatch):
    from riskmesh.domain.models import ENTITY_TYPES
    from riskmesh.gui import dialogs
    from riskmesh.gui.app import MainWindow
    from riskmesh.services.demo import seed_demo
    w = MainWindow(Settings(backend="memory", user_name="tester"))
    seed_demo(w.svc)
    w.show()
    data = {str(v) for cls in ENTITY_TYPES for e in w.svc.repo.list(cls) for v in e.to_dict().values()
            if isinstance(v, str)}
    danish_texts = set(i18n.load("da").values())
    shown = set()
    for i in range(len(w.PAGES)):
        w.nav.setCurrentRow(i)
        w.pages[i].refresh()
        i18n.translate(w)
        shown |= visible_texts(w)
    # the overview of each role (its choice is not stored on this computer in a test)
    from riskmesh.gui.pages import DashboardPage
    monkeypatch.setattr(DashboardPage, "_store", lambda self, value: None)
    board = next(p for p in w.pages if isinstance(p, DashboardPage))
    w.nav.setCurrentRow(w.pages.index(board))
    for view in ("management", "risk_manager", "owner"):
        board.view.setCurrentIndex(board.view.findData(view))
        i18n.translate(w)
        shown |= visible_texts(w)
    for _, cls in inspect.getmembers(dialogs, inspect.isclass):
        if issubclass(cls, QtWidgets.QDialog) and cls.__module__ == dialogs.__name__ and cls is not dialogs.BaseDialog:
            try:
                d = cls(w.svc)
            except TypeError:
                continue
            i18n.translate(d)
            shown |= visible_texts(d)
    w.close()

    def untranslated(t):
        t = t.strip()
        if not re.search(r"[A-Za-z]{2}", t) or t in data or t in danish_texts:
            return False
        if re.fullmatch(r"[\d.,\s%–\-+/:()×→]*(DKK|EUR|USD|mio\.|t\.|h|P\d+|BU-\d+)?[\d.,\s%–\-+/:()]*", t):
            return False
        rest = t
        for name in sorted(data, key=len, reverse=True):      # made only of data, e.g. "Jane Doe – CIO"
            if len(name) > 1:
                rest = rest.replace(name, " ")
        if not re.search(r"[A-Za-z]{2}", rest):
            return False
        return i18n.missing(t)
    missing = sorted(t for t in shown if untranslated(t))
    assert not missing, "Add these to riskmesh/gui/locale/da.json:\n" + "\n".join(missing)


# -- the texts in the code ------------------------------------------------------------------------------
# No data set opens every confirmation or makes every error, so those texts are read from the code.

HOLE = "\x00"            # what an f-string fills in
SHOWN_BY = {             # message boxes, input and file dialogs, the status bar, and what a widget is given to show
    "information", "warning", "critical", "question", "about", "getText", "getMultiLineText", "getItem", "getInt",
    "getOpenFileName", "getSaveFileName", "showMessage", "QProgressDialog", "setLabelText", "setInformativeText",
    "setWindowTitle", "setText", "setPlainText", "setPlaceholderText", "setToolTip", "setSpecialValueText", "setSuffix",
    "QLabel", "QPushButton", "QCheckBox", "QGroupBox", "heading", "ValueError", "tr"}
NOT_TRANSLATED = {
    # names of files, made from the name of what is saved
    "{}-anonymous{}", "riskmesh-report.{}", "riskmesh-register.{}", "riskmesh-{}.{}", "riskmesh-customer.{}", "dora-{}.xlsx", "{}.json",
    "riskmesh.xlsx", "riskmesh-export.json", "risk-assessment.xlsx", "model-card.md", "iso-27001-2022.xlsx",
    "statement-of-applicability.xlsx", "riskmesh-attack-coverage.json", "experts.csv",
    "<table>{}</table>",          # the configuration, by the names its file uses
    "{} (copy)",                  # the name a copied scenario is stored with, which one can change
}
NOT_TRANSLATED_ERRORS = {
    "unknown {} {}", "{}{} answered {}.", "{} needs {}",      # as patterns these would also match what people write
}


def alternatives(node, names=None):
    """Every text an expression can be, with HOLE for what is not in the code. `names`: the function's variables."""
    import ast
    import itertools

    def joined(parts):
        return ["".join(p) for p in itertools.islice(itertools.product(*parts), 256)]
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else [HOLE]
    if isinstance(node, ast.JoinedStr):
        return joined([alternatives(v.value, names) if isinstance(v, ast.FormattedValue) else [v.value]
                       for v in node.values])
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return joined([alternatives(node.left, names), alternatives(node.right, names)])
    if isinstance(node, ast.IfExp):
        return alternatives(node.body, names) + alternatives(node.orelse, names)
    if isinstance(node, ast.BoolOp):
        return [t for v in node.values for t in alternatives(v, names)]
    if isinstance(node, ast.Name) and names and node.id in names:
        return [t for value in names[node.id] for t in alternatives(value)]
    return [HOLE]


def has_no_translation(text):
    import itertools

    def fill(t):
        """A name, a number or nothing in each hole: a pattern may take only one of them."""
        for some in itertools.product(("Zyx", "7", ""), repeat=min(t.count(HOLE), 6)):
            parts = iter(some + ("7",) * 20)
            yield re.sub(HOLE, lambda _, parts=parts: next(parts), t)

    def missing(t):
        bare = t[i18n.LEAD.match(t).end():]
        return (bool(re.search("[A-Za-z]{2}", t.replace(HOLE, ""))) and
                all(i18n.missing(x) for some in {t, bare} for x in fill(some)))
    if "\n" not in text:
        return missing(text)
    if any(x in i18n._table or any(piece in x and regex.match(x) for piece, regex, _ in i18n._patterns)
           for x in fill(text)):
        return False
    return any(missing(line) for line in text.split("\n"))      # one line in English is one too many


def test_a_text_without_a_translation_is_found(danish):
    import ast
    code = ast.parse("f'Delete the thing {x}?' + (' Really?' if y else '')", mode="eval").body
    assert alternatives(code) == [f"Delete the thing {HOLE}? Really?", f"Delete the thing {HOLE}?"]
    assert has_no_translation(f"Delete the thing {HOLE}?")
    assert not has_no_translation(f"Delete the incident '{HOLE}'?\n\nReason (recorded in the audit log):")
    assert has_no_translation("Delete this correlation?\n\nNobody translated this line")


def test_every_text_in_message_boxes_and_dialogs_is_translated(danish):
    import ast
    import pathlib
    left, seen = set(), 0
    for path in sorted(pathlib.Path(i18n.__file__).parent.glob("*.py")):
        if path.name in ("__init__.py", "i18n.py"):       # what is said before the language is known
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            names = {}
            for n in ast.walk(function):
                if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    names.setdefault(n.targets[0].id, []).append(n.value)
            for call in [n for n in ast.walk(function) if isinstance(n, ast.Call)]:
                if getattr(call.func, "attr", getattr(call.func, "id", "")) not in SHOWN_BY:
                    continue
                for arg in call.args:
                    for text in alternatives(arg, names):
                        seen += 1
                        shown = text.replace(HOLE, "{}")
                        if shown not in NOT_TRANSLATED and has_no_translation(text):
                            left.add(f"{path.name}:{call.lineno} {shown!r}")
    assert seen > 1000
    assert not left, "Add these to riskmesh/gui/locale/da.json:\n" + "\n".join(sorted(left))


def test_every_error_a_dialog_can_show_is_translated(danish):
    """The refusals of the domain, the services and the storage: show_error shows them as they are."""
    import ast
    import pathlib

    import riskmesh
    left, seen = set(), 0
    for part in ("domain", "services", "storage"):
        for path in sorted((pathlib.Path(riskmesh.__file__).parent / part).rglob("*.py")):
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and n.exc.args:
                    for text in alternatives(n.exc.args[0]):
                        seen += 1
                        shown = text.replace(HOLE, "{}")
                        if shown not in NOT_TRANSLATED_ERRORS and has_no_translation(text):
                            left.add(f"{part}/{path.name}:{n.lineno} {shown!r}")
    assert seen > 700
    assert not left, "Add these to riskmesh/gui/locale/da.json:\n" + "\n".join(sorted(left))


def test_errors_file_dialogs_and_spin_boxes_are_in_danish(danish, monkeypatch):
    from riskmesh.gui import widgets
    said = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda parent, title, text: said.append(text))
    widgets.show_error(None, ValueError("'A & B' already exists."))
    assert said == ["<p>&#x27;A &amp; B&#x27; findes allerede.</p>"]          # translated first, then escaped
    monkeypatch.setitem(i18n._file_dialogs, "getOpenFileName", lambda *args: said.append(args) or ("", ""))
    i18n._install()
    QtWidgets.QFileDialog.getOpenFileName(None, "Import from Excel", "", "Excel workbook (*.xlsx);;JSON (*.json)")
    assert said[-1] == (None, "Importér fra Excel", "", "Excel-projektmappe (*.xlsx);;JSON (*.json)")
    spin = QtWidgets.QSpinBox()
    spin.setSuffix(" years")
    spin.setSpecialValueText("Not rated")
    i18n.translate(spin)
    assert (spin.suffix(), spin.specialValueText()) == (" år", "Ikke vurderet")


def test_the_choices_of_an_input_dialog_are_its_answers(danish):
    """What is chosen is looked up by its text, so only the texts around the choices are translated."""
    dialog = QtWidgets.QInputDialog()
    dialog.setWindowTitle("Switch workspace")
    dialog.setLabelText("Workspace:")
    dialog.setComboBoxItems(["Suppliers", "Controls"])
    dialog.show()
    i18n.translate(dialog)
    assert (dialog.windowTitle(), dialog.labelText()) == ("Skift arbejdsområde", "Arbejdsområde:")
    assert dialog.textValue() == "Suppliers" and dialog.comboBoxItems() == ["Suppliers", "Controls"]
    dialog.close()
