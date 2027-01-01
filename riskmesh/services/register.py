"""
The risk register for reading: one row per risk with its description, owner, controls, expected loss
and percentiles, and 1-5 scores, as Excel, CSV or data, in English or Danish.

Every figure comes from one stored analysis run (before and after controls), so the run's number and
fingerprint say exactly what the register was made from and the run can be recalculated. The total is
the run's own total, never a sum of the rows' percentiles. When only some risks of the scope are
chosen there is no calculated total for them: their expected losses are added up (which is valid) and
the percentiles are left empty.

It is for reading. The workbook carries a mark, and domain/xlsx.py refuses to open a
workbook that has it, so figures changed in it cannot come back as estimates by mistake.
"""

import hashlib
import io
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from ..domain import methods, xlsx
from ..domain.branding import excel_logo
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import BusinessUnit, Control, Person, Risk
from .core import ServiceCore, _package_version
from .management_report import LANGUAGES, REPORT_TRIALS, Formatter
from .spreadsheet import CsvWriter, append_row, set_value

if TYPE_CHECKING:
    from ..domain.branding import Logo

FORMATS = ("xlsx", "csv")
MONEY = ("inherent_expected_loss", "residual_expected_loss", "p50", "p80", "p90")
SCORES = ("likelihood", "consequence", "score")
# the columns of the CSV file and of the data: stable, for reporting tools
CSV_COLUMNS = ("row", "number", "id", "name", "description", "unit_number", "unit", "owner", "category", "controls",
               *MONEY, *(f"{when}_{what}" for when in ("inherent", "residual") for what in SCORES),
               "method", "converted_from_score", "currency", "run", "fingerprint", "made",
               "chance_a_year", "cost_when_it_happens")
LEVEL_FILL = {"LOW": "D5F5E3", "MEDIUM": "FCF3CF", "HIGH": "FAD7A0", "CRITICAL": "F5B7B1"}

