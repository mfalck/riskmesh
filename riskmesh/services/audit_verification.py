"""
Whether the audit trail is intact, and whether the stored data and runs are what it last recorded. Only reads. The
anchors, periods, archive and tokens are checked by their own areas; this puts the answers together.
"""

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from coremesh.audit import verify_chain

from ..domain import audit
from ..domain.models import VERIFIED_TYPES, AnalysisRun, AuditEntry
from .core import ServiceCore, _now


class AuditVerification(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def check_anchors(self, entries_by_seq: Dict[int, AuditEntry]) -> Dict[str, Any]: ...
        def check_archive(self, entries: List[AuditEntry]) -> List[Dict[str, Any]]: ...
        def check_periods(self) -> List[Dict[str, Any]]: ...
        def check_tokens(self, entries: List[AuditEntry]) -> List[Dict[str, Any]]: ...
        def missing_anchors(self, kept: List[Dict[str, Any]],
                            entries_by_seq: Dict[int, AuditEntry]) -> List[Dict[str, Any]]: ...
        @staticmethod
        def read_anchors(kept: Any) -> List[Dict[str, Any]]: ...

    def verify_audit(self, check_data: bool = True, against: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Checks that the audit chain is intact and (optionally) that the stored
        data matches the last audited state of every entity.

        Detects: altered entries, removed or inserted entries, reordering, and
        data changed or deleted outside RiskMesh. It cannot detect removal of
        the newest entries unless the returned head hash is kept somewhere else
        and compared later ("anchoring"). `against` is such a copy (export_anchors()): the chain must contain
        every anchor in it. `proven` is false when the log is intact as far as it goes, but its completeness or
        the anchors' proofs could not be shown.
        """
        kept = self.read_anchors(against) if against is not None else None
        entries = sorted(self.repo.list(AuditEntry), key=lambda e: e.seq)
        chain_errors = verify_chain(entries, audit.entry_hash)

        data_errors: List[Dict[str, Any]] = []
        if check_data:
            latest: Dict[Tuple[str, str], AuditEntry] = {}
            for e in entries:
                if e.entity_id and e.action in ("CREATE", "UPDATE", "DELETE"):
                    latest[(e.entity_type, e.entity_id)] = e
            seen = set()
            for cls in VERIFIED_TYPES:
                for entity in self.repo.list(cls):
                    key = (cls.kind, entity.id)
                    seen.add(key)
                    last = latest.get(key)
                    if last is None:
                        error = "not in the audit log"
                    elif last.action == "DELETE":
                        error = "deleted according to the audit log, but still present"
                    elif last.state_hash not in (audit.state_hash(entity), audit.legacy_state_hash(entity)):
                        error = "changed outside RiskMesh (differs from the last audited state)"
                    else:
                        continue
                    data_errors.append({"entity_type": cls.kind, "entity_id": entity.id, "error": error})
            data_errors.extend(self._check_runs(entries))
            for key, last in latest.items():
                if key not in seen and last.action != "DELETE":
                    data_errors.append({"entity_type": key[0], "entity_id": key[1],
                                        "error": "missing from the data, but not deleted in the audit log"})

        anchors = self.check_anchors({e.seq: e for e in entries})
        if check_data:
            data_errors.extend(self.check_periods())
            data_errors.extend(self.check_archive(entries))
            data_errors.extend(self.check_tokens(entries))
        if kept is not None:
            anchors["anchor_errors"].extend(self.missing_anchors(kept, {e.seq: e for e in entries}))
        # what the chain alone cannot show: the newest entries removed, from the end, leave a chain that is intact
        coverage: List[str] = []
        newest = max((a["seq"] for a in anchors["anchors"]), default=0)
        if entries and not anchors["anchors"]:
            coverage.append("There are no anchors, so the chain cannot show that its newest entries were removed: "
                            "a closing, a deletion or any change at the end of the log could be taken out without "
                            "a trace. Set up anchoring (riskmesh audit keygen, [audit] signing_key) and anchor "
                            "regularly.")
        elif uncovered := [e for e in entries if e.seq > newest and e.action != "ANCHOR"]:  # not the anchor's own
            coverage.append(f"{len(uncovered)} entries after the newest anchor (#{newest}) are not covered: their "
                            "removal from the end could not be detected. Anchor again (riskmesh audit anchor).")
        ok = not chain_errors and not data_errors and not anchors["anchor_errors"]
        return {
            "ok": ok,
            "proven": ok and not coverage and not anchors["anchor_warnings"],
            "compared_with": len(kept) if kept is not None else None,
            "coverage_warnings": coverage,
            **anchors,
            "entries": len(entries),
            "head_seq": entries[-1].seq if entries else 0,
            "head_hash": entries[-1].hash if entries else audit.GENESIS,
            "chain_errors": chain_errors,
            "data_errors": data_errors,
            "checked_data": check_data,
            "verified_at": _now(),
        }

    def _check_runs(self, entries: List[AuditEntry]) -> List[Dict[str, Any]]:
        """
        Every stored run must be in the audit trail, as it was last recorded there: a run's figures
        are shown and reused as the current result while the data is unchanged, so a run edited in
        the storage or in a backup would otherwise pass as RiskMesh's own. Runs made before their
        state was recorded (no state_hash) are reported as not verifiable, not as errors.
        """
        latest: Dict[str, AuditEntry] = {}
        for e in entries:
            if e.entity_type == AnalysisRun.kind and e.entity_id:
                latest[e.entity_id] = e
        errors: List[Dict[str, Any]] = []
        for run in self.repo.list(AnalysisRun):
            last = latest.get(run.id)
            if last is None:
                error = "not in the audit log"
            elif last.state_hash is None:
                if any(e.state_hash for e in entries if e.entity_type == AnalysisRun.kind and e.entity_id == run.id):
                    error = "changed outside RiskMesh (differs from the last audited state)"
                else:
                    continue  # made before runs recorded their state
            elif last.state_hash != audit.state_hash(run):
                error = "changed outside RiskMesh (differs from the last audited state)"
            else:
                continue
            errors.append({"entity_type": AnalysisRun.kind, "entity_id": run.id, "error": error})
        # a run is never deleted: one that is only in the audit trail was removed in the storage
        stored = {run.id for run in self.repo.list(AnalysisRun)}
        for run_id, e in latest.items():
            if run_id not in stored and e.action != "DELETE":
                errors.append({"entity_type": AnalysisRun.kind, "entity_id": run_id,
                               "error": "missing from the data, but not deleted in the audit log"})
        return errors
