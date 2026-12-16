"""
Control frameworks: your own catalogue of controls or requirements (ISO/IEC 27001 Annex A in either
edition, CIS, NIST CSF or an internal one) and how your controls cover it. See docs/FRAMEWORKS.md.

A catalogue is reference data (services/reference.py), so it is checked and shown before it is
stored, archived and kept in versions. The coverage reads the current version of a catalogue and
the references of your controls (Control.iso_refs); it changes no figure.
"""

import io
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.styles import Font

from ..domain import frameworks as fw
from ..domain import reference as ref
from ..domain.errors import NotFoundError
from ..domain.models import Control, Finding, ImportFile, Risk
from .core import ServiceCore
from .spreadsheet import append_row

OPEN_FINDINGS = ("OPEN", "IN_PROGRESS")
STATUSES = ("covered", "partly", "planned", "none")   # the order a catalogue control's status is told in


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
        if not files:
            raise NotFoundError("No control framework is stored yet. Import a catalogue first "
                                "(docs/FRAMEWORKS.md).")
        if name:
            chosen = next((f for f in files if str(f.options.get("name")).casefold() == name.strip().casefold()),
                          None)
            if chosen is None:
                raise NotFoundError(f"There is no control framework called {ref.short(name)}. Stored: "
                                    f"{ref.several([str(f.options.get('name')) for f in files])}.")
        else:
            chosen = files[0]
        catalogue = self._framework_controls(chosen)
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
            rows.append({
                "id": entry["id"], "title": entry.get("title"), "theme": entry.get("theme"), "status": status,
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
        return {
            "framework": {"name": chosen.options.get("name"), "version": chosen.options.get("version"),
                          "date": chosen.received_at, "id": chosen.id},
            "frameworks": [f.options.get("name") for f in files],
            "unit_id": unit_id, "controls": len(rows), **counts,
            "themes": [{"theme": t or None, **c} for t, c in themes.items()],
            "rows": rows, "unknown_references": unknown,
            "note": "A catalogue control without a control of yours may not apply to you. Say so, and why, "
                    "in your statement of applicability: the coverage cannot tell."}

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

