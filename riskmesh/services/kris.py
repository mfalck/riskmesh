"""
KRIs and findings: vulnerability scans, findings lists and key risk indicators.

- Raw archive: every imported file is kept exactly as received (ImportFile,
  with its SHA-256). The same file cannot be imported twice. The archive is
  never edited; the audit log records each import without the file's bytes.
- Vulnerabilities are derived from the archived scans: each one is followed
  across scans by host and plugin/QID. They are rebuilt from the archive
  (rebuild_vulnerabilities), so they are not edited by hand.
- Findings (audit, ISAE 3402, penetration test, supplier review) are data:
  imported from a list or entered by hand, and kept up to date (status,
  closing date, which control they concern).
- KRIs measure the vulnerabilities, the findings or manual readings, with
  green/red thresholds, a monthly trend, and the driver level they suggest.
- Control failure rates: failed tests and findings against a control (by its
  id or its ISO 27001 Annex A reference) give the share of the time it does
  not work. Applied, it weakens the control's effect in the decisions.
"""

import base64
import hashlib
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from ..domain import files
from ..domain import kri as k
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import (
    FINDING_SOURCES,
    FINDING_STATUSES,
    IMPORT_KINDS,
    KRI_METRICS,
    SEVERITIES,
    Asset,
    AuditEntry,
    BusinessUnit,
    Control,
    ControlEvent,
    Customer,
    Driver,
    Finding,
    ImportFile,
    Kri,
    KriReading,
    Person,
    Service,
    Supplier,
    Vulnerability,
)
from .core import ServiceCore, _now
from .duties import from_archived_list

MAX_FILE_BYTES = files.MAX_UPLOAD_BYTES


