"""
Control frameworks: your own catalogue of controls or requirements (ISO/IEC 27001 Annex A in either
edition, CIS, NIST CSF or an internal one) and how your controls cover it. See docs/FRAMEWORKS.md.

A catalogue is reference data (services/reference.py), so it is checked and shown before it is
stored, archived and kept in versions. The coverage reads the current version of a catalogue and
the references of your controls (Control.iso_refs); it changes no figure.

The statement of applicability is your decision for each catalogue control: it applies (relevant)
or it does not, and why (ApplicabilityDecision, audited like any other change). A relevant control
without a control of yours is a gap; one that is not relevant is not.
"""

import io
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from openpyxl import Workbook
from openpyxl.styles import Font

from ..domain import frameworks as fw
from ..domain import reference as ref
from ..domain.errors import NotFoundError, ValidationError
from ..domain.kri import find_columns, read_table
from ..domain.models import ApplicabilityDecision, Control, Entity, Finding, ImportFile, Person, Risk
from .core import ServiceCore
from .spreadsheet import append_row

OPEN_FINDINGS = ("OPEN", "IN_PROGRESS")
STATUSES = ("covered", "partly", "planned", "none")   # the order a catalogue control's status is told in
MAX_JUSTIFICATION = 2000
# how a statement of applicability says yes and no (compared in lower case, without extra spaces)
YES = {"yes", "y", "ja", "j", "x", "true", "1", "relevant", "applicable", "applies", "included", "in scope",
       "inkluderet", "omfattet", "anvendelig", "gælder", "valgt", "til"}
NO = {"no", "n", "nej", "false", "0", "not relevant", "not applicable", "n/a", "na", "excluded", "out of scope",
      "ikke relevant", "ikke anvendelig", "ekskluderet", "fravalgt", "gælder ikke", "fra"}
SOA_COLUMNS: Dict[str, Sequence[str]] = {
    "id": fw.COLUMNS["id"],
    "applicable": ("applicable", "applicability", "relevant", "relevance", "included", "in scope", "applies",
                   "anvendelig", "relevans", "omfattet", "inkluderet", "valgt", "g lder"),
    "justification": ("justification", "reason", "rationale", "comment", "comments", "why", "begrundelse",
                      "kommentar", "bemærkning", "bem rkning", " rsag", "rsag"),
}


def yes_no(value: Any) -> Optional[bool]:
    """True, False, or None when the cell says neither."""
    if isinstance(value, bool):
        return value
    text = " ".join(str(value if value is not None else "").split()).casefold()
    return True if text in YES else False if text in NO else None


