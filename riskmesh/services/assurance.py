"""
Suppliers' assurance reports (ISAE 3402, ISAE 3000, SOC 1 / SOC 2), read from PDF (domain/assurance.py).

The way in has three steps, so nothing is stored that nobody has looked at:
1. `extract_assurance_report` reads the PDF and returns a draft (JSON); nothing is stored.
2. A person reviews and corrects the draft: the supplier, the opinion, the deviations, and which of our
   controls do each CUEC.
3. `preview_assurance_report` shows what the draft gives and what is wrong with it, and
   `import_assurance_report` stores it (with the PDF, archived as received) when nothing is.

A tested control with deviations becomes a finding on the supplier (source ISAE 3402, its reference as the
control reference). It is about the supplier's controls, so it never counts in the failure rate of ours.
`assurance_overview` lists what a review of the suppliers would ask about.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import assurance as asr
from ..domain import kri as k
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import AssuranceReport, Control, Entity, Finding, ImportFile, Service, Supplier, map_nested
from .core import ServiceCore

BRIDGE_AFTER = 92        # days after the period before a bridge letter is expected
OUT_OF_DATE = 365        # days after the period (or the bridge letter) after which a report says little


def _names(items: List[Any]) -> Dict[str, str]:
    return {" ".join(x.name.split()).casefold(): x.id for x in items}


class AssuranceReports(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _archive(self, file_kind: str, content: bytes, filename: str, source: Optional[str],
                     received_at: Optional[str], options: Dict[str, Any]) -> ImportFile: ...
        def create_finding(self, title: str, found_at: str, **optional: Any) -> Finding: ...
        def update_finding(self, finding_id: str, **changes: Any) -> Finding: ...

    # -- validation (called from RiskService._validate) --------------------------------

    def _validate_assurance(self, e: Entity) -> bool:
        if not isinstance(e, AssuranceReport):
            return False
        e.name = " ".join(str(e.name or "").split())
        if not e.name or len(e.name) > 300:
            raise ValidationError("An assurance report needs a name of at most 300 characters.")
        for field, allowed in (("standard", asr.STANDARDS), ("report_type", asr.TYPES), ("opinion", asr.OPINIONS),
                               ("subservice_method", asr.SUBSERVICE_METHODS), ("status", asr.REPORT_STATUSES)):
            value = getattr(e, field)
            if value is not None and value not in allowed:
                raise ValidationError(f"{field} must be one of {', '.join(allowed)}.")
        for field in ("period_start", "period_end", "issued_on", "bridge_letter_until"):
            value = getattr(e, field)
            if value is not None:
                self._date(value, field)
        if e.period_start and e.period_end and e.period_start > e.period_end:
            raise ValidationError("The period cannot start after it ends.")
        bad = [c for c in e.criteria if c not in asr.CRITERIA]
        if bad:
            raise ValidationError(f"Unknown criteria: {', '.join(bad)}.")
        if len(e.controls) > asr.MAX_CONTROLS or len(e.cuecs) > asr.MAX_CUECS:
            raise ValidationError("Too many controls or CUECs in one report.")
        return True

    # -- the way in ----------------------------------------------------------------------

    def extract_assurance_report(self, content: bytes, filename: str = "report.pdf") -> Dict[str, Any]:
        """A draft of what the PDF says, to review (see domain/assurance.py). Nothing is stored."""
        try:
            draft = asr.extract(content, filename)
        except asr.NotReadable as e:
            raise ValidationError(str(e)) from e
        # name the supplier when the report's title names one we know (the reviewer can change it)
        title = (draft.get("name") or "").casefold()
        hits = [s.name for s in self.repo.list(Supplier) if s.name.strip() and s.name.strip().casefold() in title]
        if len(hits) == 1:
            draft["supplier"] = hits[0]
        return draft

    def _read_draft(self, draft: Any) -> Tuple[Dict[str, Any], List[str], List[str], Dict[str, Any]]:
        """The draft (bytes, text or a dict) checked: the report, errors, warnings and what its names resolve to."""
        if isinstance(draft, (bytes, str)):
            if len(draft) > asr.MAX_PDF_BYTES:
                raise ValidationError("The draft is too large.")
            try:
                draft = json.loads(draft)
            except ValueError as e:
                raise ValidationError(f"The draft is not valid JSON: {e}") from e
        report, errors = asr.read_report(draft)
        warnings: List[str] = []
        resolved: Dict[str, Any] = {"supplier_id": None, "service_ids": [], "subservice_supplier_ids": [],
                                    "subservice_organisations": [], "cuecs": []}
        if not report:
            return report, errors, warnings, resolved
        suppliers, services = _names(self.repo.list(Supplier)), _names(self.repo.list(Service))
        controls = _names(self.repo.list(Control))
        if report["supplier"]:
            resolved["supplier_id"] = suppliers.get(report["supplier"].casefold())
            if not resolved["supplier_id"]:
                errors.append(f"supplier: no supplier called '{report['supplier']}'. Add it first, or use its name.")
        for name in report["services"]:
            sid = services.get(name.casefold())
            if sid:
                resolved["service_ids"].append(sid)
            else:
                errors.append(f"services: no service called '{name}'.")
        for name in report["subservice_organisations"]:
            sid = suppliers.get(name.casefold())
            if sid:
                resolved["subservice_supplier_ids"].append(sid)
            else:
                resolved["subservice_organisations"].append(name)
        if resolved["subservice_organisations"] and report["subservice_method"] == "carve-out":
            warnings.append("Carved out and not registered as suppliers: "
                            f"{', '.join(resolved['subservice_organisations'])}. Their controls are not in the report.")
        for n, c in enumerate(report["cuecs"], start=1):
            ids = []
            for name in c["controls"]:
                cid = controls.get(name.casefold())
                if cid:
                    ids.append(cid)
                else:
                    errors.append(f"cuec {n}: no control of ours called '{name}'.")
            resolved["cuecs"].append({"text": c["text"], "control_ids": ids, "page": c["page"]})
        open_cuecs = sum(1 for c in resolved["cuecs"] if not c["control_ids"])
        if open_cuecs:
            warnings.append(f"{open_cuecs} of {len(resolved['cuecs'])} CUECs have none of our controls: they are gaps "
                            "until a control of ours does them.")
        unknown = [c for c in report["controls"] if c["deviations"] is None]
        if unknown:
            warnings.append(f"{len(unknown)} tested controls do not say how many deviations they had; they do not "
                            "count in the deviation rate.")
        if report["opinion"] in ("qualified", "adverse", "disclaimer"):
            warnings.append(f"The opinion is {report['opinion']}.")
        return report, errors, warnings, resolved

    def _same_report(self, report: Dict[str, Any], supplier_id: Optional[str]) -> Optional[AssuranceReport]:
        return next((r for r in self.repo.list(AssuranceReport) if r.supplier_id == supplier_id
                     and r.name.casefold() == (report["name"] or "").casefold()
                     and r.period_end == report["period_end"]), None)

    def preview_assurance_report(self, draft: Any) -> Dict[str, Any]:
        """What a reviewed draft gives and what is wrong with it. Nothing is stored."""
        report, errors, warnings, resolved = self._read_draft(draft)
        # the fingerprint is of the draft's content, however it was written (spacing, key order)
        try:
            parsed = json.loads(draft) if isinstance(draft, (bytes, str)) else draft
            raw = json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        except (ValueError, TypeError):
            raw = draft if isinstance(draft, bytes) else str(draft).encode()
        existing = self._same_report(report, resolved["supplier_id"]) if report else None
        deviating = [c for c in report.get("controls", []) if c["deviations"]]
        return {"report": report, **resolved, "errors": errors, "warnings": warnings,
                "replaces": existing.id if existing else None,
                "deviation_rate": asr.deviation_rate(report.get("controls", [])),
                "tested": len(report.get("controls", [])), "with_deviations": len(deviating),
                "findings": len(deviating), "sha256": hashlib.sha256(raw).hexdigest(), "can_be_stored": not errors}

    def import_assurance_report(self, draft: Any, pdf: Optional[bytes] = None, pdf_filename: str = "report.pdf",
                                sha256: Optional[str] = None) -> AssuranceReport:
        """
        Stores a reviewed draft without errors (sha256: the draft that was previewed; any other is refused),
        with its PDF archived as received when given (it must be the PDF the draft was read from), and a
        finding on the supplier for each tested control with deviations. A report with the same supplier,
        name and period end is replaced.
        """
        shown = self.preview_assurance_report(draft)
        if sha256 and sha256.lower() != shown["sha256"]:
            raise ConflictError("This is not the draft that was checked. Check it again before it is stored.")
        if shown["errors"]:
            raise ValidationError("The draft has errors and was not stored: " + " ".join(shown["errors"][:5]))
        report = shown["report"]
        file_id = None
        if pdf is not None:
            digest = hashlib.sha256(pdf).hexdigest()
            if report["source_sha256"] and report["source_sha256"] != digest:
                raise ValidationError("This PDF is not the one the draft was read from.")
            same = next((f for f in self.repo.list(ImportFile) if f.sha256 == digest), None)
            file_id = same.id if same else self._archive(
                "assurance_report", pdf, pdf_filename, report["auditor"], report["issued_on"] or report["period_end"],
                {"supplier_id": shown["supplier_id"], "name": report["name"]}).id
        fields = {"name": report["name"], "supplier_id": shown["supplier_id"], "service_ids": shown["service_ids"],
                  "standard": report["standard"], "report_type": report["type"], "criteria": report["criteria"],
                  "period_start": report["period_start"], "period_end": report["period_end"],
                  "issued_on": report["issued_on"], "bridge_letter_until": report["bridge_letter_until"],
                  "auditor": report["auditor"], "opinion": report["opinion"],
                  "subservice_method": report["subservice_method"],
                  "subservice_supplier_ids": shown["subservice_supplier_ids"],
                  "subservice_organisations": shown["subservice_organisations"], "status": report["status"],
                  "controls": report["controls"], "cuecs": shown["cuecs"]}
        if file_id:
            fields["import_file_id"] = file_id
        existing = self.repo.get(AssuranceReport, shown["replaces"]) if shown["replaces"] else None
        stored = (self._update(AssuranceReport, existing.id, fields) if existing
                  else self._create(AssuranceReport, **fields))
        self._deviation_findings(stored)
        return stored

    def _deviation_findings(self, report: AssuranceReport) -> None:
        year = int(report.period_end[:4]) if report.period_end else None
        found_at = report.issued_on or report.period_end or date.today().isoformat()
        mine = [f for f in self.repo.list(Finding) if f.supplier_id == report.supplier_id
                and f.report_name == report.name and f.report_year == year]
        for c in report.controls:
            if not c.get("deviations"):
                continue
            reference = c.get("reference") or (c.get("control") or "")[:40]
            text = "\n\n".join(x for x in (c.get("result"), f"Test: {c['test']}" if c.get("test") else None,
                                            f"Management's response: {c['management_response']}"
                                            if c.get("management_response") else None) if x)
            data: Dict[str, Any] = {"title": f"{reference}: {(c.get('control') or c.get('result') or '')[:120]}",
                    "found_at": found_at, "source_type": "ISAE3402", "severity": "MEDIUM",
                    "reference": reference, "iso_control": k.iso_control(c.get("reference")),
                    "supplier_id": report.supplier_id, "report_name": report.name, "report_year": year,
                    "description": text or None}
            same = next((f for f in mine if f.reference == reference), None)
            if same is None:
                self.create_finding(**{key: v for key, v in data.items() if v is not None})
            else:
                changes = {key: v for key, v in data.items() if v is not None and getattr(same, key) != v}
                if changes:
                    self.update_finding(same.id, **changes)

    # -- reading ----------------------------------------------------------------------------

    def list_assurance_reports(self, supplier_id: Optional[str] = None) -> List[AssuranceReport]:
        items = [r for r in self.repo.list(AssuranceReport) if supplier_id is None or r.supplier_id == supplier_id]
        return sorted(items, key=lambda r: (r.period_end or "", r.name), reverse=True)

    def get_assurance_report(self, report_id: str) -> AssuranceReport:
        return self._require(AssuranceReport, report_id, "Assurance report")

    def update_assurance_report(self, report_id: str, **changes: Any) -> AssuranceReport:
        """Change what a person may change after the import: status, bridge letter, the CUECs' controls ..."""
        if "cuecs" not in changes:
            # a control deleted before its link here was followed left its id behind: it goes with this change
            stored = self.get_assurance_report(report_id).cuecs
            known = {c.id for c in self.repo.list(Control)}
            kept = map_nested(stored, "control_ids", lambda i: i if i in known else None)
            if kept != stored:
                changes["cuecs"] = kept
        return self._update(AssuranceReport, report_id, changes)

    def delete_assurance_report(self, report_id: str) -> None:
        """The report goes; its findings and the archived PDF stay (they are evidence of their own)."""
        self._delete(AssuranceReport, report_id)

    def assurance_overview(self, today: Optional[str] = None) -> Dict[str, Any]:
        """
        Per report: its coverage, opinion, deviation rate and what a review would ask about; and the critical
        and important suppliers without a current report.
        """
        day = date.fromisoformat(today) if today else date.today()
        suppliers = {s.id: s for s in self.repo.list(Supplier)}
        controls = {c.id: c.name for c in self.repo.list(Control)}
        rows, current_for = [], set()
        for r in self.list_assurance_reports():
            issues: List[str] = []
            end = date.fromisoformat(r.period_end) if r.period_end else None
            covered = date.fromisoformat(r.bridge_letter_until) if r.bridge_letter_until else end
            if end and covered and (day - covered).days > OUT_OF_DATE:
                issues.append(f"out of date: covers until {covered.isoformat()}")
            elif end and (day - end).days > BRIDGE_AFTER and (not covered or covered < day):
                issues.append(f"no bridge letter for the time since {end.isoformat()}")
            if r.opinion in ("qualified", "adverse", "disclaimer"):
                issues.append(f"{r.opinion} opinion")
            elif not r.opinion:
                issues.append("no opinion recorded: it is not known what the auditor concluded")
            bought = {s.id: s.name for s in self.repo.list(Service) if r.supplier_id in s.supplier_ids}
            outside = sorted(name for sid, name in bought.items() if sid not in r.service_ids)
            if r.service_ids and outside:
                issues.append("does not cover: " + ", ".join(outside))
            if r.report_type == "1" and suppliers.get(r.supplier_id) and suppliers[r.supplier_id].tier == "CRITICAL":
                issues.append("type 1 only, for a critical supplier: the controls' operation was not tested")
            silent = [c for c in r.controls if c.get("deviations") and not c.get("management_response")]
            if silent:
                issues.append(f"{len(silent)} deviations without the supplier's response")
            gaps = [c for c in r.cuecs if not c.get("control_ids")]
            if gaps:
                issues.append(f"{len(gaps)} CUECs with none of our controls")
            if r.subservice_method == "carve-out" and r.subservice_organisations:
                issues.append("carved out, not registered: " + ", ".join(r.subservice_organisations))
            if r.status == "draft":
                issues.append("still a draft")
            # a report that gives no assurance does not count as one: adverse, no opinion, or design only
            sup = suppliers.get(r.supplier_id)
            assures = r.opinion in ("unqualified", "qualified") and not (
                r.report_type == "1" and sup is not None and sup.tier == "CRITICAL")
            if covered and (day - covered).days <= OUT_OF_DATE and r.status != "draft" and assures:
                current_for.add(r.supplier_id)
            rows.append({"id": r.id, "name": r.name, "supplier_id": r.supplier_id,
                         "supplier": suppliers[r.supplier_id].name if r.supplier_id in suppliers else None,
                         "standard": r.standard, "type": r.report_type, "period_start": r.period_start,
                         "period_end": r.period_end, "bridge_letter_until": r.bridge_letter_until,
                         "auditor": r.auditor, "opinion": r.opinion, "status": r.status,
                         "tested": len(r.controls), "with_deviations": sum(1 for c in r.controls if c.get("deviations")),
                         "deviation_rate": asr.deviation_rate(r.controls),
                         "cuecs": [{"text": c["text"], "controls": [controls.get(i, i) for i in c.get("control_ids") or []]}
                                   for c in r.cuecs],
                         "issues": issues})
        missing = [{"id": s.id, "name": s.name, "tier": s.tier} for s in suppliers.values()
                   if s.tier in ("CRITICAL", "IMPORTANT") and s.id not in current_for]
        return {"reports": rows, "suppliers_without_current_report": sorted(missing, key=lambda x: x["name"]),
                "today": day.isoformat(), "bridge_after_days": BRIDGE_AFTER, "out_of_date_days": OUT_OF_DATE,
                "notes": ["A report covers the supplier's controls in its period; after it, a bridge letter says "
                          f"nothing has changed. After {BRIDGE_AFTER} days without one, and after "
                          f"{OUT_OF_DATE} days in any case, it is flagged.",
                          "A tested control with deviations is a finding on the supplier (source ISAE 3402)."]}


def draft_text(draft: Dict[str, Any]) -> str:
    """A draft as the JSON a person reviews: readable, in a stable order."""
    return json.dumps(draft, indent=2, ensure_ascii=False) + "\n"



ASSURANCE_WRITE_METHODS = ("import_assurance_report", "update_assurance_report", "delete_assurance_report")
