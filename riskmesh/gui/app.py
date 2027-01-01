"""Main window of the RiskMesh desktop application."""

import hashlib
import html
import json
import os
import zipfile
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..bootstrap import make_service
from ..config import Settings, load_settings
from ..domain import files, jsonfile
from ..domain.errors import DomainError
from ..domain.models import ENTITY_TYPES, PeriodFact, Vulnerability
from ..services.datasets import DATASETS
from ..services.datasets import seed as seed_dataset
from . import widgets
from .dialogs import LoginDialog
from .i18n import tr
from .pages import (
    AcceptancesPage,
    AnalysisPage,
    AuditPage,
    ControlsPage,
    DashboardPage,
    DecisionLogPage,
    DecisionsPage,
    DependenciesPage,
    DriversPage,
    EvidencePage,
    FindingsPage,
    ForecastChecksPage,
    IncidentsPage,
    InsurancePage,
    KrisPage,
    MatrixPage,
    ObjectivesPage,
    OrganisationPage,
    PortfolioPage,
    ReferenceDataPage,
    ReportsPage,
    RiskEventsPage,
    RisksPage,
    SandboxesPage,
    ScenariosPage,
    ThirdPartyPage,
    ThreatsPage,
    UsersPage,
)
from .questions import CommonCausesPage, ExpertWeightsPage, LateFixesPage, ReverseStressPage, WeakLinksPage
from .theme import brand_pixmap
from .unit_risks import UnitRisksPage
from .views import AggregationPage, ConsequencesPage, HeatMapPage, InformationPage, OwnersPage, SensitivityPage
from .widgets import DependenceBox, NavTree, PageStack, guarded