TEXT: Dict[str, Dict[str, str]] = {
    "title": {"en": "Risk register", "da": "Risikoregister"},
    "readme": {"en": "Read me", "da": "Læs mig"},
    "whole": {"en": "the whole organisation", "da": "hele organisationen"},
    "chosen": {"en": "{}, {} chosen risks", "da": "{}, {} udvalgte risici"},
    "about": {"en": "Made {} · {} risks · amounts in {} a year · run #{}",
              "da": "Lavet {} · {} risici · beløb i {} pr. år · kørsel nr. {}"},
    "uncounted": {"en": "effect not in the figures", "da": "virkning ikke regnet med"},
    "add_up": {"en": "P50, P80 and P90 cannot be added up: the total has its own, from the same run.",
               "da": "P50, P80 og P90 kan ikke lægges sammen: totalen har sine egne, fra samme kørsel."},
    "add_up_chosen": {"en": "P50, P80 and P90 cannot be added up, so the chosen risks have no total of them.",
                      "da": "P50, P80 og P90 kan ikke lægges sammen, så de udvalgte risici har ingen total for dem."},
    "head": {"en": "No.|Risk|Description|Department|Owner|Category|Controls|Chance a year after controls|"
                   "Cost when it happens|Expected loss before controls|"
                   "Expected loss after controls|P50 after controls|P80 after controls|P90 after controls|"
                   "Likelihood before|Consequence before|Score before|Likelihood after|Consequence after|Score after|"
                   "Assessed with|Reference",
             "da": "Nr.|Risiko|Beskrivelse|Afdeling|Ejer|Kategori|Kontroller|Chance om året efter kontroller|"
                   "Pris, når det sker|Forventet tab før kontroller|"
                   "Forventet tab efter kontroller|P50 efter kontroller|P80 efter kontroller|P90 efter kontroller|"
                   "Sandsynlighed før|Konsekvens før|Score før|Sandsynlighed efter|Konsekvens efter|Score efter|"
                   "Vurderet med|Reference"},
    "total": {"en": "Total (from the run)", "da": "Total (fra kørslen)"},
    "total_chosen": {"en": "The chosen risks together", "da": "De udvalgte risici tilsammen"},
    "no_owner": {"en": "NO OWNER", "da": "INGEN EJER"},
    "quantitative": {"en": "Entered directly", "da": "Indtastet direkte"},
    "converted": {"en": "converted from a score", "da": "omregnet fra en score"},
    "status_PLANNED": {"en": "planned", "da": "planlagt"},
    "status_IN_PROGRESS": {"en": "in progress", "da": "i gang"},
    "status_RETIRED": {"en": "retired", "da": "udgået"},
    "demo": {"en": "DEMO DATA: invented figures.", "da": "DEMODATA: opdigtede tal."},
    "sandbox": {"en": "SANDBOX: a temporary analysis, not the overall risk picture.",
                "da": "SANDKASSE: en midlertidig analyse, ikke det samlede risikobillede."},
    "r_scope": {"en": "Covers", "da": "Dækker"},
    "r_made": {"en": "Made", "da": "Lavet"},
    "r_by": {"en": "by", "da": "af"},
    "r_currency": {"en": "Currency", "da": "Valuta"},
    "r_run": {"en": "Run", "da": "Kørsel"},
    "r_fingerprint": {"en": "Fingerprint", "da": "Fingeraftryk"},
    "r_method": {"en": "Calculation", "da": "Beregning"},
    "analytic": {"en": "Calculated without simulation, from estimates, which are judgements",
                 "da": "Beregnet uden simulering, ud fra estimater, som er skøn"},
    "monte_carlo": {"en": "Simulated, {} years", "da": "Simuleret, {} år"},
    "dep_none": {"en": "the risks do not depend on each other", "da": "risiciene afhænger ikke af hinanden"},
    "dep_on": {"en": "the dependence between the risks is included", "da": "afhængigheden mellem risiciene er med"},
    "dep_off": {"en": "as if the risks were independent, which they are not: bad years are worse than shown",
                "da": "som om risiciene var uafhængige, hvilket de ikke er: dårlige år er værre end vist"},
    "how": {"en": "How to read it", "da": "Sådan læses det"},
    "notes": {
        "en": "Chance a year is the chance of at least one event in a year, and cost when it happens is that of a typical "
              "event, both after controls.|"
              "Expected loss is the average over many years. It can be added up.|"
              "P50 is a typical year: half of the years cost this or less. "
              "A percentile is 0 when the risk happens more rarely than that.|"
              "P80: 1 year in 5 costs more. P90 is a bad year: 1 year in 10 costs more.|"
              "P50, P80 and P90 cannot be added up, because the risks do not all have their bad year at once.|"
              "The scores are on the scale 1-5 and are derived from the figures. Before and after mean before and after "
              "controls.|"
              "A control without a status in brackets is implemented.|"
              "This workbook is for reading. RiskMesh refuses to import it: change the risks in RiskMesh.",
        "da": "Chance om året er chancen for mindst én hændelse på et år, og prisen, når det sker, er for en typisk hændelse. Begge "
              "er efter kontroller.|"
              "Forventet tab er gennemsnittet over mange år. Det kan lægges sammen.|"
              "P50 er et typisk år: halvdelen af årene koster dette eller mindre. "
              "En percentil er 0, når risikoen sker sjældnere end det.|"
              "P80: 1 ud af 5 år koster mere. P90 er et dårligt år: 1 ud af 10 år koster mere.|"
              "P50, P80 og P90 kan ikke lægges sammen, fordi risiciene ikke alle har deres dårlige år på én gang.|"
              "Scorerne er på skalaen 1-5 og er udledt af tallene. Før og efter betyder før og efter kontroller.|"
              "En kontrol uden status i parentes er implementeret.|"
              "Regnearket er til læsning. RiskMesh afviser at importere det: ret risiciene i RiskMesh."},
}


