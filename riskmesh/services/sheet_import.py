"""
An organisation's own risk assessment sheet in and out (docs/SHEET_IMPORT.md).

preview_sheet says, before anything is stored, what each row would become: a new risk, an update of an
existing one (by the sheet's own ID, the risk's ID, or the same name in the same department), unchanged,
a draft that must be assessed first, or a row that cannot be read, with unknown departments and owners
and possible duplicates. import_sheet stores it: the file goes into the raw archive with its SHA-256,
and each risk records the file, sheet and row it came from. Levels 1-5 are only converted on the
scoring scale when the person importing has confirmed it, and such a risk is marked as converted from
a score until someone assesses it in RiskMesh. A combined score or a colour is never converted.

assessment_template writes a simple workbook to send out: a row per risk of one department (or all),
with drop-down lists, a guide and the scale, that can be filled in and imported again.
"""

import difflib
import hashlib
import io
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import methods
from ..domain import sheet_import as sheet
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import BusinessUnit, ImportFile, Person, Risk
from . import assess
from .spreadsheet import append_row, set_value

FILE_KIND = "assessment_sheet"
DUPLICATE_RATIO = 0.85
SOURCE_KEYS = {"file_id", "filename", "sheet", "row", "key", "mapping", "from_score", "scale", "assessed_on"}
TEMPLATE_HEADERS = (("key", "Risk ID"), ("name", "Risk"), ("unit", "Department"), ("owner", "Owner"),
                    ("description", "Description"), ("category", "Category"), ("likelihood", "Likelihood"),
                    ("consequence", "Consequence"), ("residual_likelihood", "Residual likelihood"),
                    ("residual_consequence", "Residual consequence"), ("rationale", "Rationale"))


def check_source(value: Any) -> None:
    """Risk.sheet_source: where the risk was read from."""
    if value is None:
        return
    if not isinstance(value, dict) or set(value) - SOURCE_KEYS:
        raise ValidationError(f"sheet_source must be an object with {', '.join(sorted(SOURCE_KEYS))}.")
    if not isinstance(value.get("from_score", False), bool):
        raise ValidationError("sheet_source.from_score must be true or false.")