class MainWindow(QMainWindow):
    # the pages in the sidebar, in groups that fold; a (title, pages) among a group's pages is a submenu
    GROUPS = [("Status", ["Overview", "Risks by unit", "Heat map", "Matrix", "Owners"]),
              ("Risk register", ["Risks", "Controls", "Third parties", "KRIs", "Objectives",
                                 ("Causes", ["Threats", "Drivers", "Dependencies"]),
                                 ("Treatment", ["Insurance", "Acceptances"])]),
              ("Events and data", ["Incidents", "Risk events", "Findings", "Data", "Reference data"]),
              ("Calculations", ["Analysis", "Aggregation", "Appetite", "Scenarios", "Non-monetary",
                                ("Further questions", ["What breaks the limit", "Weak links", "Fixed too late",
                                                       "Common causes", "Weight of the experts"]),
                                ("Checks of the estimates", ["Sensitivity", "Worth knowing", "Forecast checks"])]),
              ("Reporting", ["Reports", "Decisions", "Decision log"]),
              ("Setup", ["Organisation", "Users", "Audit log", "Sandboxes"])]
    OPEN_GROUPS = ("Status",)  # open until the user chooses otherwise
    # the same pages in one list
    PAGES = [name for _, pages in GROUPS for page in pages for name in (page[1] if isinstance(page, tuple) else [page])]
    # what most need from day to day; the others are one click away (Show all pages)
    USUAL = ("Overview", "Risks by unit", "Risks", "Controls", "Third parties", "KRIs", "Incidents", "Findings",
             "Weak links", "Reports", "Organisation")

    def __init__(self, settings: Settings, svc=None, user=None):
        super().__init__()
        self.settings = settings
        self.svc = svc or make_service(settings, source="gui")
        self.user = user
        if user is not None:
            self.svc.act_as(user)
        self.role = user.role if user is not None else "admin"
        widgets.CURRENCY = self.svc.currency_code  # every amount says what it is in
        title = f"RiskMesh {__version__}"
        if len(settings.workspace_ids()) > 1:
            title += f" - {settings.workspace_title}"
        self.base_title = title
        self.setWindowTitle(title)
        self.resize(1280, 820)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = self._build_sidebar()
        self.stack = PageStack()
        defaults = {"engine": settings.engine, "n_trials": settings.n_trials, "seed": settings.seed}
        made = {"Overview": DashboardPage(self.svc, self.refresh_all),
                "Organisation": OrganisationPage(self.svc, self.refresh_all),
                "Risks by unit": UnitRisksPage(self.svc, self.refresh_all),
                "Matrix": MatrixPage(self.svc, self.refresh_all),
                "Objectives": ObjectivesPage(self.svc, self.refresh_all),
                "Risks": RisksPage(self.svc, self.refresh_all), "Heat map": HeatMapPage(self.svc, self.refresh_all),
                "Aggregation": AggregationPage(self.svc, self.refresh_all),
                "Sensitivity": SensitivityPage(self.svc, self.refresh_all),
                "Worth knowing": InformationPage(self.svc, self.refresh_all),
                "What breaks the limit": ReverseStressPage(self.svc, self.refresh_all),
                "Weak links": WeakLinksPage(self.svc, self.refresh_all),
                "Fixed too late": LateFixesPage(self.svc, self.refresh_all),
                "Common causes": CommonCausesPage(self.svc, self.refresh_all),
                "Weight of the experts": ExpertWeightsPage(self.svc, self.refresh_all),
                "Non-monetary": ConsequencesPage(self.svc, self.refresh_all),
                "Owners": OwnersPage(self.svc, self.refresh_all),
                "Controls": ControlsPage(self.svc, self.refresh_all),
                "Insurance": InsurancePage(self.svc, self.refresh_all),
                "Acceptances": AcceptancesPage(self.svc, self.refresh_all),
                "Threats": ThreatsPage(self.svc, self.refresh_all),
                "Incidents": IncidentsPage(self.svc, self.refresh_all),
                "Risk events": RiskEventsPage(self.svc, self.refresh_all),
                "Findings": FindingsPage(self.svc, self.refresh_all),
                "Data": EvidencePage(self.svc, self.refresh_all),
                "Reference data": ReferenceDataPage(self.svc, self.refresh_all),
                "Third parties": ThirdPartyPage(self.svc, self.refresh_all),
                "Dependencies": DependenciesPage(self.svc, self.refresh_all),
                "Drivers": DriversPage(self.svc, self.refresh_all),
                "KRIs": KrisPage(self.svc, self.refresh_all),
                "Scenarios": ScenariosPage(self.svc, self.refresh_all),
                "Appetite": PortfolioPage(self.svc, self.refresh_all),
                "Analysis": AnalysisPage(self.svc, self.refresh_all, defaults),
                "Decisions": DecisionsPage(self.svc, self.refresh_all),
                "Decision log": DecisionLogPage(self.svc, self.refresh_all),
                "Reports": ReportsPage(self.svc, self.refresh_all),
                "Forecast checks": ForecastChecksPage(self.svc, self.refresh_all),
                "Sandboxes": SandboxesPage(self.svc, self.refresh_all, settings, self.open_sandbox),
                "Audit log": AuditPage(self.svc, self.refresh_all), "Users": UsersPage(self.svc, self.refresh_all)}
        self.pages = [made[name] for name in self.PAGES]
        made["Risks by unit"].open_risk = self.open_risk
        for p in self.pages:
            self.stack.addWidget(p)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(20, 14, 20, 10)
        self.demo_banner = QLabel()  # shown on demo data, on every page
        self.demo_banner.setObjectName("DemoBanner")
        self.demo_banner.setWordWrap(True)
        self.demo_banner.setStyleSheet("background: #fef3c7; color: #78350f; border: 1px solid #b45309; "
                                       "border-radius: 6px; padding: 6px 10px; font-weight: 600;")
        body_layout.addWidget(self.demo_banner)
        scroll = QScrollArea()           # bars only where the page shown does not fit the window
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.stack)
        body_layout.addWidget(scroll)
        layout.addWidget(sidebar)
        layout.addWidget(body, 1)
        self.setCentralWidget(central)
        self.nav.currentRowChanged.connect(self._show_page)
        self._names_changed()
        self._build_menu()
        self._build_status()
        self._apply_role()
        self._show_demo()
        self.nav.setCurrentRow(0)

    def _build_sidebar(self) -> QWidget:
        """The dark sidebar: the RiskMesh mark and name, the pages, the version at the bottom."""
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setAttribute(Qt.WA_StyledBackground, True)
        sidebar.setFixedWidth(224)
        column = QVBoxLayout(sidebar)
        column.setContentsMargins(0, 14, 0, 10)
        column.setSpacing(10)
        brand = QHBoxLayout()
        brand.setContentsMargins(16, 0, 12, 4)
        brand.setSpacing(9)
        mark = QLabel()
        mark.setPixmap(brand_pixmap(56))
        mark.setFixedSize(28, 28)
        mark.setScaledContents(True)
        names = QVBoxLayout()
        names.setSpacing(0)
        name = QLabel("RiskMesh")
        name.setObjectName("Brand")
        sub = QLabel("Quantitative ERM")
        sub.setObjectName("BrandSub")
        names.addWidget(name)
        names.addWidget(sub)
        brand.addWidget(mark)
        brand.addLayout(names, 1)
        column.addLayout(brand)
        self.search = QLineEdit()
        self.search.setObjectName("NavSearch")
        self.search.setPlaceholderText("Find a page (Ctrl+K)")
        self.search.setClearButtonEnabled(True)
        self.search.setFocusPolicy(Qt.ClickFocus)        # not where one starts
        around = QHBoxLayout()
        around.setContentsMargins(14, 0, 14, 0)
        around.addWidget(self.search)
        column.addLayout(around)
        self.nav = NavTree(self.GROUPS, self._open_groups(), self._store_open_groups)
        self.nav.setObjectName("Nav")
        column.addWidget(self.nav, 1)
        self.search.textChanged.connect(self.nav.find)
        self.search.returnPressed.connect(self._open_found)
        QShortcut(QKeySequence("Ctrl+K"), self, self._focus_search)
        self.all_pages = QPushButton()
        self.all_pages.setObjectName("AllPages")
        self.all_pages.setFlat(True)
        self.all_pages.setCursor(Qt.PointingHandCursor)
        self.all_pages.clicked.connect(lambda: self._choose_pages(not self.showing_all))
        column.addWidget(self.all_pages)
        self._show_pages(self._all_pages())
        footer = QLabel(f"Version {__version__}")
        footer.setObjectName("SidebarFooter")
        footer.setContentsMargins(18, 0, 0, 0)
        column.addWidget(footer)
        return sidebar

    # -- navigation / refresh ------------------------------------------------

    def _open_groups(self) -> list:
        """The groups open in the sidebar: as the user left them, else the first ones."""
        from PySide6.QtCore import QSettings
        stored = QSettings("RiskMesh", "RiskMesh").value("sidebar/open")
        if isinstance(stored, str):
            names = {title for title, _ in self.GROUPS} | {p[0] for _, pages in self.GROUPS for p in pages
                                                           if isinstance(p, tuple)}
            return [g for g in stored.split("|") if g in names]
        return list(self.OPEN_GROUPS)

    def _show_pages(self, everything: bool) -> None:
        """Every page in the sidebar, or the usual ones."""
        self.showing_all = everything
        self.nav.show_only(None if everything else [self.PAGES.index(p) for p in self.USUAL], self._open_groups())
        self.search.clear()
        self.all_pages.setText(tr("Show fewer pages") if everything else tr("Show all pages"))

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def _open_found(self) -> None:
        """Enter in the search: to the first page found, and the menu as it was."""
        row = self.nav.first_found() if self.search.text().strip() else -1
        if row >= 0:
            self.search.clear()
            self.nav.setCurrentRow(row)

    def open_page(self, name: str) -> None:
        self.nav.setCurrentRow(self.PAGES.index(name))

    def open_risk(self, risk_id: str) -> None:
        """One risk on the Risks page, whatever was searched for there."""
        page = self.pages[self.PAGES.index("Risks")]
        page.search.clear()
        page.unit.setCurrentIndex(0)
        self.open_page("Risks")
        for i in range(page.table.rowCount()):
            if page.table.item(i, 0).data(Qt.UserRole) == risk_id:
                page.table.selectRow(i)
                page.table.scrollToItem(page.table.item(i, 0))
                return

    def _choose_pages(self, everything: bool) -> None:
        self._show_pages(everything)
        self._store_all_pages(everything)

    def _all_pages(self) -> bool:
        """Whether the user has chosen to see every page (kept on this computer)."""
        from PySide6.QtCore import QSettings
        return QSettings("RiskMesh", "RiskMesh").value("sidebar/all") == "yes"

    def _store_all_pages(self, everything: bool) -> None:
        from PySide6.QtCore import QSettings
        QSettings("RiskMesh", "RiskMesh").setValue("sidebar/all", "yes" if everything else "no")

    def _store_open_groups(self, groups: list) -> None:
        from PySide6.QtCore import QSettings
        QSettings("RiskMesh", "RiskMesh").setValue("sidebar/open", "|".join(groups))

    def _names_changed(self) -> None:
        """People's own names are kept as they are when the application is in another language."""
        from . import i18n
        if i18n.language() != "en":
            i18n.own_names(self._own_names)

    def _own_names(self) -> set:
        # not the thousands of scan results, nor the copies in closed periods
        kinds = [cls for cls in ENTITY_TYPES if cls not in (PeriodFact, Vulnerability)]
        return {name for cls in kinds for field in ("name", "title") if field in cls.__dataclass_fields__
                for entity in self.svc.repo.list(cls) if (name := getattr(entity, field))}

    def _show_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        guarded(self, self.pages[index].refresh)

    def refresh_all(self) -> None:
        """After a change: refresh the visible page now; others refresh when opened."""
        self._names_changed()
        self._show_demo()  # an import or loading an example can change it
        self._show_syncs()
        guarded(self, self.stack.currentWidget().refresh)

    def _show_demo(self) -> None:
        """Demo data, and a sandbox, say so on every page and in the title bar."""
        notice = self.svc.demo_notice()
        temporary = self.svc.sandbox_notice()
        lines = ([notice + "  ·  Help > Guided tour shows what to look at."] if notice else []) + (
            [temporary] if temporary else [])
        self.demo_banner.setText("\n".join(lines))
        self.demo_banner.setVisible(bool(lines))
        self.setWindowTitle(self.base_title + (" - DEMO DATA" if notice else "") + (" - SANDBOX" if temporary else ""))
        if hasattr(self, "tour_action"):
            self.tour_action.setEnabled(bool(notice))

    def show_tour(self) -> None:
        """The guided tour: the steps worked out from the demo data; double-click one to go there."""
        steps = guarded(self, self.svc.demo_tour) or []
        dialog = QDialog(self)
        dialog.setWindowTitle("Guided tour of the demo data")
        dialog.resize(720, 520)
        column = QVBoxLayout(dialog)
        intro = QLabel("What to look at, step by step. Double-click a step to open its page "
                       "(steps marked 'web app' are only in the web app).")
        intro.setWordWrap(True)
        column.addWidget(intro)
        listing = QListWidget()
        listing.setWordWrap(True)
        for n, step in enumerate(steps, 1):
            place = tr(step["gui"] or "web app")
            listing.addItem(f"{n}. {tr(step['title'])}  [{place}]\n{tr(step['text'])}")
        column.addWidget(listing, 1)

        def go(row: int) -> None:
            page = steps[row]["gui"]
            if page in self.PAGES:
                self.nav.setCurrentRow(self.PAGES.index(page))
                dialog.accept()
        listing.itemDoubleClicked.connect(lambda item: go(listing.row(item)))
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        column.addWidget(buttons)
        dialog.exec()

    # -- menus ---------------------------------------------------------------------

    def _build_menu(self) -> None:
        self.admin_actions = []
        self.editor_actions = []
        file_menu = self.menuBar().addMenu("&File")
        for text, slot, shortcut in (("Import from Excel…", self.import_excel, None),
                                     ("Export to Excel…", self.export_excel, None),
                                     (None, None, None),
                                     ("Import data (JSON)…", self.import_json, "Ctrl+I"),
                                     ("Export data (JSON)…", self.export_json, "Ctrl+E"),
                                     ("Anonymise a file…", self.anonymise_file, None),
                                     (None, None, None),
                                     ("Load example data…", self.load_demo, None),
                                     (None, None, None),
                                     ("Switch workspace…", self.switch_workspace, None),
                                     ("Open configuration file…", self.open_config, None),
                                     ("Show configuration", self.show_config, None),
                                     (None, None, None),
                                     ("Exit", self.close, "Ctrl+Q")):
            if text is None:
                file_menu.addSeparator()
                continue
            action = QAction(text, self)
            action.triggered.connect(slot)
            if shortcut:
                action.setShortcut(shortcut)
            if slot in (self.import_json, self.load_demo):
                self.admin_actions.append(action)
            if slot == self.import_excel:
                self.editor_actions.append(action)
            if slot == self.switch_workspace and len(self.settings.workspace_ids()) < 2:
                action.setEnabled(False)  # only the default workspace is configured
            file_menu.addAction(action)
        go_menu = self.menuBar().addMenu("&Go to")      # every page, whatever the sidebar shows
        for group, pages in self.GROUPS:
            menu = go_menu.addMenu(group)
            for page in pages:
                inner = menu.addMenu(page[0]) if isinstance(page, tuple) else menu
                for name in page[1] if isinstance(page, tuple) else [page]:
                    inner.addAction(name).triggered.connect(lambda _=False, to=name: self.open_page(to))
        calc_menu = self.menuBar().addMenu("&Calculation")
        self.full_action = QAction("Simulate dependence while browsing", self)
        self.full_action.setCheckable(True)
        self.full_action.setChecked(self.svc.calculation.get("interactive") == "full")
        self.full_action.setToolTip("On: pages simulate when risks are correlated or drivers vary (slower). "
                                    "Off: exact and fast, the risks as if independent; each page can still "
                                    "simulate with its own 'With dependence' box.")
        self.full_action.toggled.connect(self._set_interactive)
        calc_menu.addAction(self.full_action)
        self.copula_action = QAction("Tail dependence…", self)
        self.copula_action.setToolTip("How correlated risks' worst years come together: the Gaussian copula, "
                                      "the t-copula, and tail stress.")
        self.copula_action.triggered.connect(self.choose_copula)
        calc_menu.addAction(self.copula_action)
        calc_menu.setToolTipsVisible(True)
        help_menu = self.menuBar().addMenu("&Help")
        self.tour_action = QAction("Guided tour of the demo data", self)
        self.tour_action.triggered.connect(self.show_tour)
        help_menu.addAction(self.tour_action)
        about = QAction("About RiskMesh", self)
        about.triggered.connect(lambda: QMessageBox.about(
            self, "RiskMesh", f"<b>RiskMesh {__version__}</b><br>Open source quantitative enterprise risk "
            "management.<br>Apache License 2.0<br><a href='https://github.com/mfalck/riskmesh'>"
            "github.com/mfalck/riskmesh</a>"))
        help_menu.addAction(about)
        language = QAction("Language…", self)
        language.triggered.connect(self.choose_language)
        help_menu.addAction(language)

    def choose_language(self) -> None:
        """Each person's own choice, kept on this computer; it applies from the next start."""
        from PySide6.QtWidgets import QInputDialog

        from . import i18n
        names = list(i18n.LANGUAGES.values())
        current = names.index(i18n.LANGUAGES[i18n.language()])
        name, ok = QInputDialog.getItem(self, i18n.tr("Language"), i18n.tr("Language"), names, current, False)
        if ok:
            code = next(k for k, v in i18n.LANGUAGES.items() if v == name)
            i18n.remember(code)
            QMessageBox.information(self, "RiskMesh", "Language changes when RiskMesh is opened again.")

    def choose_copula(self) -> None:
        """The copula of the calculations (this session; the config sets the start)."""
        from .dialogs import CopulaDialog
        dialog = CopulaDialog(self.svc, self)
        if not dialog.exec():
            return
        try:
            info = self.svc.set_copula(*dialog.values())
        except DomainError as e:
            QMessageBox.warning(self, "RiskMesh", str(e))
            return
        self.statusBar().showMessage(tr(f"Correlated risks are joined by a {info['name']}."), 8000)
        self.refresh_all()

    def _set_interactive(self, full: bool) -> None:
        """How much the pages one clicks through calculate (this session; the config sets the start)."""
        self.svc.calculation = {**self.svc.calculation, "interactive": "full" if full else "exact"}
        for page in self.pages:
            for box in page.findChildren(DependenceBox):
                box.follow(full)
        self.refresh_all()

    def _build_status(self) -> None:
        s = self.settings
        where = s.json_path if s.backend == "json" else s.sql_url if s.backend == "sql" else \
            s.neo4j_uri if s.backend == "neo4j" else "in memory (not saved)"
        cfg = os.path.basename(s.config_file) if s.config_file else "no config file (defaults)"
        role = f" ({self.role})" if self.user is not None else ""
        ws = f"Workspace: <b>{html.escape(s.workspace_title)}</b> &nbsp;|&nbsp; " if len(s.workspace_ids()) > 1 else ""
        label = QLabel(f"{ws}Backend: <b>{s.backend}</b> – {html.escape(str(where))} &nbsp;|&nbsp; Config: {html.escape(cfg)} &nbsp;|&nbsp; "
                       f"User: <b>{html.escape(str(self.svc.actor))}</b>{role}")
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.statusBar().addWidget(label)
        self.sync_label = QLabel()
        self.statusBar().addPermanentWidget(self.sync_label)
        self._show_syncs()

    def _show_syncs(self) -> None:
        """When the copy of ContractMesh's and AssuranceMesh's data was last fetched (riskmesh sync)."""
        from ..services.integration import describe_sync, sync_status
        if not hasattr(self, "sync_label"):
            return
        rows = [] if self.svc.is_sandbox else sync_status(self.svc, self.settings.contractmesh_url,
                                                          self.settings.assurancemesh_url)
        old = [r for r in rows if r["days_ago"] is None or r["days_ago"] > 7]
        parts = [tr(describe_sync(r).split(" by ")[0]) for r in rows]
        self.sync_label.setText(" | ".join(parts))
        self.sync_label.setToolTip("\n".join([*parts, tr("Run `riskmesh sync` to fetch again.")]))
        self.sync_label.setStyleSheet("color: #b45309;" if old else "")
        self.sync_label.setVisible(bool(rows))

    # -- actions -------------------------------------------------------------------

    def import_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import RiskMesh data", "", "JSON (*.json)")
        if not path:
            return
        replace = QMessageBox.question(
            self, "Import", "Replace ALL existing data with the file?\n\nYes = replace, No = merge by id",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.No)
        if replace == QMessageBox.Cancel:
            return

        def do_import():
            raw = files.read_at_most(path, files.MAX_IMPORT_BYTES)
            source = f"import:{os.path.basename(path)}:sha256:{hashlib.sha256(raw).hexdigest()}"
            with self.svc.context(source=source):
                return self.svc.import_data(jsonfile.loads_object(raw), replace=replace == QMessageBox.Yes)
        counts = guarded(self, do_import)
        if counts:
            QMessageBox.information(self, "Import", "Imported: " + ", ".join(
                f"{v} {tr(k.replace('_', ' '))}" for k, v in counts.items()))
            self.refresh_all()

    def export_excel(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export to Excel", "riskmesh.xlsx", "Excel workbook (*.xlsx)")
        if path:
            def do_export():
                with open(path, "wb") as f:
                    f.write(self.svc.export_excel())
                return True
            if guarded(self, do_export):
                self.statusBar().showMessage(tr(f"Workbook written to {path}"), 5000)

    def import_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import from Excel", "", "Excel workbook (*.xlsx)")
        if not path:
            return
        replace = False
        if self.role == "admin":
            answer = QMessageBox.question(
                self, "Import from Excel", "Delete stored rows that are missing from a sheet (replace)?\n\n"
                "No = merge: add and update rows, keep everything else.",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.No)
            if answer == QMessageBox.Cancel:
                return
            replace = answer == QMessageBox.Yes
        content = guarded(self, lambda: files.read_at_most(path, files.MAX_UPLOAD_BYTES))
        if content is None:
            return
        preview = guarded(self, lambda: self.svc.import_excel(content, replace=replace, dry_run=True))
        if not preview:
            return
        rows = [f"<tr><td>{tr(k.replace('_', ' '))}</td><td align=right>{c['created']}</td>"
                f"<td align=right>{c['updated']}</td><td align=right>{c['unchanged']}</td>"
                f"<td align=right>{c['removed']}</td></tr>" for k, c in preview["changes"].items()]
        total = sum(c["created"] + c["updated"] + c["removed"] for c in preview["changes"].values())
        table = ("<table cellspacing=6><tr><th align=left>Sheet</th><th>New</th><th>Changed</th><th>Same</th>"
                 "<th>Removed</th></tr>" + "".join(rows) + "</table>")
        if not total:
            QMessageBox.information(self, "Import from Excel", "The workbook matches the stored data." + table)
            return
        if QMessageBox.question(self, "Import from Excel", f"Store these {total} changes?" + table) != QMessageBox.Yes:
            return
        source = f"excel:{os.path.basename(path)}:sha256:{hashlib.sha256(content).hexdigest()}"

        def do_import():
            with self.svc.context(source=source):
                return self.svc.import_excel(content, replace=replace)
        if guarded(self, do_import):
            self.statusBar().showMessage(tr("Workbook imported (recorded in the audit log)"), 5000)
            self.refresh_all()

    def anonymise_file(self) -> None:
        """A data export or an assessment sheet made anonymous before it is shared (docs/ANONYMISE.md)."""
        from PySide6.QtWidgets import QFileDialog

        from ..services import anonymize as an
        path, _ = QFileDialog.getOpenFileName(self, "Anonymise a file", "",
                                              "Data export or sheet (*.json *.xlsx)")
        if not path:
            return
        base, kind = os.path.splitext(path)
        kind = kind.lower()
        if kind not in (".json", ".xlsx"):
            QMessageBox.warning(self, "Anonymise a file", "Choose a data export (.json) or a sheet (.xlsx).")
            return
        out, _ = QFileDialog.getSaveFileName(self, "Save the anonymous copy", f"{base}-anonymous{kind}",
                                             f"*{kind}")
        if not out:
            return
        if os.path.abspath(out) == os.path.abspath(path):
            QMessageBox.warning(self, "Anonymise a file", "Save the anonymous copy next to the original, not over it.")
            return
        names = an.Pseudonyms()
        try:
            with open(path, "rb") as f:
                content = f.read()
            factor = an.random_factor()
            if kind == ".json":
                result = json.dumps(an.anonymise_export(json.loads(content.decode("utf-8")), factor, names),
                                    indent=1).encode("utf-8")
            else:
                result = an.anonymise_workbook(content, factor, names)
            with open(out, "wb") as f:
                f.write(result)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
            QMessageBox.warning(self, "Anonymise a file", f"Could not read the file: {e}")
            return
        key = os.path.splitext(out)[0] + "-key.csv"
        answer = QMessageBox.question(
            self, "Anonymise a file",
            f"Saved with {len(names.by_text)} texts replaced and the amounts multiplied by a factor that is not "
            f"shown.\n\nAlso save the key (which pseudonym was which) as {os.path.basename(key)}? Keep it "
            "yourself: it undoes the anonymisation.")
        if answer == QMessageBox.Yes:
            from . import i18n
            with open(key, "w", encoding="utf-8-sig", newline="") as f:      # with BOM, so Excel shows æøå
                f.write(an.key_file(names, danish_excel=i18n.language() == "da"))
        kept = an.kept(names)
        QMessageBox.information(
            self, "Anonymise a file",
            ("Kept as they are (fixed values and single words). Check that none of them identifies you:\n\n"
             + ", ".join(kept) + "\n\n" if kept else "")
            + "Open the result and look through it before you share it.")

    def export_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export RiskMesh data", "riskmesh-export.json", "JSON (*.json)")
        if path:
            def do_export():
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(self.svc.export_data(), f, indent=2, ensure_ascii=False)
                return True
            if guarded(self, do_export):
                self.statusBar().showMessage(tr(f"Exported to {path}"), 5000)

    def load_demo(self) -> None:
        labels = [f"{name}: {tr(text)}" for name, (_, text) in DATASETS.items()]
        choice, ok = QInputDialog.getItem(self, "Load example data", "Example organisation:", labels, 0, False)
        if not ok:
            return
        name = choice.split(":", 1)[0]
        if QMessageBox.warning(self, "Load example data", "This deletes ALL data in this workspace, including the "
                               f"audit log, and loads the invented example organisation '{name}', marked as demo "
                               "data. It is refused if the workspace holds real data: use a workspace of its own. "
                               "Continue?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        progress = QProgressDialog("Loading the example data…", "", 0, 0, self)
        progress.setWindowTitle("Load example data")
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.show()

        def report(text: str) -> None:
            progress.setLabelText(tr(text + "…"))
            QApplication.processEvents()
        try:
            loaded = guarded(self, lambda: seed_dataset(self.svc, name, progress=report) or True)
        finally:
            progress.close()
        self.refresh_all()
        if loaded and self.svc.is_demo:
            self.statusBar().showMessage(tr("Demo data loaded. Help > Guided tour shows what to look at."), 10000)

    def _apply_role(self) -> None:
        """Viewers see everything but cannot change it; data-wide actions need admin."""
        can_edit = self.role in ("editor", "admin")
        for page in self.pages:
            page.can_edit = can_edit
            page.is_admin = self.role == "admin"
            if hasattr(page, "role"):
                page.role = self.role if self.user is not None else None
            if hasattr(page, "user"):
                page.user = self.user
            for b in page.edit_buttons:
                b.setEnabled(can_edit)
        for action in self.admin_actions:
            action.setEnabled(self.role == "admin")
        for action in self.editor_actions:
            action.setEnabled(can_edit)
        for page in self.pages:
            for b in getattr(page, "admin_buttons", []):
                b.setEnabled(self.role == "admin")

    def open_config(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open riskmesh.toml", "", "RiskMesh config (*.toml)")
        if not path:
            return
        settings = guarded(self, lambda: load_settings(path))
        if settings:
            new = open_window(settings, self)
            if new:
                new.show()
                self._replacement = new  # keep a reference
                self.close()

    def switch_workspace(self) -> None:
        """Open another workspace in a new window (its own data, users and audit log)."""
        info = self.settings.workspace_info()
        labels = [f"{w['title']} ({w['id']})" for w in info]
        current = next((i for i, w in enumerate(info) if w["id"] == self.settings.workspace), 0)
        choice, ok = QInputDialog.getItem(self, "Switch workspace", "Workspace:", labels, current, False)
        if not ok or labels.index(choice) == current:
            return
        new = open_window(self.settings.for_workspace(info[labels.index(choice)]["id"]), self)
        if new:
            new.show()
            self._replacement = new  # keep a reference
            self.close()

    def open_sandbox(self, slug: str) -> None:
        """A sandbox of this workspace in a window of its own, marked as a sandbox on every page."""
        settings = guarded(self, lambda: self.settings.for_workspace(f"{self.settings.workspace}~{slug}"))
        if settings is None:
            return
        window = guarded(self, lambda: open_window(settings, self))
        if window:
            window.show()
            self._sandbox_windows = [*getattr(self, "_sandbox_windows", []), window]  # keep a reference

    def show_config(self) -> None:
        lines = [f"<tr><td>{html.escape(str(k))}</td><td><b>{html.escape(str(v))}</b></td></tr>"
                 for k, v in self.settings.public().items()]
        QMessageBox.information(self, "Configuration", "<table>" + "".join(lines) + "</table>")

    def closeEvent(self, event) -> None:
        for page in self.pages:
            page.background.stop()
        self.svc.repo.close()
        super().closeEvent(event)


def open_window(settings: Settings, parent=None) -> Optional[MainWindow]:
    """
    Opens the service and, when login is enabled, asks for a local RiskMesh
    account first. Note: the desktop app works directly on the database, so
    the login decides who is recorded in the audit log and what the window
    allows - it does not protect a database file the user can open anyway.
    Returns None if the user cancels.
    """
    svc = make_service(settings, source="gui")
    user = None
    if settings.auth_mode != "none":
        if not [u for u in svc.list_users() if u.auth_source == "local" and u.active]:
            QMessageBox.warning(parent, "RiskMesh", "Login is enabled, but there is no local RiskMesh account.\n\n"
                                "Create one with:  riskmesh users create-admin <name>\n"
                                "(Single sign-on accounts can only be used in the web app.)")
            svc.repo.close()
            return None
        dialog = LoginDialog(svc, parent)
        if not dialog.exec():
            svc.repo.close()
            return None
        user = dialog.user
    return MainWindow(settings, svc, user)


def create_window(settings: Optional[Settings] = None) -> MainWindow:
    return MainWindow(settings or load_settings())