class RegisterFormatter(Formatter):
    texts = TEXT


class RiskRegister(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def demo_notice(self) -> Optional[str]: ...
        def logo(self) -> Optional["Logo"]: ...
        def sandbox_notice(self) -> Optional[str]: ...
        @property
        def currency_code(self) -> str: ...
        def _graph(self) -> Dict[str, Any]: ...
        def uncounted_controls(self) -> List[Dict[str, Any]]: ...
        def _scoped_risks(self, scope: Optional[str]) -> List[Risk]: ...
        def analysis_fingerprint(self, params: Dict[str, Any]) -> str: ...
        def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                       full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]: ...
        def get_business_unit(self, unit_id: str) -> BusinessUnit: ...
        def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        def run_analysis(self, mode: str = "compare", engine: str = "analytic", n_trials: int = 10_000,
                         seed: Optional[int] = 42, residual: bool = True, unit_id: Optional[str] = None,
                         use_cache: bool = True, label: Optional[str] = None,
                         vary_drivers: bool = False) -> Dict[str, Any]: ...

    def register_scope(self, unit_id: Optional[str] = None, risk_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """What a register would include, without calculating anything: shown before it is saved."""
        unit = self.get_business_unit(unit_id) if unit_id else None
        risks = self._scoped_risks(unit_id)
        chosen = None if risk_ids is None else set(risk_ids)
        if chosen is not None:
            missing = chosen - {r.id for r in risks}
            if missing:
                raise ValidationError(f"{len(missing)} of the chosen risks are not in "
                                      f"{unit.name if unit else 'the workspace'}.")
            if chosen == {r.id for r in risks}:   # all of them: then the run's total is theirs
                chosen = None
            else:
                risks = [r for r in risks if r.id in chosen]
        if not risks:
            raise ValidationError("There are no risks to show.")
        return {"unit_id": unit_id or None, "unit": unit.name if unit else None, "risk_ids": [r.id for r in risks],
                "count": len(risks), "partial": chosen is not None}

    def risk_register(self, unit_id: Optional[str] = None, risk_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """The register as data: `risks` (one row each, the largest expected loss first), `total` and `run`."""
        for _ in range(3):
            scope = self.register_scope(unit_id, risk_ids)
            engine, note, vary = self.engine_for("reports", unit_id)
            report = self.run_analysis("compare", engine, REPORT_TRIALS, 42, unit_id=unit_id, vary_drivers=vary)
            run = report["run"]
            rows = self._register_rows(scope, report)
            if rows is not None and self.analysis_fingerprint(run["params"]) == run["fingerprint"]:
                break
        else:
            raise ConflictError("The data was changed while the register was made. Try again.")
        before, after = report["inherent"]["total"], report["residual"]["total"]
        total: Dict[str, Any] = {"inherent_expected_loss": before["mean"], "residual_expected_loss": after["mean"],
                                 **{p: after[p] for p in ("p50", "p80", "p90")}}
        if scope["partial"]:  # expected losses add up; percentiles do not
            total = {k: sum(r[k] for r in rows) if k.endswith("expected_loss") else None for k in total}
        out = {"scope": {k: scope[k] for k in ("unit_id", "unit", "count", "partial")},
               "risks": rows, "total": total, "currency": self.currency_code, "made": date.today().isoformat(),
               "made_by": self.actor, "version": _package_version(),
               "run": {"id": run["id"], "number": run["number"], "fingerprint": run["fingerprint"], "engine": engine,
                       "n_trials": REPORT_TRIALS if engine == "monte_carlo" else None, "dependence": note}}
        for key, notice in (("demo_notice", self.demo_notice()), ("sandbox_notice", self.sandbox_notice())):
            if notice:
                out[key] = notice
        return out

    def _register_rows(self, scope: Dict[str, Any], report: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        """One row per risk in the scope; None if the run does not have one of them (it was just added)."""
        before = {r["id"]: r for r in report["inherent"]["risks"]}
        after = {r["id"]: r for r in report["residual"]["risks"]}
        stored = {r.id: r for r in self.repo.list(Risk)}
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        people = {p.id: p for p in self.repo.list(Person)}
        controls: Dict[str, List[Dict[str, str]]] = {}
        for c in sorted(self.repo.list(Control), key=lambda c: c.name):
            for rid in c.risk_ids:
                controls.setdefault(rid, []).append({"id": c.id, "name": c.name, "status": c.implementation_status})
        graph = self._graph()
        uncounted = {(r["risk_id"], c["id"]) for r in self.uncounted_controls() for c in r["controls"]}
        rows = []
        for rid in scope["risk_ids"]:
            if rid not in before or rid not in after or rid not in stored:
                return None
            risk = stored[rid]
            unit, owner = units.get(risk.business_unit_id), people.get(risk.owner_id or "")
            scores = self.risk_scores(risk, graph)
            left = scores["residual"]
            row: Dict[str, Any] = {
                "id": rid, "name": risk.name, "description": risk.description, "unit": unit.name if unit else None,
                "unit_number": (unit.code or unit.number) if unit else None, "owner": owner.name if owner else None,
                "category": risk.category, "controls": [{"name": c["name"], "status": c["status"], "counted": (rid, c["id"]) not in uncounted}
                                                     for c in controls.get(rid, [])],
                "chance_a_year": left["annual_probability"], "cost_when_it_happens": left["typical_event_loss"],
                "inherent_expected_loss": before[rid]["mean"], "residual_expected_loss": after[rid]["mean"],
                **{p: after[rid][p] for p in ("p50", "p80", "p90")}}
            for when in ("inherent", "residual"):
                s = scores[when]
                row.update({f"{when}_likelihood": s["likelihood"], f"{when}_consequence": s["impact"],
                            f"{when}_score": s["score"], f"{when}_level": s["level"]})
            row.update(method=risk.method, converted_from_score=bool((risk.sheet_source or {}).get("from_score")))
            rows.append(row)
        rows.sort(key=lambda r: (-r["residual_expected_loss"], r["name"], r["id"]))
        return [{"number": n, **r} for n, r in enumerate(rows, start=1)]

    # -- files ---------------------------------------------------------------------------------------

    def export_register(self, kind: str = "xlsx", unit_id: Optional[str] = None,
                        risk_ids: Optional[Sequence[str]] = None, language: str = "en",
                        danish_excel: bool = False) -> bytes:
        """The register as an Excel workbook or a CSV file (danish_excel: one that opens in columns there, see CsvWriter).
        Each one is recorded in the audit log."""
        if kind not in FORMATS:
            raise ValidationError(f"format must be {' or '.join(FORMATS)}.")
        if language not in LANGUAGES:
            raise ValidationError(f"language must be one of {', '.join(LANGUAGES)}.")
        if danish_excel and kind != "csv":
            raise ValidationError("danish_excel is for CSV: an Excel workbook opens in columns everywhere.")
        d = self.risk_register(unit_id, risk_ids)
        content = self._register_workbook(d, language) if kind == "xlsx" else self._register_csv(d, danish_excel)
        self._record_register(d, kind, hashlib.sha256(content).hexdigest())
        return content

    def _record_register(self, d: Dict[str, Any], kind: str, file_hash: str) -> None:
        scope = d["scope"]
        what = f"risk register ({kind}): {scope['count']} " + ("chosen " if scope["partial"] else "") + "risks, " + \
            (scope["unit"] or "the whole organisation") + f", run #{d['run']['number']}"
        self._audit("EXPORT", "risk_register", None, what,
                    changes={"unit_id": [None, scope["unit_id"]], "fingerprint": [None, d["run"]["fingerprint"]],
                             "file_sha256": [None, file_hash]})

    @staticmethod
    def _scope_name(f: Formatter, d: Dict[str, Any]) -> str:
        name = d["scope"]["unit"] or f.t("whole")
        return f.t("chosen", name, d["scope"]["count"]) if d["scope"]["partial"] else name

    @staticmethod
    def _method_name(f: Formatter, row: Dict[str, Any]) -> str:
        if row["method"] == methods.QUANTITATIVE:
            name = f.t("quantitative")
        else:
            try:
                name = methods.get(row["method"]).label.split(" (")[0]
            except ValueError:  # a method whose plugin is not installed here
                name = row["method"]
        return f"{name} ({f.t('converted')})" if row["converted_from_score"] else name

    def _register_workbook(self, d: Dict[str, Any], language: str) -> bytes:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        f = RegisterFormatter(language, d["currency"])
        wb = Workbook()
        self._register_readme(wb.active, d, f)
        ws = wb.create_sheet(f.t("title"))
        heading, muted = Font(bold=True, size=14), Font(italic=True, color="595959")
        top = Alignment(vertical="top", wrap_text=True)
        append_row(ws, [f"{f.t('title')}: {self._scope_name(f, d)}"])
        append_row(ws, [f.t("about", d["made"], d["scope"]["count"], d["currency"], d["run"]["number"])])
        append_row(ws, [f.t("add_up_chosen" if d["scope"]["partial"] else "add_up")])
        ws["A1"].font, ws["A2"].font, ws["A3"].font = heading, muted, muted
        notices = [f.t(k) for k in ("demo", "sandbox") if d.get(f"{k}_notice")]
        for text in notices:
            append_row(ws, [text])
            ws.cell(row=ws.max_row, column=1).font = Font(bold=True, color="B45309")
        head = ws.max_row + 2
        columns = f.t("head").split("|")
        widths = (6, 34, 46, 24, 20, 16, 40, 14, 16, 16, 16, 14, 14, 14, *([13] * 6), 24, 12)
        for i, (text, width) in enumerate(zip(columns, widths), start=1):
            cell = ws.cell(row=head, column=i)
            set_value(cell, text)
            cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1E3A5F")
            cell.alignment = top
            ws.column_dimensions[get_column_letter(i)].width = width
        for row in d["risks"]:
            unit = " – ".join(x for x in (row["unit_number"], row["unit"]) if x)
            controls = "\n".join(c["name"] + (f" ({f.t('status_' + c['status'])})" if f"status_{c['status']}" in TEXT
                                              else "") + ("" if c["counted"] else f" ({f.t('uncounted')})")
                                 for c in row["controls"])
            append_row(ws, [row["number"], row["name"], row["description"], unit, row["owner"] or f.t("no_owner"),
                            row["category"], controls or None, row["chance_a_year"], row["cost_when_it_happens"], *(row[k] for k in MONEY),
                            *(row[f"{when}_{what}"] for when in ("inherent", "residual") for what in SCORES),
                            self._method_name(f, row), row["id"][:8]])
            here = ws.max_row
            for cell in ws[here]:
                cell.alignment = top
            for column, when in ((17, "inherent"), (20, "residual")):
                fill = LEVEL_FILL.get(str(row[f"{when}_level"]).upper())
                if fill:
                    ws.cell(row=here, column=column).fill = PatternFill("solid", fgColor=fill)
        last = ws.max_row
        total = last + 2   # apart from the rows, so that sorting and filtering them leaves it alone
        set_value(ws.cell(row=total, column=2), f.t("total_chosen" if d["scope"]["partial"] else "total"))
        for i, k in enumerate(MONEY, start=10):
            set_value(ws.cell(row=total, column=i), d["total"][k])
        for i in range(1, len(columns) + 1):
            cell = ws.cell(row=total, column=i)
            cell.font, cell.border = Font(bold=True), Border(top=Side(style="medium"))
        for cells in ws.iter_rows(min_row=head + 1, max_row=total, min_col=8, max_col=14):
            cells[0].number_format = "0%" if (cells[0].value or 0) >= 0.095 else "0.0%"
            for cell in cells[1:]:
                cell.number_format = "#,##0"
        end = get_column_letter(len(columns))
        ws.auto_filter.ref = f"A{head}:{end}{last}"
        ws.freeze_panes = f"C{head + 1}"
        ws.page_setup.orientation, ws.page_setup.paperSize = "landscape", ws.PAPERSIZE_A3
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_title_rows = f"{head}:{head}"
        wb.active = 1   # it opens on the register; what it rests on is the sheet before it
        wb.worksheets[0].sheet_view.tabSelected = False
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def _register_readme(self, ws: Any, d: Dict[str, Any], f: Formatter) -> None:
        from openpyxl.styles import Alignment, Font

        run = d["run"]
        note = run["dependence"]
        how = f.t("analytic") if run["engine"] == "analytic" else f.t("monte_carlo", f.number(run["n_trials"]))
        how += "; " + f.t("dep_none" if not note else "dep_off" if note.startswith("Exact, as if") else "dep_on") + "."
        ws.title = f.t("readme")
        append_row(ws, [f"{f.t('title')}: {self._scope_name(f, d)}"])
        ws["A1"].font = Font(bold=True, size=14)
        for key in ("demo", "sandbox"):
            if d.get(f"{key}_notice"):
                append_row(ws, [f.t(key)])
                ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=14, color="B45309")
        append_row(ws, [])
        for label, value in (("r_scope", self._scope_name(f, d)),
                             ("r_made", f"{d['made']} {f.t('r_by')} {d['made_by']}, RiskMesh {d['version']}"),
                             ("r_currency", d["currency"]), ("r_run", f"#{run['number']}"),
                             ("r_fingerprint", run["fingerprint"]), ("r_method", how)):
            append_row(ws, [f.t(label), value])
            ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
            ws.cell(row=ws.max_row, column=2).alignment = Alignment(wrap_text=True, vertical="top")
        append_row(ws, [])
        append_row(ws, [f.t("how")])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
        for line in f.t("notes").split("|"):
            append_row(ws, [None, line])
            ws.cell(row=ws.max_row, column=2).alignment = Alignment(wrap_text=True, vertical="top")
        append_row(ws, [])
        append_row(ws, [None, f"{xlsx.REGISTER_MARK}/1"])
        ws.cell(row=ws.max_row, column=2).font = Font(size=8, color="A6A6A6")
        ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 20, 100
        excel_logo(ws, self.logo(), "D1")

    @staticmethod
    def _register_csv(d: Dict[str, Any], danish_excel: bool = False) -> bytes:
        """The same figures for a reporting tool (UTF-8 with BOM): English column names that stay as they are."""
        buf = io.StringIO()
        writer = CsvWriter(buf, danish_excel)
        marks = [(k, d[f"{k}_notice"]) for k in ("demo", "sandbox") if d.get(f"{k}_notice")]
        names = {"demo": "demo_data", "sandbox": "sandbox"}
        writer.row([*(names[k] for k, _ in marks), *CSV_COLUMNS])
        same = {"currency": d["currency"], "run": d["run"]["number"], "fingerprint": d["run"]["fingerprint"],
                "made": d["made"]}
        rows = [{**r, "row": "risk", "controls": "; ".join(c["name"] for c in r["controls"]),
                 "converted_from_score": "yes" if r["converted_from_score"] else "no"} for r in d["risks"]]
        rows.append({**d["total"], "row": "total"})
        for row in rows:
            writer.row([*(text for _, text in marks), *({**row, **same}.get(c) for c in CSV_COLUMNS)])
        return ("\ufeff" + buf.getvalue()).encode("utf-8")


REGISTER_WRITE_METHODS = ("_record_register",)
