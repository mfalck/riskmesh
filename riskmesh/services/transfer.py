"""
Everything out and in again. A backup is a complete copy with the audit trail, restored exactly as it was; an export is
the data alone, and importing one follows the rules of the register and is recorded entity by entity. Nothing is
written until all of it has been checked.
"""

from collections import Counter
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, cast

from ..domain import audit
from ..domain.errors import ConflictError, NotFoundError, ValidationError
from ..domain.models import (
    BACKUP_TYPES,
    DATA_TYPES,
    ENTITY_TYPES,
    REFERENCES,
    ApiToken,
    AuditAnchor,
    AuditEntry,
    BusinessUnit,
    Entity,
    ImportFile,
    OrgEvent,
    OrgNode,
    Risk,
    SandboxRecord,
    Threat,
)
from .core import ServiceCore, _now, _package_version

TRANSFER_WRITE_METHODS = ("import_data",)

EXPORT_VERSION = "3.0"
BACKUP_FORMAT_VERSION = 1  # backup_data(); restore_data() reads only this version


class DataTransfer(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        @contextmanager
        def _accountability_batch(self, batch: Dict[Any, List[Any]], replace: bool) -> Iterator[None]: ...
        def _check_archive_import(self, files: List[ImportFile]) -> None: ...
        def _check_node(self, node: OrgNode, nodes: Optional[Sequence[OrgNode]] = None) -> None: ...
        @staticmethod
        def _check_placement(risk: Risk, nodes: Dict[str, Any]) -> None: ...
        def _currency_import(self, data: Dict[str, Any], batch: Dict[Any, List[Any]], replace: bool) -> None: ...
        def _descendant_ids(self, unit_id: str, units: Optional[List[BusinessUnit]] = None) -> List[str]: ...
        def _hold_back_releases(self) -> int: ...
        _import_threats: Optional[Dict[str, Threat]]
        def _number_units(self, units: Sequence[BusinessUnit], others: Iterable[BusinessUnit] = (),
                          events: Optional[Sequence[OrgEvent]] = None) -> None: ...
        def _rebuild_vulnerabilities(self) -> Dict[str, int]: ...
        @staticmethod
        def _same_assessment(key: Optional[str], inputs: Any, stored: Risk) -> bool: ...
        def _sandbox_import(self, batch: Dict[Any, List[Any]], replace: bool) -> None: ...
        def _sync_history(self, effective_date: Optional[str] = None, note: Optional[str] = None) -> None: ...
        @property
        def currency_code(self) -> str: ...
        def list_anchors(self) -> List[AuditAnchor]: ...
        def missing_anchors(self, kept: List[Dict[str, Any]],
                            entries_by_seq: Dict[int, AuditEntry]) -> List[Dict[str, Any]]: ...
        def verify_audit(self, check_data: bool = True, against: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...

    def backup_data(self) -> Dict[str, Any]:
        """
        A complete copy: risk data, audit trail, runs and users. Unlike
        export_data() it can rebuild a system with its history intact, also on
        a different backend. Contains password hashes: keep backups as
        confidential as the database itself. Login sessions and API keys are
        not in it (see restore_data).
        """
        content = {cls.kind: [e.to_dict() for e in self.repo.list(cls)] for cls in BACKUP_TYPES}
        head = self.repo.latest(AuditEntry, "seq")
        return {
            "format": "riskmesh-backup",
            "format_version": BACKUP_FORMAT_VERSION,
            "package_version": _package_version(),
            "created_at": _now(),
            "audit_head_seq": head.seq if head else 0,
            "audit_head_hash": head.hash if head else audit.GENESIS,
            "content_sha256": audit.sha256(content),
            "content": content,
        }

    def restore_data(self, backup: Dict[str, Any], force: bool = False,
                     accept_failed_verification: bool = False, accept_lost_anchors: bool = False) -> Dict[str, Any]:
        """A backup brought back as it was, also what ContractMesh or AssuranceMesh owns: see _restore_data."""
        with self.syncing():
            return self._restore_data(backup, force, accept_failed_verification, accept_lost_anchors)

    def _restore_data(self, backup: Dict[str, Any], force: bool = False,
                      accept_failed_verification: bool = False, accept_lost_anchors: bool = False) -> Dict[str, Any]:
        """
        Restores a backup into this (empty) storage exactly as it was. With force=True existing
        data is deleted first.

        Nothing is kept unless the restored data passes: the backup's shape and checksum are
        checked first, then the audit chain and the data are verified, and the head the backup
        declares compared, inside the same transaction. A backup that fails is refused and the
        storage keeps what it had. The checksum alone proves nothing: whoever rewrites a backup
        can compute it again. accept_failed_verification=True keeps a backup that fails (to
        recover a system whose own verification already failed) and reports the failure.

        The restored log ends with a RESTORE entry: what was restored, over what. A backup that lacks anchors
        the storage has is older than they are, or was rewritten; it is refused unless
        accept_lost_anchors=True, which is recorded too.

        Login sessions and API keys are never restored, also not from older backups that contain
        them: users log in again and create new API keys. The audit trail does not record them in
        a form verify_audit() can compare, so a backup rewritten with a token whose secret the
        writer knows would otherwise be restored as valid.
        """
        content = self._backup_content(backup)
        replaced = self.repo.latest(AuditEntry, "seq")
        known = [a.to_dict() for a in self.list_anchors()]
        lost: List[Dict[str, Any]] = []
        self._settings_noted = False   # the restored log may have others
        try:
            with self.repo.transaction():
                if any(self.repo.list(cls) for cls in ENTITY_TYPES):
                    if not force:
                        raise ConflictError("The target storage is not empty; restore with force=True to replace it.")
                    self.repo.clear()
                counts = {}
                for cls in BACKUP_TYPES:
                    rows = content.get(cls.kind, [])
                    for row in rows:
                        try:
                            self.repo.save(cls.from_dict(row))
                        except (TypeError, ValueError, KeyError) as e:
                            raise ValidationError(f"The backup's {cls.kind} {row['id']} cannot be read: {e}") from e
                    counts[cls.kind] = len(rows)
                self._head = None
                self._last_audit_ts = None
                result = self.verify_audit()
                for field, name in (("head_seq", "audit_head_seq"), ("head_hash", "audit_head_hash")):
                    if result[field] != backup.get(name):
                        result["ok"] = False
                        result["chain_errors"].append({"seq": result["head_seq"], "error":
                                                       f"the restored chain's head differs from the backup's {name}"})
                if not result["ok"] and not accept_failed_verification:
                    problems = [e["error"] for e in result["chain_errors"] + result["data_errors"]
                                + result["anchor_errors"]]
                    raise ValidationError(
                        "The backup failed verification and was not restored; the storage is unchanged. "
                        + "; ".join(problems[:5]) + (f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""))
                lost = self.missing_anchors(known, {e.seq: e for e in self.repo.list(AuditEntry)})
                if lost and not accept_lost_anchors:
                    raise ConflictError(
                        f"The backup does not contain {len(lost)} of the {len(known)} anchors that are here (the "
                        f"newest at entry #{max(a['seq'] for a in lost)}): it is older than them, or its log was "
                        "rewritten. Nothing was restored. To go back to it anyway, accept losing them "
                        "(--accept-lost-anchors); that is recorded in the log.")
                self._audit("RESTORE", "data", None,
                            f"backup of {backup.get('created_at')} restored"
                            + (f" over a log of {replaced.seq} entries" if replaced else "")
                            + (f"; {len(lost)} anchors were lost" if lost else "")
                            + ("" if result["ok"] else "; it did not pass verification"),
                            changes={"head": [replaced.hash if replaced else None, result["head_hash"]],
                                     "content_sha256": [None, backup.get("content_sha256")]})
                held = self._hold_back_releases()
        finally:
            self._head = None  # a refused restore leaves the chain as it was; read its head again
            self._last_audit_ts = None
        return {"restored": counts, "verification": result, "lost_anchors": lost,
                "releases_held_back": held,
                "tokens_not_restored": len(content.get(ApiToken.kind) or [])}

    @staticmethod
    def _backup_content(backup: Any) -> Dict[str, Any]:
        """The content of a backup whose format, shape and checksum are right."""
        if not isinstance(backup, dict) or backup.get("format") != "riskmesh-backup":
            raise ValidationError("Not a RiskMesh backup file (use import for exports).")
        if backup.get("format_version") != BACKUP_FORMAT_VERSION:
            raise ValidationError(f"Backup format version {backup.get('format_version')!r} cannot be restored by this "
                                  f"version of RiskMesh (it reads version {BACKUP_FORMAT_VERSION}).")
        content = backup.get("content")
        if not isinstance(content, dict):
            raise ValidationError("The backup has no content.")
        known = {cls.kind for cls in ENTITY_TYPES}
        unknown = sorted(str(k) for k in content if k not in known)
        if unknown:
            raise ValidationError("The backup has data this version of RiskMesh does not know: "
                                  + ", ".join(unknown[:5]) + ".")
        for kind, rows in content.items():
            if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"]
                                                     for r in rows):
                raise ValidationError(f"The backup's {kind} is not a list of records with an id.")
            if len({r["id"] for r in rows}) != len(rows):
                raise ValidationError(f"The backup has the same id twice in {kind}.")
        if audit.sha256(content) != backup.get("content_sha256"):
            raise ValidationError("The backup file is damaged or was modified (checksum mismatch).")
        return content

    def export_data(self) -> Dict[str, Any]:
        return {"version": EXPORT_VERSION, "currency": self.currency_code,
                **{cls.collection: [e.to_dict() for e in self.repo.list(cls)] for cls in DATA_TYPES}}

    def import_data(self, data: Dict[str, Any], replace: bool = True) -> Dict[str, int]:
        """
        An export brought back: see _import_data. Only one that replaces everything (for administrators) is
        taken as it is; a merge follows the same rules as changing the entities one by one, both for what
        ContractMesh or AssuranceMesh owns and for evidence (duties.py).
        """
        if not replace:
            return self._import_data(data, replace)
        with self.syncing():
            return self._import_data(data, replace)

    def _import_data(self, data: Dict[str, Any], replace: bool = True) -> Dict[str, int]:
        """
        Imports an export (or any subset of its lists). Everything is parsed
        and validated before anything is written; references must point to
        entities in the file or (with replace=False) already stored.
        With replace=True existing data is cleared first.
        """
        try:
            batch = {cls: [cls.from_dict(d) for d in data.get(cls.collection, [])] for cls in DATA_TYPES}
        except (TypeError, KeyError, AttributeError) as e:
            raise ValidationError(f"Invalid import file: {e}") from e
        # files from before units could be closed or belong to dimensions do not reopen or remove them
        given = {d.get("id"): d for d in data.get(BusinessUnit.collection, [])}
        valid_nodes = {n.id for n in batch[OrgNode]} | (set() if replace else {n.id for n in self.repo.list(OrgNode)})
        for unit in batch[BusinessUnit]:
            current = self.repo.get(BusinessUnit, unit.id)
            if current is not None and "closed_on" not in given[unit.id]:
                unit.closed_on = current.closed_on
            if current is not None and "dimension_node_ids" not in given[unit.id]:
                unit.dimension_node_ids = [n for n in current.dimension_node_ids if n in valid_nodes]
        given_risks = {d.get("id"): d for d in data.get(Risk.collection, [])}
        for risk in batch[Risk]:
            current_risk = self.repo.get(Risk, risk.id)
            if current_risk is not None and "dimension_node_ids" not in given_risks[risk.id]:
                risk.dimension_node_ids = [n for n in current_risk.dimension_node_ids if n in valid_nodes]
            if current_risk is not None and "events" not in given_risks[risk.id]:
                risk.events = current_risk.events  # a file from before risks had events keeps them
        if OrgEvent.collection not in data:
            batch[OrgEvent] = self.repo.list(OrgEvent)  # a file without history does not erase it
        if SandboxRecord.collection not in data:
            batch[SandboxRecord] = self.repo.list(SandboxRecord)  # nor one without the register of sandboxes
        self._sandbox_import(batch, replace)
        self._currency_import(data, batch, replace)

        self._import_threats = {t.id: t for t in batch.get(Threat, [])}  # a risk's arrival is the file's threat's
        try:
            with self._accountability_batch(batch, replace):  # owners and levels as they are in the file
                for items in batch.values():
                    for entity in items:
                        self._validate(entity)
        finally:
            self._import_threats = None
        self._check_archive_import(batch[ImportFile])

        known: Dict[type, Set[str]] = {cls: ({e.id for e in items} if replace else {e.id for e in items} | {e.id for e in self.repo.list(cls)})
                 for cls, items in batch.items()}
        for items in batch.values():
            for entity in items:
                try:
                    self._check_refs(entity, known)
                except NotFoundError as e:
                    raise ValidationError(f"Import refers to a missing entity: {e}") from e

        units = batch[BusinessUnit] + ([] if replace else
                                       [u for u in self.repo.list(BusinessUnit)
                                        if u.id not in {b.id for b in batch[BusinessUnit]}])
        names = Counter(u.name for u in units if not u.closed_on)
        dupes = [n for n, c in names.items() if c > 1]
        if dupes:
            raise ConflictError(f"Duplicate business unit names: {', '.join(dupes)}")
        codes = Counter((u.code or "").strip().casefold() for u in units if not u.closed_on and (u.code or "").strip())
        dupes = sorted({(u.code or "").strip() for u in units if not u.closed_on
                        and codes[(u.code or "").strip().casefold()] > 1})
        if dupes:
            raise ConflictError(f"Org. numbers used by more than one unit: {', '.join(dupes)}")
        for u in batch[BusinessUnit]:
            if u.parent_id and u.parent_id in self._descendant_ids(u.id, units):
                raise ValidationError(f"Business unit '{u.name}' is placed below itself.")
        self._check_organisation_import(batch, units, replace)

        if not replace:  # a restore of everything is taken as it is
            for new in batch[Risk]:
                old = self.repo.get(Risk, new.id)
                active = [a for a in old.method_adjustments.values() if not a.get("included")] if old else []
                if (old and active and new.method_adjustments == old.method_adjustments
                        and not self._same_assessment(new.method, new.method_inputs, old)):
                    raise ValidationError(
                        f"The file changes the assessment of '{new.name}', whose figures after controls also include "
                        f"{', '.join(str(a.get('name')) for a in active)}. They could be counted twice. Empty its "
                        "control adjustments in the file if the new assessment takes them into account; otherwise "
                        "change the assessment in the program.")

        # Write phase: one audit entry per entity that actually changes.
        incoming = {cls: {e.id for e in items} for cls, items in batch.items()}
        if replace:  # remove what is not in the file (the audit log itself is kept)
            for cls in reversed(DATA_TYPES):
                for stored in self.repo.list(cls):
                    if stored.id not in incoming[cls]:
                        self._remove(stored, "removed by import (replace)")
        now = _now()
        for cls in DATA_TYPES:
            for entity in batch[cls]:
                existing = self.repo.get(cls, entity.id)
                entity.created_at = entity.created_at or (existing.created_at if existing else None) or now
                entity.updated_at = entity.updated_at or now
                if existing is not None and not audit.diff(existing, entity):
                    continue  # unchanged
                self._save(entity, "UPDATE" if existing else "CREATE", existing,
                           f"imported: {getattr(entity, 'name', entity.id)}", stamp=False)
        self._sync_history()
        counts = {cls.kind: len(items) for cls, items in batch.items()}
        if batch[ImportFile] or replace:  # vulnerabilities are derived from the archived scans
            self._rebuild_vulnerabilities()
        self._audit("IMPORT", "data", None,
                    ("replace " if replace else "merge ") + ", ".join(f"{v} {k}" for k, v in counts.items() if v))
        return counts

    def _check_organisation_import(self, batch: Dict[Any, List[Any]], units: List[BusinessUnit],
                                   replace: bool) -> None:
        """History is never rewritten, numbers are permanent and nothing belongs to a closed unit."""
        for event in batch[OrgEvent]:
            stored = self.repo.get(OrgEvent, event.id)
            if stored is not None and audit.diff(stored, event):
                raise ConflictError(f"The file changes recorded history (the change of {stored.effective_date}); "
                                    "history can only be added to.")
        own = {e.id for e in batch[OrgEvent]}
        events = batch[OrgEvent] + ([] if replace else [e for e in self.repo.list(OrgEvent) if e.id not in own])
        incoming = {u.id for u in batch[BusinessUnit]}
        self._number_units(batch[BusinessUnit], [u for u in units if u.id not in incoming], events)
        closed = {u.id: u for u in units if u.closed_on}
        if closed:
            checked: List[Any] = [e for items in batch.values() for e in items]
            checked += [u for u in units if u.id not in incoming]
            if not replace:
                new = {e.id for e in checked}
                checked += [e for cls in DATA_TYPES for e in self.repo.list(cls) if e.id not in new]
            for entity in checked:
                for src, field_name, dst, is_list, _ in REFERENCES:
                    if dst is BusinessUnit and src is type(entity) and not is_list:
                        unit = closed.get(getattr(entity, field_name))
                        if unit is not None:
                            self._check_not_closed(cast(Entity, entity), unit)
        nodes = {n.id: n for n in ([] if replace else self.repo.list(OrgNode))}
        nodes.update({n.id: n for n in batch[OrgNode]})
        for node in batch[OrgNode]:
            self._check_node(node, list(nodes.values()))
        for risk in batch[Risk]:
            self._check_placement(risk, nodes)