class SheetImport:
    if TYPE_CHECKING:
        from ..storage.base import Repository
        from .core import ScoringScale
        repo: Repository
        scoring: ScoringScale

        def _archive(self, file_kind: str, content: bytes, filename: str, source: Optional[str],
                     received_at: Optional[str], options: Dict[str, Any]) -> ImportFile: ...
        def _check_size(self, content: bytes) -> None: ...
        def create_risk(self, unit_id: str, name: str, frequency: Optional[Dict[str, Any]] = None,
                        impact: Optional[Dict[str, Any]] = None, **optional: Any) -> Risk: ...
        def update_risk(self, risk_id: str, **changes: Any) -> Risk: ...
        def context(self, actor: Optional[str] = None, source: Optional[str] = None,
                    reason: Optional[str] = None) -> Any: ...
        def get_business_unit(self, unit_id: str) -> BusinessUnit: ...

    # -- the scale -------------------------------------------------------------------------------

    def sheet_scale(self) -> Dict[str, Any]:
        """What levels 1-5 mean on the scoring scale, as the person importing must confirm it."""
        lb, ib = list(self.scoring.likelihood_bands), list(self.scoring.impact_bands)
        edges_l, edges_i = [0.0, *lb, 1.0], [0.0, *ib, None]

        def pct(x: float) -> str:
            return f"{x:.0%}" if x >= 0.01 else f"{x:.1%}"
        likelihood = [{"level": k, "text": f"{pct(edges_l[k - 1])} to {pct(edges_l[k])} chance a year of at least "
                       "one event" if k < 5 else f"more than {pct(edges_l[4])} chance a year"} for k in range(1, 6)]
        consequence = [{"level": k, "text": (f"up to {edges_i[1]:,.0f}" if k == 1 else
                                             f"{edges_i[k - 1]:,.0f} to {edges_i[k]:,.0f}" if k < 5 else
                                             f"more than {edges_i[4]:,.0f}") + " per event"} for k in range(1, 6)]
        return {"likelihood_bands": lb, "impact_bands": ib, "likelihood": likelihood, "consequence": consequence,
                "method": f"iso27005 version {methods.get('iso27005').version}"}

    # -- reading and matching ----------------------------------------------------------------------

    def sheet_mappings(self) -> List[Dict[str, Any]]:
        """The column choices saved with earlier imports, by name (the latest of each)."""
        out: Dict[str, Dict[str, Any]] = {}
        for f in sorted(self.repo.list(ImportFile, file_kind=FILE_KIND), key=lambda f: f.created_at or ""):
            name = (f.options or {}).get("mapping")
            if name:
                out[name] = {"name": name, "sheet": f.options.get("sheet"), "columns": f.options.get("mapping_columns") or {},
                             "unit_id": f.options.get("unit_id"), "last_used": (f.created_at or "")[:10],
                             "filename": f.filename}
        return sorted(out.values(), key=lambda m: m["name"].lower())

    def _resolve_mapping(self, mapping: Optional[Dict[str, str]], mapping_name: Optional[str],
                         sheet_name: Optional[str], unit_id: Optional[str]) -> Tuple[Optional[Dict[str, str]],
                                                                                     Optional[str], Optional[str]]:
        if mapping_name and mapping is None:
            saved = next((m for m in self.sheet_mappings() if m["name"] == mapping_name), None)
            if saved:
                return saved["columns"] or None, sheet_name or saved["sheet"], unit_id or saved["unit_id"]
        return mapping, sheet_name, unit_id

    def _matchers(self):
        units = [u for u in self.repo.list(BusinessUnit) if not u.closed_on]
        by_number = {str(u.number).lower(): u for u in units if u.number}
        by_code = {str(u.code).lower(): u for u in units if u.code}
        by_name: Dict[str, List[BusinessUnit]] = {}
        for u in units:
            by_name.setdefault(u.name.strip().lower(), []).append(u)
        people = self.repo.list(Person)

        def unit(text: Optional[str]) -> Tuple[Optional[BusinessUnit], Optional[str]]:
            if not text:
                return None, None
            k = text.strip().lower()
            if k in by_number:
                return by_number[k], None
            first, _, rest = k.partition(" ")
            if first in by_number and (not rest or by_number[first].name.strip().lower() == rest.strip()):
                return by_number[first], None     # "BU-0003 IT", as the template lists them
            if k in by_code:
                return by_code[k], None
            hits = by_name.get(k, [])
            if len(hits) == 1:
                return hits[0], None
            if hits:
                return None, f"Several departments are called '{text}'; give its number."
            return None, f"Unknown department '{text}'."

        def person(text: Optional[str]) -> Optional[Person]:
            if not text:
                return None
            k = text.strip().lower()
            return next((p for p in people if p.name.strip().lower() == k or (p.email or "").lower() == k), None)
        return unit, person

    def _row_changes(self, row: sheet.SheetRow, unit: BusinessUnit, owner: Optional[Person],
                     existing: Optional[Risk]) -> Dict[str, Any]:
        """The risk's fields from the row: only what the sheet gives, so an update keeps the rest."""
        v = row.values
        out: Dict[str, Any] = {"name": v["name"], "business_unit_id": unit.id}
        if owner:
            out["owner_id"] = owner.id
        for f in ("description", "category"):
            if v.get(f):
                out[f] = v[f]
        if row.kind == "score":
            before = dict(existing.method_inputs) if existing and existing.method == "iso27005" else {}
            inputs: Dict[str, Any] = {k: before[k] for k in ("residual_likelihood", "residual_consequence", "frequency_model",
                                            "rationale") if k in before}
            inputs.update({f: v[f] for f in sheet.LEVELS if v.get(f) is not None})
            if v.get("rationale"):
                inputs["rationale"] = v["rationale"]
            out.update(method="iso27005", method_inputs=inputs)
        else:
            values = {f: v[f] for f in sheet.THREE_POINT}
            out.update(method="fair", method_inputs=assess.fair_inputs(assess.Row(row.number, values)))
        return out

    @staticmethod
    def _differs(existing: Risk, changes: Dict[str, Any]) -> List[str]:
        diff = []
        for f, value in changes.items():
            if f == "method_inputs":
                old = existing.method_inputs or {}
                if existing.method != changes.get("method") or any(old.get(k) != x for k, x in value.items()):
                    diff.append("estimates")
            elif f != "method" and getattr(existing, f) != value:
                diff.append(f)
        return diff

    def preview_sheet(self, content: bytes, filename: str = "sheet.xlsx", sheet_name: Optional[str] = None,
                      mapping: Optional[Dict[str, str]] = None, mapping_name: Optional[str] = None,
                      unit_id: Optional[str] = None) -> Dict[str, Any]:
        """What the sheet would do; nothing is stored. unit_id: the department of rows without one."""
        self._check_size(content)
        mapping, sheet_name, unit_id = self._resolve_mapping(mapping, mapping_name, sheet_name, unit_id)
        default_unit = self.get_business_unit(unit_id) if unit_id else None
        read = sheet.read(content, sheet_name, mapping)
        find_unit, find_person = self._matchers()
        risks = self.repo.list(Risk)
        by_id = {r.id: r for r in risks}
        by_key = {(r.sheet_source or {}).get("key"): r for r in risks
                  if (r.sheet_source or {}).get("key")
                  and (not mapping_name or (r.sheet_source or {}).get("mapping") in (None, mapping_name))}
        by_name = {(r.name.strip().lower(), r.business_unit_id): r for r in risks}
        unit_names = {u.id: u.name for u in self.repo.list(BusinessUnit)}
        seen: Dict[str, int] = {}
        rows = []
        for row in read.rows:
            v = row.values
            out: Dict[str, Any] = {"row": row.number, "key": v.get("key"), "name": v.get("name"),
                                   "kind": row.kind, "problems": list(row.problems), "warnings": []}
            unit, problem = find_unit(v.get("unit"))
            if unit is None and not v.get("unit") and default_unit:
                unit = default_unit
            if problem:
                out["problems"].append(problem)
            elif unit is None and row.kind != "error":
                out["problems"].append("The row has no department; give one, or choose one for such rows.")
            out["unit_id"], out["unit"] = (unit.id, unit.name) if unit else (None, v.get("unit"))
            owner = find_person(v.get("owner"))
            out["owner"] = owner.name if owner else v.get("owner")
            if v.get("owner") and owner is None:
                out["warnings"].append(f"Unknown owner '{v['owner']}': the risk gets none (or keeps its own).")
            existing = None
            if v.get("key"):
                existing = by_id.get(v["key"]) or by_key.get(v["key"])
            if existing is None and unit is not None and v.get("name"):
                existing = by_name.get((v["name"].strip().lower(), unit.id))
            out["risk_id"] = existing.id if existing else None
            if row.kind == "draft":
                out["action"] = "draft"
                out["warnings"].append("Only a combined score or a colour: it does not say what the likelihood and "
                                       "the consequence were, so it is not converted. Assess it first.")
                out["score"], out["colour"] = v.get("score"), v.get("colour")
            elif out["problems"]:
                out["action"] = "error"
            else:
                assert unit is not None
                changes = self._row_changes(row, unit, owner, existing)
                if existing is not None:
                    differs = self._differs(existing, changes)
                    if "estimates" in differs and existing.method_adjustments:
                        out["problems"].append(
                            "The risk has control adjustments on its assessment; a new assessment needs a decision "
                            "about them, so assess it in RiskMesh.")
                        out["action"] = "error"
                    elif existing.events and "estimates" in differs:
                        out["problems"].append("The risk has events of its own; assess it in RiskMesh.")
                        out["action"] = "error"
                    else:
                        out["action"] = "update" if differs else "unchanged"
                        out["changes"] = differs
                else:
                    out["action"] = "new"
                ident = existing.id if existing else f"{unit.id}:{v['name'].strip().lower()}"
                if ident in seen:
                    out["problems"].append(f"The same risk as row {seen[ident]}.")
                    out["action"] = "error"
                seen[ident] = row.number
                if out["action"] == "new":
                    low = v["name"].strip().lower()
                    similar = [r for r in risks
                               if difflib.SequenceMatcher(None, low, r.name.strip().lower()).ratio() >= DUPLICATE_RATIO]
                    for r in similar[:3]:
                        out["warnings"].append(f"Possibly the same as '{r.name}' in "
                                               f"{unit_names.get(r.business_unit_id, '?')}.")
                out["_changes"] = changes
            rows.append(out)
        counts = {a: sum(1 for r in rows if r["action"] == a) for a in ("new", "update", "unchanged", "draft", "error")}
        scored = any(r["kind"] == "score" and r["action"] in ("new", "update") for r in rows)
        return {"filename": filename, "sheet": read.sheet, "header_row": read.header_row, "columns": read.columns,
                "headers": read.headers, "fields": {f: sheet.LABELS[f] for f in sheet.FIELDS},
                "mapping": mapping_name, "unit_id": unit_id, "rows": rows, "counts": counts,
                "scale": self.sheet_scale() if scored else None, "needs_scale_confirmation": scored}

    @staticmethod
    def public_preview(preview: Dict[str, Any]) -> Dict[str, Any]:
        return {**preview, "rows": [{k: x for k, x in r.items() if not k.startswith("_")} for r in preview["rows"]]}

    # -- storing ----------------------------------------------------------------------------------

    def import_sheet(self, content: bytes, filename: str = "sheet.xlsx", sheet_name: Optional[str] = None,
                     mapping: Optional[Dict[str, str]] = None, mapping_name: Optional[str] = None,
                     unit_id: Optional[str] = None, confirm_scale: bool = False, source: Optional[str] = None,
                     received_at: Optional[str] = None) -> Dict[str, Any]:
        """Stores what preview_sheet shows. Rows that are drafts or cannot be read are left out and listed."""
        digest = hashlib.sha256(content).hexdigest()
        earlier = next((f for f in self.repo.list(ImportFile) if f.sha256 == digest), None)
        if earlier is not None:
            raise ConflictError(f"This file was already imported on {(earlier.created_at or '')[:10]} "
                                f"as '{earlier.filename}'.")
        resolved = self._resolve_mapping(mapping, mapping_name, sheet_name, unit_id)
        preview = self.preview_sheet(content, filename, sheet_name, mapping, mapping_name, unit_id)
        if preview["needs_scale_confirmation"] and not confirm_scale:
            raise ValidationError("The sheet has levels 1-5. They are converted on the scoring scale shown in the "
                                  "preview; confirm the scale to import them.")
        if mapping_name is not None and not str(mapping_name).strip():
            raise ValidationError("The name of the column choice cannot be empty.")
        todo = [r for r in preview["rows"] if r["action"] in ("new", "update")]
        if not todo:
            raise ValidationError("Nothing to import: " + ", ".join(f"{n} {a}" for a, n in preview["counts"].items()
                                                                    if n) + ".")
        scale = preview["scale"]
        drafts = [{k: r.get(k) for k in ("row", "key", "name", "unit_id", "unit", "owner", "score", "colour")}
                  for r in preview["rows"] if r["action"] == "draft"]
        errors = [{"row": r["row"], "name": r["name"], "problems": r["problems"]}
                  for r in preview["rows"] if r["action"] == "error"]
        options = {"sheet": preview["sheet"], "header_row": preview["header_row"], "columns": preview["columns"],
                   "mapping": (mapping_name or "").strip() or None, "mapping_columns": resolved[0] or {},
                   "unit_id": resolved[2], "counts": preview["counts"], "drafts": drafts, "errors": errors[:200],
                   "scale": {k: scale[k] for k in ("likelihood_bands", "impact_bands", "method")} if scale else None}
        reason = f"Imported from {filename}, sheet {preview['sheet']}"
        created: List[str] = []
        updated: List[str] = []
        with self.context(reason=reason):
            f = self._archive(FILE_KIND, content, filename, source, received_at, options)
            for r in todo:
                changes = r["_changes"]
                kind = r["kind"]
                src = {"file_id": f.id, "filename": f.filename, "sheet": preview["sheet"], "row": r["row"],
                       "key": r["key"], "mapping": options["mapping"], "from_score": kind == "score",
                       "scale": options["scale"] if kind == "score" else None}
                if r["action"] == "new":
                    risk = self.create_risk(changes.pop("business_unit_id"), changes.pop("name"),
                                            sheet_source=src, **changes)
                    created.append(risk.id)
                else:
                    existing = self.repo.get(Risk, r["risk_id"])
                    assert existing is not None
                    keep = {k: x for k, x in changes.items()
                            if not (k == "method_inputs" and "estimates" not in r["changes"])
                            and not (k == "method" and "estimates" not in r["changes"])}
                    if kind != "score" and existing.sheet_source and "estimates" not in r["changes"]:
                        src["from_score"] = bool(existing.sheet_source.get("from_score"))
                    self.update_risk(existing.id, sheet_source=src, **keep)
                    updated.append(existing.id)
        return {"file_id": f.id, "sha256": f.sha256, "created": created, "updated": updated,
                "unchanged": preview["counts"]["unchanged"], "drafts": drafts, "errors": errors}

    def sheet_drafts(self) -> List[Dict[str, Any]]:
        """Rows of imported sheets that only had a combined score or a colour, and are still not a risk."""
        names = {(r.name.strip().lower(), r.business_unit_id) for r in self.repo.list(Risk)}
        out = []
        for f in sorted(self.repo.list(ImportFile, file_kind=FILE_KIND), key=lambda f: f.created_at or ""):
            for d in (f.options or {}).get("drafts") or []:
                if (str(d.get("name") or "").strip().lower(), d.get("unit_id")) not in names:
                    out.append({**d, "file_id": f.id, "filename": f.filename, "imported": (f.created_at or "")[:10]})
        return out

    # -- the template -----------------------------------------------------------------------------

    def assessment_template(self, unit_id: Optional[str] = None) -> bytes:
        """A workbook to send out: the department's risks (or all) with drop-down lists, a guide and the scale."""
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.worksheet.datavalidation import DataValidation
        units = [u for u in self.repo.list(BusinessUnit) if not u.closed_on]
        if unit_id:
            root = self.get_business_unit(unit_id)
            parent = {u.id: u.parent_id for u in units}

            def under(uid: Optional[str]) -> bool:
                while uid:
                    if uid == root.id:
                        return True
                    uid = parent.get(uid)
                return False
            units = [u for u in units if under(u.id)]
        units.sort(key=lambda u: u.name.lower())
        ids = {u.id for u in units}
        people = {p.id: p for p in self.repo.list(Person)}
        wb = Workbook()
        ws = wb.active
        ws.title = "Risks"
        append_row(ws, [h for _, h in TEMPLATE_HEADERS])
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F4E79")
        unit_label = {u.id: f"{u.number} {u.name}" if u.number else u.name for u in units}
        for r in sorted((r for r in self.repo.list(Risk) if r.business_unit_id in ids),
                        key=lambda r: (unit_label[r.business_unit_id].lower(), r.name.lower())):
            m = r.method_inputs if r.method == "iso27005" else {}
            owner = people.get(r.owner_id or "")
            append_row(ws, [r.id, r.name, unit_label[r.business_unit_id], owner.name if owner else None, r.description,
                       r.category, m.get("likelihood"), m.get("consequence"), m.get("residual_likelihood"),
                       m.get("residual_consequence"), m.get("rationale")])
        for col, width in zip("ABCDEFGHIJK", (14, 40, 28, 22, 50, 16, 12, 13, 12, 13, 40)):
            ws.column_dimensions[col].width = width
        ws.column_dimensions["A"].hidden = False
        ws.freeze_panes = "B2"
        lists = wb.create_sheet("Lists")
        for i, u in enumerate(units, start=1):
            set_value(lists.cell(i, 1), unit_label[u.id])
        for i, p in enumerate(sorted(people.values(), key=lambda p: p.name.lower()), start=1):
            set_value(lists.cell(i, 2), p.name)
        lists.sheet_state = "hidden"
        last = 1000
        levels = DataValidation(type="whole", operator="between", formula1="1", formula2="5", allow_blank=True,
                                error="A whole level from 1 to 5.", showErrorMessage=True)
        ws.add_data_validation(levels)
        levels.add(f"G2:J{last}")
        if units:
            dv = DataValidation(type="list", formula1=f"=Lists!$A$1:$A${len(units)}", allow_blank=True)
            ws.add_data_validation(dv)
            dv.add(f"C2:C{last}")
        if people:
            dv = DataValidation(type="list", formula1=f"=Lists!$B$1:$B${len(people)}", allow_blank=True)
            ws.add_data_validation(dv)
            dv.add(f"D2:D{last}")
        guide = wb.create_sheet("Guide", 0)
        scale = self.sheet_scale()
        text = [
            ("How to fill in the sheet", True),
            ("One row per risk on the sheet 'Risks'. Keep the Risk ID of the rows that are there: it is how "
             "RiskMesh finds the risk again. Leave it empty for a new risk.", False),
            ("Likelihood and consequence are whole levels from 1 to 5, before controls; the residual levels are "
             "after the controls in place. Give both of a pair or neither.", False),
            ("A combined score (e.g. 12) or a colour is not enough: it does not say what the likelihood and the "
             "consequence were.", False),
            ("Department and owner: choose from the list. Write the reasons for the levels under Rationale.", False),
            ("", False), ("Likelihood", True), *[(f"{x['level']}: {x['text']}", False) for x in scale["likelihood"]],
            ("", False), ("Consequence", True), *[(f"{x['level']}: {x['text']}", False) for x in scale["consequence"]],
            ("", False), (f"Made by RiskMesh on {date.today().isoformat()}"
                          + (f" for {self.get_business_unit(unit_id).name} and the departments below it"
                             if unit_id else "") + ".", False),
        ]
        for i, (line, bold) in enumerate(text, start=1):
            c = guide.cell(i, 1)
            set_value(c, line)
            c.font = Font(bold=bold, size=13 if i == 1 else 11)
        guide.column_dimensions["A"].width = 110
        wb.active = 1
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()


SHEET_IMPORT_WRITE_METHODS = ("import_sheet",)