class KrisFindings(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def status_kept_elsewhere(self) -> Optional[str]: ...
        def update_control(self, control_id: str, **changes: Any) -> Control: ...
        def update_driver(self, driver_id: str, **changes: Any) -> Driver: ...
        @staticmethod
        def _reference_error(f: ImportFile) -> Optional[str]: ...
        def _reference_versions(self) -> Dict[Tuple[str, str], List[ImportFile]]: ...
        def _open_unit(self, unit_id: str) -> BusinessUnit: ...
        def current_unit_id(self, unit_id: Optional[str]) -> Optional[str]: ...

    _exploit_cache: Optional[Tuple[Tuple[str, ...], Dict[str, Any]]] = None

    def exploit_data(self) -> Dict[str, Any]:
        """
        The current CISA KEV catalogue and FIRST EPSS scores, by CVE: {"kev": {cve: {"added", "ransomware"}},
        "epss": {cve: (score, percentile)}, "kev_version", "epss_date"}; empty parts when not uploaded.
        """
        from ..domain import reference as ref
        current = {kind: v[-1] for (kind, _), v in self._reference_versions().items() if kind in (ref.KEV, ref.EPSS)}
        key = tuple(sorted(f.id for f in current.values()))
        if self._exploit_cache is not None and self._exploit_cache[0] == key:
            return self._exploit_cache[1]
        out: Dict[str, Any] = {"kev": {}, "epss": {}, "kev_version": None, "epss_date": None}
        if ref.KEV in current:
            f = current[ref.KEV]
            data = ref.read(self.import_file_content(f.id)[1])
            out["kev_version"] = f.options.get("version")
            for v in data.get("vulnerabilities") or []:
                if isinstance(v, dict) and isinstance(v.get("cveID"), str):
                    out["kev"][v["cveID"].upper()] = {"added": v.get("dateAdded"),
                                                      "ransomware": v.get("knownRansomwareCampaignUse") == "Known"}
        if ref.EPSS in current:
            f = current[ref.EPSS]
            data = ref.read(self.import_file_content(f.id)[1])
            out["epss_date"] = f.received_at
            for s in data.get("scores") or []:
                if isinstance(s, dict) and isinstance(s.get("cve"), str):
                    out["epss"][s["cve"].upper()] = (float(s["epss"]), s.get("percentile"))
        self._exploit_cache = (key, out)
        return out

    def _with_exploit(self, v: Vulnerability, data: Dict[str, Any]) -> Dict[str, Any]:
        """The vulnerability with what KEV and EPSS say of its CVEs."""
        from ..domain import exploit
        d = v.to_dict()
        ids = exploit.cves(v.cve)
        kev = [data["kev"][c] for c in ids if c in data["kev"]]
        added = sorted(x["added"] for x in kev if x.get("added"))
        d["kev_added"] = added[0] if added else ("0000-00-00" if kev else None)
        d["kev_ransomware"] = any(x["ransomware"] for x in kev)
        scored = [data["epss"][c] for c in ids if c in data["epss"]]
        d["epss"] = exploit.chance_of_any(s[0] for s in scored) if scored else None
        d["epss_percentile"] = max((s[1] for s in scored if s[1] is not None), default=None)
        return d

    # -- validation (called from RiskService._validate) --------------------------------

    def _validate_kri(self, e) -> bool:
        if isinstance(e, ImportFile):
            self._enum(e.file_kind, IMPORT_KINDS, "file_kind")
            return True
        if isinstance(e, Finding):
            if not e.title or not str(e.title).strip():
                raise ValidationError("A finding needs a title.")
            e.title = str(e.title).strip()
            self._enum(e.source_type, FINDING_SOURCES, "source_type")
            self._enum(e.severity, SEVERITIES, "severity")
            self._enum(e.status, FINDING_STATUSES, "status")
            for f in ("found_at", "due_at", "closed_at", "accepted_on", "accepted_until"):
                v = getattr(e, f)
                if v is not None:
                    self._date(v, f)
                    setattr(e, f, str(v)[:10])
            if e.closed_at and e.closed_at < e.found_at:
                raise ValidationError("closed_at cannot be before found_at.")
            if e.closed_at and e.closed_at > date.today().isoformat():
                raise ValidationError(f"closed_at cannot be in the future ({e.closed_at}).")
            if e.status == "CLOSED" and not e.closed_at:
                e.closed_at = date.today().isoformat()
            e.iso_control = k.iso_control(e.iso_control)
            if e.report_year is not None:
                if isinstance(e.report_year, bool) or not isinstance(e.report_year, int) \
                        or not 1900 <= e.report_year <= 2200:
                    raise ValidationError("report_year must be a year, e.g. 2025.")
            for f in ("report_name", "auditor_contact"):
                v = getattr(e, f)
                if v is not None:
                    v = " ".join(str(v).split()) or None
                    if v and len(v) > 300:
                        raise ValidationError(f"{f} can be at most 300 characters.")
                    setattr(e, f, v)
            return True
        if isinstance(e, Kri):
            self._name(e, "KRI")
            self._enum(e.metric, KRI_METRICS, "metric")
            if not isinstance(e.params, dict):
                raise ValidationError("params must be an object, e.g. {\"days\": 14}.")
            if "severity" in e.params:
                self._enum(str(e.params["severity"]).upper(), SEVERITIES, "params.severity")
                e.params["severity"] = str(e.params["severity"]).upper()
            age = e.params.get("max_scan_age", 1)
            if isinstance(age, bool) or not isinstance(age, int) or not 1 <= age <= 3650:
                raise ValidationError("params.max_scan_age must be a number of days from 1 to 3650.")
            for f in ("green", "red", "driver_at_green", "driver_at_red"):
                v = getattr(e, f)
                if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
                    raise ValidationError(f"{f} must be a number.")
            if e.green is not None and e.red is not None:
                if e.green == e.red:
                    raise ValidationError("green and red cannot be the same value.")
                e.higher_is_better = e.green > e.red  # the thresholds say which way is good
            for f in ("driver_at_green", "driver_at_red"):
                v = getattr(e, f)
                if v is not None and not 0.05 <= v <= 20:
                    raise ValidationError(f"{f} must be a driver level from 0.05 to 20 (1 = as estimated).")
            if (e.driver_at_green is None) != (e.driver_at_red is None):
                raise ValidationError("Give both driver_at_green and driver_at_red, or neither.")
            if e.unit is None:
                e.unit = k.METRIC_INFO[e.metric]["unit"]
            return True
        if isinstance(e, KriReading):
            self._date(e.date, "date")
            e.date = str(e.date)[:10]
            if isinstance(e.value, bool) or not isinstance(e.value, (int, float)):
                raise ValidationError("value must be a number.")
            return True
        return False

    # -- the raw archive ------------------------------------------------------------------------

    @staticmethod
    def _check_size(content: bytes) -> None:
        """Before the file is read: a large one never gets parsed."""
        if not content:
            raise ValidationError("The file is empty.")
        if len(content) > MAX_FILE_BYTES:
            raise ValidationError(f"The file is larger than {MAX_FILE_BYTES // 1_000_000} MB.")

    def _archive(self, file_kind: str, content: bytes, filename: str, source: Optional[str],
                 received_at: Optional[str], options: Dict[str, Any]) -> ImportFile:
        self._check_size(content)
        digest = hashlib.sha256(content).hexdigest()
        for f in self.repo.list(ImportFile):
            if f.sha256 == digest:
                raise ConflictError(f"This file was already imported on {(f.created_at or '')[:10]} "
                                    f"as '{f.filename}'.")
        if received_at:
            self._date(received_at, "date")
        entity = ImportFile(file_kind=file_kind, filename=(filename or "upload")[:200], sha256=digest,
                            size=len(content), content_b64=base64.b64encode(content).decode("ascii"),
                            source=source, received_at=(received_at or date.today().isoformat())[:10],
                            options=options)
        self._validate(entity)
        now = _now()
        entity.created_at = entity.updated_at = now
        self.repo.save(entity)
        stored = self.repo.get(ImportFile, entity.id) or entity
        # the audit entry holds the fingerprint, not the file's bytes
        listed = {key: v for key, v in stored.to_dict().items() if key != "content_b64"}
        from ..domain import audit
        self._audit("CREATE", "import_file", entity.id, f"{entity.filename} (sha256 {digest[:12]}…)",
                    changes={key: [None, v] for key, v in listed.items()}, state=audit.state_hash(stored))
        return entity

    @staticmethod
    def _archive_error(f: ImportFile) -> Optional[str]:
        """Why a file is not the one its checksum and size describe, or None."""
        try:
            data = base64.b64decode(f.content_b64, validate=True)
        except (ValueError, TypeError):
            return "the stored file cannot be read"
        if hashlib.sha256(data).hexdigest() != f.sha256:
            return "the file does not match its SHA-256"
        return None if len(data) == f.size else "the file does not have its recorded size"

    def _check_archive_import(self, files: List[ImportFile]) -> None:
        """An archived file is never changed by an import, and a new one must match its checksum."""
        from ..domain import audit
        for f in files:
            stored = self.repo.get(ImportFile, f.id)
            if stored is None:
                error = self._archive_error(f) or self._reference_error(f)
                if error:
                    raise ValidationError(f"The archived file '{f.filename}' cannot be imported: {error}.")
                continue
            f.created_at = f.created_at or stored.created_at
            if audit.diff(stored, f):
                raise ConflictError(f"The import changes the archived file '{stored.filename}'; "
                                    "archived files can only be added.")

    def check_archive(self, entries: List[AuditEntry]) -> List[Dict[str, Any]]:
        """
        Archived files that do not match their checksum, or are not the file that was first archived
        (an earlier version let an import replace both the file and its checksum).
        """
        first: Dict[str, Any] = {}
        for e in entries:  # oldest first
            if (e.entity_type == ImportFile.kind and e.action == "CREATE" and e.entity_id
                    and "sha256" in (e.changes or {})):
                first.setdefault(e.entity_id, (e.changes or {})["sha256"][1])
        errors = []
        for f in self.repo.list(ImportFile):
            error = self._archive_error(f)
            if error is None and first.get(f.id, f.sha256) != f.sha256:
                error = "the file was replaced after it was archived"
            if error:
                errors.append({"entity_type": f.kind, "entity_id": f.id, "error": f"{f.filename}: {error}"})
        return errors

    def _record_rows(self, file: ImportFile, rows: int) -> None:
        """How many rows were read: part of the archive record, written once."""
        file.rows = rows
        self.repo.save(file)
        from ..domain import audit
        stored = self.repo.get(ImportFile, file.id) or file
        self._audit("UPDATE", "import_file", file.id, f"{file.filename}: {rows} rows read",
                    changes={"rows": [0, rows]}, state=audit.state_hash(stored))

    def list_import_files(self, file_kind: Optional[str] = None) -> List[Dict[str, Any]]:
        files = [f for f in self.repo.list(ImportFile) if not file_kind or f.file_kind == file_kind]
        files.sort(key=lambda f: (f.received_at or "", f.created_at or ""), reverse=True)
        return [{key: v for key, v in f.to_dict().items() if key != "content_b64"} for f in files]

    def import_file_content(self, file_id: str) -> Tuple[str, bytes]:
        """(filename, bytes) of an archived file, checked against its SHA-256."""
        f = self._require(ImportFile, file_id, "Imported file")
        data = base64.b64decode(f.content_b64)
        if hashlib.sha256(data).hexdigest() != f.sha256:
            raise ConflictError(f"The archived file '{f.filename}' does not match its SHA-256 any more.")
        return f.filename, data

    # -- vulnerability scans -----------------------------------------------------------------------

    def import_scan(self, content: bytes, filename: str = "scan.csv", source: Optional[str] = None,
                    scan_date: Optional[str] = None, full_scan: bool = False,
                    business_unit_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Archives a vulnerability scan and updates the vulnerabilities from it.
        full_scan: the scan covered its hosts completely, so open vulnerabilities on
        those hosts that it does not report are fixed (for exports without a status). Only those that the
        same source found: another scanner's stay open, and `other_sources` says how many. A scan older than
        one already read is put in its place: the register is then read again from the archive.
        """
        self._check_size(content)
        if business_unit_id:
            self._open_unit(business_unit_id)
        day = (scan_date or date.today().isoformat())[:10]
        self._date(day, "scan_date")
        try:
            rows = k.parse_scan(content, filename, day)
        except ValueError as e:
            raise ValidationError(f"Could not read the scan: {e}") from e
        file = self._archive("vulnerability_scan", content, filename, source, day,
                             {"full_scan": bool(full_scan), "business_unit_id": business_unit_id})
        self._record_rows(file, len(rows))
        earlier = [f for f in self.repo.list(ImportFile) if f.file_kind == "vulnerability_scan" and f.id != file.id]
        if earlier and (any((f.received_at or "") > day for f in earlier)
                        or any(not v.entered_at for v in self.repo.list(Vulnerability))):  # read by an older version
            result = self._replay_scans()[file.id]
        else:
            result = self._apply_scan(file, rows)
        return {"file": {key: v for key, v in file.to_dict().items() if key != "content_b64"}, **result}

    def _apply_scan(self, file: ImportFile, rows: List[Dict[str, Any]],
                    ids: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """`ids`: by key, what a vulnerability was called before the scans were read again."""
        day = file.received_at or (file.created_at or "")[:10]
        assets = {a.name.strip().lower(): a for a in self.repo.list(Asset)}
        existing = {v.key: v for v in self.repo.list(Vulnerability)}
        counts = {"rows": len(rows), "new": 0, "updated": 0, "fixed": 0, "reopened": 0, "other_sources": 0}
        source = " ".join((file.source or "").split()).casefold()
        hosts, unmatched = set(), set()
        lists_closed = any(r["status"] == "FIXED" for r in rows)
        # the unit may have been merged into another since the file was received
        default_unit = self.current_unit_id(file.options.get("business_unit_id"))
        found = k.merge_rows(rows)
        for key, r in found.items():
            hosts.add(r["host"].strip().lower())
            asset = assets.get(r["host"].strip().lower())
            if asset is None:
                unmatched.add(r["host"])
            v = existing.get(key)
            fixed = r["status"] == "FIXED"
            entered = r["first_found"] if lists_closed else max(r["first_found"], day)
            if v is None:
                v = Vulnerability(key=key, host=r["host"], title=r["title"], severity=r["severity"],
                                  first_found=r["first_found"], last_found=r["last_found"],
                                  status="FIXED" if fixed else "OPEN",
                                  fixed_at=(r["fixed_at"] or day) if fixed else None, entered_at=entered)
                v.id = (ids or {}).get(key, v.id)
                counts["new"] += 1
                existing[key] = v
            else:
                was_fixed = v.status == "FIXED"
                v.first_found = min(v.first_found, r["first_found"])
                v.last_found = max(v.last_found, r["last_found"])
                v.entered_at = min(v.entered_at or entered, entered)
                v.title, v.severity = r["title"], r["severity"]
                if fixed and not was_fixed:
                    v.status, v.fixed_at = "FIXED", r["fixed_at"] or day
                    counts["fixed"] += 1
                elif not fixed and was_fixed and r["last_found"] > (v.fixed_at or ""):
                    v.status, v.fixed_at = "OPEN", None  # found again after it was fixed
                    counts["reopened"] += 1
                else:
                    counts["updated"] += 1
            if v.status == "FIXED":
                v.seen_by = {}
            elif not fixed:
                v.seen_by = {**v.seen_by, source: max(v.seen_by.get(source, ""), day)}
            v.plugin_id, v.cve, v.import_file_id = r["plugin_id"], k.join_cves(v.cve, r["cve"]), file.id
            v.asset_id = asset.id if asset else None
            v.business_unit_id = asset.business_unit_id if asset else default_unit
            v.created_at = v.created_at or _now()
            v.updated_at = _now()
            self.repo.save(v)
        if file.options.get("full_scan"):
            for v in existing.values():
                if v.key in found or v.status != "OPEN" or v.host.strip().lower() not in hosts \
                        or v.first_found > day:
                    continue
                if source in v.seen_by and v.seen_by[source] <= day:   # this scanner does not find it any more
                    v.seen_by = {s: d for s, d in v.seen_by.items() if s != source}
                    if not v.seen_by:
                        v.status, v.fixed_at = "FIXED", day
                        counts["fixed"] += 1
                    v.updated_at = _now()
                    self.repo.save(v)
                if v.status == "OPEN":
                    counts["other_sources"] += 1
        return {**counts, "unmatched_hosts": sorted(unmatched)}

    def rebuild_vulnerabilities(self) -> Dict[str, int]:
        """Reads every archived scan again, oldest first (e.g. after a restore or a fix in the reader)."""
        result = self._rebuild_vulnerabilities()
        self._audit("REBUILD", "vulnerability", None,
                    f"vulnerabilities rebuilt from {result['scans']} archived scans")
        return result

    def _rebuild_vulnerabilities(self) -> Dict[str, int]:
        """The derived register from the archive (no audit entry: called by imports, which record themselves)."""
        scans = self._replay_scans()
        return {"scans": len(scans), "vulnerabilities": len(self.repo.list(Vulnerability))}

    def _replay_scans(self) -> Dict[str, Dict[str, Any]]:
        """Reads every archived scan again in the order they were made; what each of them changed, by file."""
        ids = {v.key: v.id for v in self.repo.list(Vulnerability)}
        for i in ids.values():
            self.repo.delete(Vulnerability, i)
        out = {}
        scans = sorted((f for f in self.repo.list(ImportFile) if f.file_kind == "vulnerability_scan"),
                       key=lambda f: (f.received_at or "", f.created_at or ""))
        for f in scans:
            _, data = self.import_file_content(f.id)
            out[f.id] = self._apply_scan(f, k.parse_scan(data, f.filename, f.received_at), ids)
        return out

    def kri_unknown(self, vulnerabilities: List[Dict[str, Any]]) -> Callable[[Kri, str], Optional[str]]:
        """Asks why a KRI has no value on a day, when what would show it is missing or too old."""
        scans = [f.received_at for f in self.repo.list(ImportFile)
                 if f.file_kind == "vulnerability_scan" and f.received_at]
        data = self.exploit_data()
        return lambda x, day: k.why_unknown(x.metric, x.params, day, vulnerabilities, scans, bool(data["kev"]),
                                            bool(data["epss"]))

    def scanned_since(self) -> Optional[str]:
        """The day of the first archived scan; None without any."""
        return min((f.received_at for f in self.repo.list(ImportFile)
                    if f.file_kind == "vulnerability_scan" and f.received_at), default=None)

    def seen_from(self, v: Vulnerability, since: Optional[str]) -> str:
        """When we could first see it. For one read by an older version: no earlier than the first scan (`since`)."""
        return v.entered_at or max(v.first_found, since or v.first_found)

    def list_vulnerabilities(self, status: Optional[str] = None, severity: Optional[str] = None,
                             host: Optional[str] = None) -> List[Vulnerability]:
        out = self.repo.list(Vulnerability)
        if status:
            out = [v for v in out if v.status == status.upper()]
        if severity:
            out = [v for v in out if k.at_least(v.severity, severity.upper())]
        if host:
            out = [v for v in out if host.lower() in v.host.lower()]
        return sorted(out, key=lambda v: (k.SEVERITY_RANK.get(v.severity, 9), v.first_found, v.host))

    def exploitable_vulnerabilities(self, limit: int = 50) -> Dict[str, Any]:
        """
        The open vulnerabilities that KEV says are exploited, or EPSS says are likely to be, most likely
        first; and the totals: how many are in KEV, and how many of the open CVEs EPSS expects to be seen
        exploited in the next 30 days: somewhere in the world, not at you, and each CVE once.
        """
        from ..domain import exploit
        data = self.exploit_data()
        rows = [self._with_exploit(v, data) for v in self.repo.list(Vulnerability) if v.status == "OPEN"]
        with_cve = [r for r in rows if r.get("cve")]
        kev = [r for r in rows if r["kev_added"]]
        scored = [r for r in rows if r["epss"] is not None]
        notes = []
        if not data["kev"]:
            notes.append("No CISA KEV catalogue is uploaded (Reference data).")
        if not data["epss"]:
            notes.append("No EPSS scores are uploaded (Reference data): FIRST publishes them every day.")
        elif scored and len(scored) < len(with_cve):
            notes.append(f"{len(with_cve) - len(scored)} open vulnerabilities with a CVE have no EPSS score: "
                         "import a newer EPSS file after a new scan.")
        if len(with_cve) < len(rows):
            notes.append(f"{len(rows) - len(with_cve)} open vulnerabilities have no CVE number, so neither "
                         "KEV nor EPSS says anything of them.")
        ranked = sorted((r for r in rows if r["kev_added"] or (r["epss"] or 0) > 0),
                        key=lambda r: (not r["kev_added"], -(r["epss"] or 0), r["host"]))
        keep = ("id", "host", "title", "severity", "cve", "first_found", "business_unit_id", "asset_id",
                "kev_added", "kev_ransomware", "epss", "epss_percentile")
        return {"open": len(rows), "with_cve": len(with_cve), "in_kev": len(kev),
                "in_kev_ransomware": sum(1 for r in kev if r["kev_ransomware"]),
                "expected_exploited_30_days": k.expected_exploited(scored),
                "cves": len({c for r in with_cve for c in exploit.cves(r["cve"]) or [r["cve"].upper()]}),
                "kev_version": data["kev_version"], "epss_date": data["epss_date"],
                "vulnerabilities": [{x: r.get(x) for x in keep} for r in ranked[:max(1, min(limit, 1000))]],
                "notes": notes}

    def vulnerability_summary(self) -> Dict[str, Any]:
        today = date.today().isoformat()
        vulns = self.repo.list(Vulnerability)
        open_ = [v for v in vulns if v.status == "OPEN"]
        by_sev = {s: sum(1 for v in open_ if v.severity == s) for s in SEVERITIES}
        oldest = {s: max((k.days_between(v.first_found, today) for v in open_ if v.severity == s), default=None)
                  for s in SEVERITIES}
        return {"open": len(open_), "fixed": len(vulns) - len(open_), "open_by_severity": by_sev,
                "oldest_open_days": oldest, "hosts": len({v.host.lower() for v in open_}),
                "unmatched_hosts": sorted({v.host for v in open_ if not v.asset_id})[:50],
                "scans": len([f for f in self.repo.list(ImportFile) if f.file_kind == "vulnerability_scan"])}

    # -- findings --------------------------------------------------------------------------------

    def create_finding(self, title: str, found_at: str, **optional: Any) -> Finding:
        return self._create(Finding, title=title, found_at=found_at, **optional)

    def get_finding(self, finding_id: str) -> Finding:
        return self._require(Finding, finding_id, "Finding")

    def list_findings(self, status: Optional[str] = None, source_type: Optional[str] = None,
                      control_id: Optional[str] = None) -> List[Finding]:
        out = self.repo.list(Finding)
        if status:
            out = [f for f in out if f.status == status.upper()]
        if source_type:
            out = [f for f in out if f.source_type == source_type.upper()]
        if control_id:
            out = [f for f in out if f.control_id == control_id]
        return sorted(out, key=lambda f: (f.found_at, f.title), reverse=True)

    def update_finding(self, finding_id: str, **changes: Any) -> Finding:
        """With segregation of duties a finding is closed or accepted by someone other than who recorded it."""
        return self._update(Finding, finding_id, changes)

    def delete_finding(self, finding_id: str) -> None:
        self._delete(Finding, finding_id)

    def _report_of(self, title: Optional[str]) -> Dict[str, Any]:
        """What a findings list's title says: the report's name and year, and the solution and customer it names."""
        found: Dict[str, Any] = {"report_name": title, "report_year": k.report_year(title),
                                 "service_id": None, "customer_id": None}
        text = (title or "").casefold()
        candidates: Dict[str, List[Tuple[str, str]]] = {
            "service_id": [(x.id, x.name.strip()) for x in self.repo.list(Service)],
            "customer_id": [(x.id, x.name.strip()) for x in self.repo.list(Customer)]}
        for key, named in candidates.items():
            hits = [(i, n) for i, n in named if n and n.casefold() in text]
            longest = max((len(n) for _, n in hits), default=0)
            best = [i for i, n in hits if len(n) == longest]
            if len(best) == 1:     # the most specific name it contains; two of the same length say nothing
                found[key] = best[0]
        return found

    def preview_findings(self, content: bytes, filename: str = "findings.csv", source_type: str = "AUDIT",
                         report_date: Optional[str] = None, closed_fill: Optional[str] = None) -> Dict[str, Any]:
        """
        What a findings list would give, nothing stored: the rows, the report it is from (from the title above
        the column headers: its name, year, and the solution and customer it names), the rows closed because
        they are grey, and warnings. The import takes the report's fields as given, so they can be corrected.
        """
        self._check_size(content)
        self._enum(source_type, FINDING_SOURCES, "source_type")
        info: Dict[str, Any] = {}
        try:
            rows = k.parse_findings(content, filename, source_type, report_date, closed_fill, info)
        except ValueError as e:
            raise ValidationError(f"Could not read the findings: {e}") from e
        report = self._report_of(info.get("title"))
        return {"rows": len(rows), "title": info.get("title"), **report,
                "closed": sum(1 for r in rows if r["status"] == "CLOSED"),
                "closed_by_colour": info.get("closed_by_colour", 0), "warnings": info.get("warnings", []),
                "findings": [{key: r[key] for key in ("reference", "title", "severity", "status", "iso_control")}
                             for r in rows]}

    def import_findings(self, content: bytes, filename: str = "findings.csv", source: Optional[str] = None,
                        source_type: str = "AUDIT", report_date: Optional[str] = None,
                        report_name: Optional[str] = None, report_year: Optional[int] = None,
                        service_id: Optional[str] = None, customer_id: Optional[str] = None,
                        default_status: Optional[str] = None, closed_fill: Optional[str] = None,
                        from_title: bool = True) -> Dict[str, Any]:
        """
        Archives a findings list (CSV or Excel) and creates or updates its findings.
        A row with a reference updates the finding with that reference from the same
        kind of source; otherwise one with the same title and date; otherwise it is new.
        The report the findings are from (name, year, solution, customer) is what is given, else what the
        title above the column headers says (from_title). default_status: for the rows that give none.
        A row with a grey background (or the colour closed_fill) is closed.
        """
        self._check_size(content)
        self._enum(source_type, FINDING_SOURCES, "source_type")
        if default_status is not None:
            self._enum(default_status, FINDING_STATUSES, "default_status")
        if report_date:
            self._date(report_date, "report_date")
        for kind, value in ((Service, service_id), (Customer, customer_id)):
            if value is not None:
                self._require(kind, value, kind.__name__)
        info: Dict[str, Any] = {}
        try:
            rows = k.parse_findings(content, filename, source_type, report_date, closed_fill, info)
        except ValueError as e:
            raise ValidationError(f"Could not read the findings: {e}") from e
        titled = self._report_of(info.get("title")) if from_title else {}
        report = {"report_name": report_name or titled.get("report_name"),
                  "report_year": report_year or titled.get("report_year"),
                  "service_id": service_id or titled.get("service_id"),
                  "customer_id": customer_id or titled.get("customer_id")}
        lookups = {
            "control": {c.name.strip().lower(): c.id for c in self.repo.list(Control)},
            "business_unit": {u.name.strip().lower(): u.id for u in self.repo.list(BusinessUnit)
                              if not u.closed_on},
            "supplier": {s.name.strip().lower(): s.id for s in self.repo.list(Supplier)},
            "owner": {p.name.strip().lower(): p.id for p in self.repo.list(Person)},
        }
        errors = []
        for n, r in enumerate(rows, start=1):
            for col in lookups:
                if col == "owner":
                    continue    # a responsible person not in RiskMesh is kept in the text, not refused
                if r[col] and r[col].strip().lower() not in lookups[col]:
                    errors.append(f"finding {n} ('{r['title'][:40]}'): no {col.replace('_', ' ')} called '{r[col]}'")
        if errors:
            raise ValidationError("Could not read the findings: " + "; ".join(errors[:10]))
        warnings = list(info.get("warnings", []))
        file = self._archive("findings", content, filename, source, report_date,
                             {"source_type": source_type, **{key: v for key, v in report.items() if v is not None}})
        self._record_rows(file, len(rows))
        stored = self.repo.list(Finding)
        created = updated = unchanged = 0
        by_title: List[str] = []
        for r in rows:
            owner = r["owner"]
            owner_id = lookups["owner"].get((owner or "").strip().lower())
            description = r["description"]
            if owner and not owner_id:
                description = "\n\n".join(x for x in (description, f"Responsible: {owner}") if x)
            data = {"title": r["title"], "reference": r["reference"], "severity": r["severity"],
                    "found_at": r["found_at"], "status": r["status"] or default_status, "due_at": r["due_at"],
                    "closed_at": r["closed_at"], "iso_control": r["iso_control"], "source_type": r["source_type"],
                    "description": description, "import_file_id": file.id,
                    "control_id": lookups["control"].get((r["control"] or "").lower()),
                    "business_unit_id": lookups["business_unit"].get((r["business_unit"] or "").lower()),
                    "supplier_id": lookups["supplier"].get((r["supplier"] or "").lower()),
                    "owner_id": owner_id, "auditor_contact": r.get("auditor_contact"), **report}
            # the same reference in another report (or year) is another finding
            # without one, or where one side has none, the title and date decide; never across two references
            # or two reports, where the same title is another finding
            match = next((f for f in stored if r["reference"] and f.reference == r["reference"]
                          and f.source_type == r["source_type"] and f.report_name == report["report_name"]
                          and f.report_year == report["report_year"]), None) or \
                next((f for f in stored if f.title.lower() == r["title"].lower() and f.found_at == r["found_at"]
                      and not (r["reference"] and f.reference and f.reference != r["reference"])
                      and not (report["report_name"] and f.report_name and f.report_name != report["report_name"])
                      and not (report["report_year"] and f.report_year and f.report_year != report["report_year"])),
                     None)
            if match is not None and (not r["reference"] or match.reference != r["reference"]):
                by_title.append(r["title"][:60])
            if match is None:
                new = {key: v for key, v in data.items() if v is not None}  # the model's defaults for the rest
                with from_archived_list():
                    stored.append(self.create_finding(**new))
                created += 1
                continue
            # keep what the list does not say (e.g. a control set by hand)
            changes = {key: v for key, v in data.items()
                       if v is not None and key != "import_file_id" and getattr(match, key) != v}
            if changes:
                self.update_finding(match.id, **changes)
                updated += 1
            else:
                unchanged += 1
        if by_title:
            warnings.append(f"{len(by_title)} matched by title and date alone, without a common reference; check "
                            f"that they are the same findings: {'; '.join(by_title[:10])}")
        return {"file": {key: v for key, v in file.to_dict().items() if key != "content_b64"},
                "rows": len(rows), "created": created, "updated": updated, "unchanged": unchanged,
                **report, "closed_by_colour": info.get("closed_by_colour", 0), "warnings": warnings}

    def finding_summary(self) -> Dict[str, Any]:
        today = date.today().isoformat()
        items = self.repo.list(Finding)
        open_ = [f for f in items if f.status in ("OPEN", "IN_PROGRESS")]
        return {"open": len(open_), "overdue": sum(1 for f in open_ if f.due_at and f.due_at < today),
                "open_by_severity": {s: sum(1 for f in open_ if f.severity == s) for s in SEVERITIES},
                "open_by_source": {s: sum(1 for f in open_ if f.source_type == s) for s in FINDING_SOURCES},
                "unmapped": sum(1 for f in items if not f.control_id and not f.iso_control)}

    # -- KRIs -----------------------------------------------------------------------------------

    def create_kri(self, name: str, metric: str = "manual", **optional: Any) -> Kri:
        return self._create(Kri, name=name, metric=metric, **optional)

    def get_kri(self, kri_id: str) -> Kri:
        return self._require(Kri, kri_id, "KRI")

    def list_kris(self) -> List[Kri]:
        return sorted(self.repo.list(Kri), key=lambda x: x.name.lower())

    def update_kri(self, kri_id: str, **changes: Any) -> Kri:
        return self._update(Kri, kri_id, changes)

    def delete_kri(self, kri_id: str) -> None:
        self._delete(Kri, kri_id)

    def create_kri_reading(self, kri_id: str, date: str, value: float, **optional: Any) -> KriReading:
        kri = self.get_kri(kri_id)
        if kri.metric != "manual":
            raise ValidationError(f"'{kri.name}' is computed from the data; readings are for manual KRIs.")
        return self._create(KriReading, kri_id=kri_id, date=date, value=value, **optional)

    def list_kri_readings(self, kri_id: str) -> List[KriReading]:
        return sorted(self.repo.list(KriReading, kri_id=kri_id), key=lambda r: r.date)

    def update_kri_reading(self, reading_id: str, **changes: Any) -> KriReading:
        return self._update(KriReading, reading_id, changes)

    def delete_kri_reading(self, reading_id: str) -> None:
        self._delete(KriReading, reading_id)

    def _kri_data(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        data = self.exploit_data()
        since = self.scanned_since()
        return ([{**self._with_exploit(v, data), "entered_at": self.seen_from(v, since)}
                 for v in self.repo.list(Vulnerability)],
                [f.to_dict() for f in self.repo.list(Finding)])

    def kri_overview(self, as_of: Optional[str] = None, months: int = 12) -> Dict[str, Any]:
        """
        Every KRI now and month by month back, its status, and the driver levels the KRIs suggest. One about
        vulnerabilities has no value without a scan, or when the newest is older than its `max_scan_age`; `why` says so.
        """
        day = (as_of or date.today().isoformat())[:10]
        self._date(day, "as_of")
        months = max(0, min(int(months), 60))
        vulns, findings = self._kri_data()
        unknown = self.kri_unknown(vulns)
        drivers = {d.id: d for d in self.repo.list(Driver)}
        dates = k.month_ends(day, months)
        rows = []
        by_driver: Dict[str, List[Tuple[str, float]]] = {}
        for x in self.list_kris():
            readings = [r.to_dict() for r in self.list_kri_readings(x.id)] if x.metric == "manual" else []
            values = [None if unknown(x, d) else k.metric_value(x.metric, x.params, d, vulns, findings, readings)
                      for d in dates]
            trend = [{"date": d, "value": v} for d, v in zip(dates, values)]
            value = values[-1]
            suggested = k.suggested_level(value, x.green, x.red, x.driver_at_green, x.driver_at_red) \
                if x.driver_id else None
            if suggested is not None and x.driver_id:
                by_driver.setdefault(x.driver_id, []).append((x.name, suggested))
            previous = next((v for v in reversed(values[:-1]) if v is not None), None)
            rows.append({
                "id": x.id, "name": x.name, "metric": x.metric, "label": k.METRIC_INFO[x.metric]["label"],
                "params": {**k.METRIC_INFO[x.metric]["params"], **x.params}, "unit": x.unit,
                "green": x.green, "red": x.red, "higher_is_better": x.higher_is_better,
                "value": value, "status": k.status(value, x.green, x.red, x.higher_is_better),
                "why": unknown(x, day),
                "change": None if value is None or previous is None else value - previous,
                "trend": trend,
                "driver": ({"id": x.driver_id, "name": drivers[x.driver_id].name,
                            "level": drivers[x.driver_id].level, "suggested": suggested}
                           if x.driver_id in drivers else None),
                "business_unit_id": x.business_unit_id, "owner_id": x.owner_id, "description": x.description,
            })
        suggestions = []
        acting: Dict[str, List[str]] = {}
        for c in self.repo.list(Control):
            # where another application says what is implemented, built_in says whether the effect was built in
            did = None if (c.built_in or {}).get("driver_out") else (c.built_in or {}).get("driver") or (
                c.driver_id if c.driver_reduction and c.implementation_status == "IMPLEMENTED"
                and not self.status_kept_elsewhere() else None)
            if did:
                acting.setdefault(did, []).append(c.name)
        for did, items in sorted(by_driver.items(), key=lambda kv: drivers[kv[0]].name.lower()):
            level = round(sum(v for _, v in items) / len(items), 3)
            suggestions.append({"driver_id": did, "name": drivers[did].name, "level": drivers[did].level,
                                "suggested": level, "kris": [n for n, _ in items],
                                "controls": acting.get(did, []),
                                "note": "What the KRIs measure already has the effect of " + ", ".join(acting[did])
                                        + " in it: the level they suggest replaces the effect that was built in, and "
                                          "does not come on top of it." if did in acting else None})
        return {"as_of": day, "kris": rows, "driver_suggestions": suggestions,
                "vulnerabilities": self.vulnerability_summary(), "findings": self.finding_summary(),
                "metrics": {m: dict(info) for m, info in k.METRIC_INFO.items()}}

    def apply_kri_suggestion(self, driver_id: str) -> Driver:
        """Sets the driver's level to what its KRIs suggest (recorded with the KRIs as the basis)."""
        s = next((x for x in self.kri_overview(months=0)["driver_suggestions"] if x["driver_id"] == driver_id), None)
        if s is None:
            raise ValidationError("No KRI with a value and a level mapping points to this driver.")
        basis = f"level from KRIs: {', '.join(s['kris'])} (suggested {s['suggested']:g})"
        with self.context(reason=f"{self.reason} - {basis}" if self.reason else basis):
            return self.update_driver(driver_id, level=s["suggested"])

    # -- control failure rates --------------------------------------------------------------------

    def control_failure_rates(self, years: float = 3.0, by_reference: bool = False) -> List[Dict[str, Any]]:
        """
        Per control: tests (passed / partial / failed) and findings against it over the last
        `years`, and the share of the time it fails. A test with a sample counts by its items and its
        exceptions; one without as one check (a partial one half failed). A finding counts as a failed check,
        unless it came from a test that is counted already. The prior comes from the effectiveness rating.

        A finding counts for the control named on it. With by_reference, a finding without a
        control also counts by its ISO reference, shared by the controls with that reference (each
        1/n of it), except detective controls: finding things is what they are for. Without it, such
        findings are only reported on the row. A finding on a supplier (e.g. a deviation in its
        assurance report) is about the supplier's controls, never ours.
        """
        since = (date.today() - timedelta(days=int(365.25 * years))).isoformat()
        tests: Dict[str, List[ControlEvent]] = {}
        for ev in self.repo.list(ControlEvent):
            if ev.date[:10] >= since and ev.status in ("PASSED", "FAILED", "PARTIAL"):
                tests.setdefault(ev.control_id, []).append(ev)
        counted = {e.id for events in tests.values() for e in events}
        recent = [f for f in self.repo.list(Finding)
                  if f.found_at >= since and not (f.supplier_id and not f.control_id)]
        findings = [f for f in recent if f.test_id not in counted]
        controls = sorted(self.repo.list(Control), key=lambda c: c.name.lower())
        refs_of = {c.id: {k.iso_control(r) for r in c.iso_refs if r} for c in controls}
        takes = {c.id: by_reference and c.control_type != "DETECTIVE" for c in controls}
        sharing: Dict[str, int] = {}
        for f in findings:
            if not f.control_id and f.iso_control:
                sharing[f.id] = sum(1 for c in controls if takes[c.id] and f.iso_control in refs_of[c.id])
        out = []
        for c in controls:
            refs = refs_of[c.id]
            named = [f for f in findings if f.control_id == c.id]
            matching = [f for f in findings if not f.control_id and f.iso_control and f.iso_control in refs]
            by_ref = matching if takes[c.id] else []
            mine = named + by_ref
            weight = len(named) + sum(1.0 / sharing[f.id] for f in by_ref)
            t = tests.get(c.id, [])
            counts = [k.test_counts(e.status, e.sample_size, e.exceptions, e.dimension) for e in t]
            failed, checks = sum(x[0] for x in counts), sum(x[1] for x in counts)
            estimate, prior = k.failure_rate(failed + weight, checks + weight, c.effectiveness_rating)
            works = 1.0 - estimate
            out.append({
                "id": c.id, "name": c.name, "iso_refs": c.iso_refs, "status": c.implementation_status,
                "tests": len(t), "failed_tests": failed, "checks": checks, "findings": len(mine),
                "findings_from_tests": sum(1 for f in recent if f.control_id == c.id and f.test_id in counted),
                "findings_by_reference": len(by_ref), "finding_weight": round(weight, 4),
                "unnamed_with_reference": len(matching) - len(by_ref),
                "reference_note": (
                    f"{len(by_ref)} finding(s) are matched by their ISO reference only, shared with the other controls "
                    "that have it. Name the control on the finding to count it where it belongs." if by_ref else
                    f"{len(matching)} finding(s) without a control have this control's ISO reference and are not "
                    "counted" + (" (a detective control: finding things is its job)" if by_reference else
                                 " (counting them by reference is a choice)") +
                    ". Name the control on a finding to count it." if matching else None),
                "finding_titles": [f.title for f in sorted(mine, key=lambda f: f.found_at, reverse=True)][:10],
                "prior": prior, "failure_rate": round(estimate, 4), "current_failure_rate": c.failure_rate,
                "frequency_reduction": c.frequency_reduction, "impact_reduction": c.impact_reduction,
                "effective_frequency_reduction": (c.frequency_reduction or 0) * works
                if c.frequency_reduction else None,
                "evidence": round(checks + weight, 4),
            })
        return out

    def apply_failure_rate(self, control_id: str, years: float = 3.0, by_reference: bool = False) -> Control:
        row = next((r for r in self.control_failure_rates(years, by_reference) if r["id"] == control_id), None)
        if row is None:
            self._require(Control, control_id, "Control")
            raise ValidationError("No failure rate for this control.")
        basis = (f"failure rate from {row['tests']} tests ({row['failed_tests']:g} failures in {row['checks']:g} "
                 "checks) and "
                 f"{row['findings']} findings over {years:g} years"
                 + (" (findings also by ISO reference)" if by_reference else ""))
        with self.context(reason=f"{self.reason} - {basis}" if self.reason else basis):
            return self.update_control(control_id, failure_rate=row["failure_rate"])


KRI_WRITE_METHODS = ("import_scan", "rebuild_vulnerabilities", "import_findings", "create_finding",
                     "update_finding", "delete_finding", "create_kri", "update_kri", "delete_kri",
                     "create_kri_reading", "update_kri_reading", "delete_kri_reading", "apply_kri_suggestion",
                     "apply_failure_rate")