class ControlFrameworks(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _reference_versions(self) -> Dict[Tuple[str, str], List[ImportFile]]: ...
        def import_file_content(self, file_id: str) -> Tuple[str, bytes]: ...
        def _descendant_ids(self, unit_id: str, units: Optional[List[Any]] = None) -> List[str]: ...
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def get_business_unit(self, unit_id: str) -> Any: ...

    def _framework_files(self) -> List[ImportFile]:
        """The current version of each catalogue, by name."""
        current = [v[-1] for (kind, _), v in self._reference_versions().items() if kind == ref.FRAMEWORK]
        return sorted(current, key=lambda f: str(f.options.get("name")).casefold())

    def _framework_controls(self, f: ImportFile) -> List[Dict[str, Any]]:
        data = ref.read(self.import_file_content(f.id)[1])
        return [c for c in data.get("controls") or [] if isinstance(c, dict) and isinstance(c.get("id"), str)]

    @staticmethod
    def _framework_keys(entry: Dict[str, Any]) -> set:
        """What a catalogue control is referred to by: its number and its equivalents."""
        return {fw.key(entry["id"])} | {fw.key(e) for e in entry.get("equivalents") or [] if isinstance(e, str)}

    def control_frameworks(self) -> List[Dict[str, Any]]:
        """The catalogues that are stored: the current version of each."""
        return [{"name": f.options.get("name"), "version": f.options.get("version"), "date": f.received_at,
                 "controls": f.rows, "id": f.id} for f in self._framework_files()]

    def framework_coverage(self, name: Optional[str] = None, unit_id: Optional[str] = None) -> Dict[str, Any]:
        """
        For each control of a catalogue: your controls that refer to it, whether they are in place, the
        risks they act on with their expected loss a year, and the open findings. Also the references of
        your controls that the catalogue does not have (typing errors, or another framework).
        name: the catalogue (default: the only one, or the first by name). unit_id: only the controls of
        that unit and the units below it. Describes only: no figure changes.
        """
        from .decisions import _eal
        files = self._framework_files()
        chosen = self._framework_file(name)
        catalogue = self._framework_controls(chosen)
        decisions = self._decisions(str(chosen.options.get("name")))
        people = {p.id: p.name for p in self.repo.list(Person)}
        elsewhere = {k for f in files if f is not chosen for c in self._framework_controls(f)
                     for k in self._framework_keys(c)}

        units: Optional[List[str]] = None
        if unit_id:
            self.get_business_unit(unit_id)  # NotFound when it is not there
            units = self._descendant_ids(unit_id)
        risks = {r.id: r for r in self.repo.list(Risk)}
        controls = [c for c in self.repo.list(Control) if c.implementation_status != "RETIRED"
                    and (units is None or c.business_unit_id in units
                         or any((risks.get(r) and risks[r].business_unit_id in units) for r in c.risk_ids))]
        acting = [risks[r] for c in controls for r in c.risk_ids if r in risks]
        engine = self.engine_risks(list({r.id: r for r in acting}.values())) if acting else {}
        eal: Dict[str, float] = {}
        for r in acting:
            try:
                eal[r.id] = _eal(engine[r.id])
            except (KeyError, ValueError, TypeError):
                eal[r.id] = 0.0

        by_key: Dict[str, List[Control]] = {}
        refs_of: Dict[str, List[str]] = {}
        for c in controls:
            for written in c.iso_refs:
                by_key.setdefault(fw.key(written), []).append(c)
                refs_of.setdefault(fw.key(written), []).append(written)
        findings = [f for f in self.repo.list(Finding) if f.status in OPEN_FINDINGS]

        def in_place(c: Control) -> float:
            if c.implementation_status == "IMPLEMENTED":
                return 1.0
            if c.implementation_status == "IN_PROGRESS":
                return max(0.0, min(1.0, c.in_place or 0.0))
            return 0.0

        rows: List[Dict[str, Any]] = []
        known = set()
        for entry in catalogue:
            keys = self._framework_keys(entry)
            known |= keys
            mine = list({c.id: c for kk in keys for c in by_key.get(kk, [])}.values())
            # how each control of yours refers to it: by the catalogue's number or by an equivalent
            via = {c.id: sorted({r for r in c.iso_refs if fw.key(r) in keys}) for c in mine}
            best = max((in_place(c) for c in mine), default=0.0)
            if not mine:
                status = "none"
            elif best >= 1.0:
                status = "covered"
            elif best > 0:
                status = "partly"
            else:
                status = "planned"
            risk_ids = list(dict.fromkeys(r for c in mine for r in c.risk_ids if r in risks))
            ids = {c.id for c in mine}
            open_findings = [f for f in findings if f.control_id in ids
                             or (f.iso_control and fw.key(f.iso_control) in keys)]
            d = decisions.get(fw.key(entry["id"]))
            rows.append({
                "id": entry["id"], "title": entry.get("title"), "theme": entry.get("theme"), "status": status,
                "applicable": d.applicable if d else None, "justification": d.justification if d else None,
                "decided_by": people.get(d.decided_by_id or "") if d else None,
                "decided_at": d.decided_at if d else None, "decision_id": d.id if d else None,
                "equivalents": entry.get("equivalents") or [],
                "controls": [{"id": c.id, "name": c.name, "status": c.implementation_status,
                              "references": via[c.id]} for c in mine],
                "risks": [{"id": r, "name": risks[r].name} for r in risk_ids],
                "expected_loss": round(sum(eal.get(r, 0.0) for r in risk_ids), 2),
                "open_findings": len(open_findings)})

        themes: Dict[str, Dict[str, int]] = {}
        for row in rows:
            t = themes.setdefault(row["theme"] or "", dict.fromkeys(STATUSES, 0))
            t[row["status"]] += 1
        # references in another stored catalogue are not typing errors, only not this framework's
        unknown = [{"reference": sorted(set(refs_of[k]))[0],
                    "controls": sorted({c.name for c in by_key[k]})}
                   for k in sorted(by_key) if k not in known and k not in elsewhere]
        counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUSES}
        soa = {"relevant": sum(1 for r in rows if r["applicable"] is True),
               "not_relevant": sum(1 for r in rows if r["applicable"] is False),
               "undecided": sum(1 for r in rows if r["applicable"] is None),
               # relevant, and no control of yours: what the statement of applicability must close
               "gaps": sum(1 for r in rows if r["applicable"] is True and r["status"] == "none"),
               "not_relevant_with_controls": sum(1 for r in rows if r["applicable"] is False and r["controls"]),
               "decisions_without_control_in_catalogue": sorted(
                   d.control for k, d in decisions.items() if k not in {fw.key(r["id"]) for r in rows})}
        return {
            "framework": {"name": chosen.options.get("name"), "version": chosen.options.get("version"),
                          "date": chosen.received_at, "id": chosen.id},
            "frameworks": [f.options.get("name") for f in files],
            "unit_id": unit_id, "controls": len(rows), **counts, "applicability": soa,
            "themes": [{"theme": t or None, **c} for t, c in themes.items()],
            "rows": rows, "unknown_references": unknown,
            "note": "A catalogue control without a control of yours is a gap only when it applies to you: say "
                    "whether it does, and why, in the statement of applicability."}

    def _framework_file(self, name: Optional[str]) -> ImportFile:
        """The current version of the catalogue called name (case does not matter), or the first."""
        files = self._framework_files()
        if not files:
            raise NotFoundError("No control framework is stored yet. Import a catalogue first "
                                "(docs/FRAMEWORKS.md).")
        if not name:
            return files[0]
        chosen = next((f for f in files if str(f.options.get("name")).casefold() == name.strip().casefold()), None)
        if chosen is None:
            raise NotFoundError(f"There is no control framework called {ref.short(name)}. Stored: "
                                f"{ref.several([str(f.options.get('name')) for f in files])}.")
        return chosen

    def _decisions(self, framework: str) -> Dict[str, ApplicabilityDecision]:
        """The statement of applicability of a framework, by the key of the catalogue control."""
        return {fw.key(d.control): d for d in self.repo.list(ApplicabilityDecision)
                if d.framework.casefold() == framework.casefold()}

    # -- the statement of applicability -----------------------------------------------------------

    def _validate_frameworks(self, e: Entity) -> bool:
        if not isinstance(e, ApplicabilityDecision):
            return False
        for field in ("framework", "control"):
            value = getattr(e, field)
            if not isinstance(value, str) or not value.strip() or len(value) > 100:
                raise ValidationError(f"{field} must be a text of at most 100 characters.")
        if not isinstance(e.applicable, bool):
            raise ValidationError("applicable must be true or false.")
        e.justification = " ".join((e.justification or "").split()) or None
        if e.justification and len(e.justification) > MAX_JUSTIFICATION:
            raise ValidationError(f"The justification must be at most {MAX_JUSTIFICATION} characters.")
        if not e.applicable and not e.justification:
            raise ValidationError("Say why the control does not apply: a control left out of the statement of "
                                  "applicability needs a justification.")
        if e.decided_at:
            self._date(e.decided_at, "decided_at")
        if e.decided_by_id:
            self._require(Person, e.decided_by_id, "Person")
        return True

    def set_applicability(self, framework: str, control: str, applicable: bool, justification: Optional[str] = None,
                          decided_by_id: Optional[str] = None,
                          decided_at: Optional[str] = None) -> ApplicabilityDecision:
        """
        Whether a catalogue control applies to you, and why (required when it does not). The control must
        be in the current version of the catalogue. A new decision replaces the one before it; the audit
        log keeps both.
        """
        f = self._framework_file(framework)
        name = str(f.options.get("name"))
        entry = next((c for c in self._framework_controls(f) if fw.key(c["id"]) == fw.key(control)), None)
        if entry is None:
            raise NotFoundError(f"{ref.short(control)} is not a control of {name}.")
        values = {"framework": name, "control": entry["id"], "applicable": bool(applicable),
                  "justification": justification, "decided_by_id": decided_by_id or None,
                  "decided_at": decided_at or date.today().isoformat()}
        before = self._decisions(name).get(fw.key(entry["id"]))
        if before is None:
            return self._create(ApplicabilityDecision, **values)
        return self._update(ApplicabilityDecision, before.id, values)

    def clear_applicability(self, framework: str, control: str) -> None:
        """The decision taken back: the catalogue control is not decided."""
        f = self._framework_file(framework)
        before = self._decisions(str(f.options.get("name"))).get(fw.key(control))
        if before is None:
            raise NotFoundError(f"No decision on {ref.short(control)} in {f.options.get('name')}.")
        self._delete(ApplicabilityDecision, before.id)

    def import_applicability(self, framework: str, content: bytes, filename: str,
                             decided_by_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Your statement of applicability as you have it (CSV or Excel): a column with the control's number,
        one that says whether it applies (yes/no, ja/nej, x, relevant/ikke relevant ...) and, optionally,
        the justification. All of it is stored, or nothing when a row cannot be. Rows that say neither yes
        nor no, and numbers the catalogue does not have, are left out and listed.
        """
        f = self._framework_file(framework)
        name = str(f.options.get("name"))
        by_key = {fw.key(c["id"]): c["id"] for c in self._framework_controls(f)}
        try:
            rows = read_table(content, filename)
            header, cols = find_columns(rows, SOA_COLUMNS, ("id", "applicable"))
        except ValueError as e:
            raise ValidationError(f"No columns with the control's number and whether it applies were found "
                                  f"({e}).") from e

        def cell(row: Sequence[Any], field: str) -> Any:
            i = cols.get(field)
            return row[i] if i is not None and i < len(row) else None

        skipped: List[str] = []
        wanted: Dict[str, Tuple[bool, Optional[str]]] = {}
        for n, row in enumerate(rows[header + 1:], start=header + 2):
            number = " ".join(str(cell(row, "id") or "").split())
            if not number:
                continue
            control = by_key.get(fw.key(number))
            if control is None:
                skipped.append(f"row {n}: {number} is not a control of {name}")
                continue
            applies = yes_no(cell(row, "applicable"))
            if applies is None:
                skipped.append(f"row {n}: {number} does not say yes or no")
                continue
            why = " ".join(str(cell(row, "justification") or "").split()) or None
            if not applies and not why:
                skipped.append(f"row {n}: {number} does not apply, but says no reason")
                continue
            wanted[control] = (applies, why)
        changed = unchanged = 0
        decisions = self._decisions(name)
        today = date.today().isoformat()
        for control, (applies, why) in wanted.items():
            before = decisions.get(fw.key(control))
            if before and before.applicable == applies and before.justification == why:
                unchanged += 1
                continue
            self.set_applicability(name, control, applies, why, decided_by_id, today)
            changed += 1
        return {"framework": name, "rows": len(wanted), "changed": changed, "unchanged": unchanged,
                "skipped": skipped}

    def statement_of_applicability(self, framework: Optional[str] = None) -> bytes:
        """
        The statement of applicability as an Excel workbook: each catalogue control, whether it applies and
        why, your controls that meet it and how far they are in place, who decided and when.
        """
        cov = self.framework_coverage(framework)
        status = {"covered": "Implemented", "partly": "Partly implemented", "planned": "Planned",
                  "none": "No control"}
        wb = Workbook()
        ws = wb.active
        ws.title = "Statement of applicability"
        meta = cov["framework"]
        append_row(ws, [f"Statement of applicability: {meta['name']}"
                        + (f", version {meta['version']}" if meta.get("version") else ""),
                        None, None, None, None, None, None, None, None])
        ws["A1"].font = Font(bold=True, size=13)
        soa = cov["applicability"]
        append_row(ws, [f"{cov['controls']} controls: {soa['relevant']} relevant, {soa['not_relevant']} not "
                        f"relevant, {soa['undecided']} not decided. {soa['gaps']} relevant without a control. "
                        f"Made {date.today().isoformat()}."])
        append_row(ws, [])
        header = ["Id", "Title", "Theme", "Applicable", "Justification", "Your controls", "Implementation",
                  "Decided by", "Decided"]
        append_row(ws, header)
        for cell in ws[4]:
            cell.font = Font(bold=True)
        for r in cov["rows"]:
            applicable = "Yes" if r["applicable"] else "No" if r["applicable"] is False else "Not decided"
            append_row(ws, [r["id"], r["title"], r["theme"], applicable, r["justification"],
                            ", ".join(c["name"] for c in r["controls"]), status[r["status"]],
                            r["decided_by"], r["decided_at"]])
        for col, width in zip("ABCDEFGHI", (12, 45, 18, 12, 60, 40, 18, 20, 12)):
            ws.column_dimensions[col].width = width
        ws.freeze_panes = "A5"
        ws.auto_filter.ref = f"A4:I{ws.max_row}"
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def framework_template(self, iso_27001_2022: bool = True) -> bytes:
        """
        A sheet to fill in and import as a catalogue: the Annex A numbers of ISO/IEC 27001:2022 and their
        themes, with empty columns for your own titles (the standard's are copyrighted) and the 2013
        numbers each control matches, or only the headers.
        """
        wb = Workbook()
        ws = wb.active
        ws.title = "Controls"
        append_row(ws, ["Id", "Title", "Theme", "ISO 27001:2013" if iso_27001_2022 else "Equivalents",
                        "Description"])
        for cell in ws[1]:
            cell.font = Font(bold=True)
        if iso_27001_2022:
            for c in fw.iso_27001_2022():
                append_row(ws, [c["id"], None, c["theme"], None, None])
        ws.column_dimensions["A"].width = 10
        ws.column_dimensions["B"].width = 50
        ws.column_dimensions["C"].width = 16
        ws.column_dimensions["D"].width = 22
        ws.column_dimensions["E"].width = 60
        ws.freeze_panes = "A2"
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()



FRAMEWORK_WRITE_METHODS = ("set_applicability", "clear_applicability", "import_applicability")
