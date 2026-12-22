"""Anchoring the audit chain (mixed into RiskService). See domain/anchoring.py for the why."""

import base64
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..domain import anchoring, audit
from ..domain.errors import ValidationError
from ..domain.models import AuditAnchor, AuditEntry
from .core import ServiceCore, _now


class AnchorAdmin(ServiceCore):
    anchor_key_path: Optional[str] = None   # set from [audit] signing_key
    tsa_url: Optional[str] = None           # set from [audit] tsa_url
    tsa_ca_file: Optional[str] = None       # set from [audit] tsa_ca_file: the authorities we trust
    trusted_keys: Optional[List[str]] = None  # set from [audit] trusted_keys: fingerprints of trusted signing keys
    anchor_on_period_close: bool = True
    require_anchor: bool = False            # [audit] require_anchor (default: when login is on): no closing without

    def _trusted_cas(self) -> Optional[List[Any]]:
        return anchoring.load_ca_bundle(self.tsa_ca_file) if self.tsa_ca_file else None

    def _trusted_fingerprints(self) -> List[str]:
        """The configured fingerprints, plus that of our own signing key (it signs our anchors anyway)."""
        trusted = list(self.trusted_keys or [])
        if self.anchor_key_path:
            trusted.append(anchoring.key_fingerprint(anchoring.public_pem(anchoring.load_private_key(self.anchor_key_path))))
        return trusted

    def anchoring_enabled(self) -> bool:
        return bool(self.anchor_key_path or self.tsa_url)

    def create_anchor(self, reason: Optional[str] = None) -> AuditAnchor:
        """Signs and/or time-stamps the current chain head and stores the anchor."""
        if not self.anchoring_enabled():
            raise ValidationError("Anchoring is not configured: set [audit] signing_key and/or tsa_url.")
        head = self.repo.latest(AuditEntry, "seq")
        if head is None:
            raise ValidationError("The audit log is empty; there is nothing to anchor yet.")
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        key = anchoring.load_private_key(self.anchor_key_path) if self.anchor_key_path else None
        algorithm = anchoring.key_algorithm(key) if key is not None else None
        text = anchoring.statement(head.seq, head.hash, created, algorithm)
        anchor = AuditAnchor(seq=head.seq, head_hash=head.hash, statement=text, reason=reason,
                             created_by=self.actor, signature_algorithm=algorithm)
        anchor.created_at = anchor.updated_at = created
        if key is not None:
            anchor.public_key = anchoring.public_pem(key)
            anchor.key_id = anchoring.key_id(anchor.public_key)
            anchor.signature = anchoring.sign(key, text)
        if self.tsa_url:  # network call outside the write lock
            # verified before it is stored; with tsa_ca_file, a stamp from another authority is refused
            token, when = anchoring.request_timestamp(self.tsa_url, bytes.fromhex(head.hash),
                                                      trusted_cas=self._trusted_cas())
            anchor.tsa_url, anchor.tsa_token, anchor.tsa_time = self.tsa_url, base64.b64encode(token).decode(), when
        self._store_anchor(anchor)
        return anchor

    def _store_anchor(self, anchor: AuditAnchor) -> None:
        self.repo.save(anchor)
        stored = self.repo.get(AuditAnchor, anchor.id) or anchor
        # the chain keeps the anchor's fingerprint: removing or emptying the record is then seen by verify
        self._audit("ANCHOR", anchor.kind, anchor.id, anchoring.describe(anchor.to_dict()),
                    changes={"anchored_seq": [None, anchor.seq], "anchored_hash": [None, anchor.head_hash]},
                    state=audit.state_hash(stored))

    def list_anchors(self) -> List[AuditAnchor]:
        return sorted(self.repo.list(AuditAnchor), key=lambda a: (a.seq, a.created_at or ""), reverse=True)

    def export_anchors(self) -> Dict[str, Any]:
        """The anchors, to keep outside the database: verify_audit(against=...) holds the chain against them."""
        return {"format": "riskmesh-anchors", "exported_at": _now(),
                "anchors": [a.to_dict() for a in reversed(self.list_anchors())]}

    @staticmethod
    def read_anchors(kept: Any) -> List[Dict[str, Any]]:
        """The anchors of an exported copy; an empty or unreadable one is refused, since it would prove nothing."""
        rows = kept.get("anchors") if isinstance(kept, dict) and kept.get("format") == "riskmesh-anchors" else None
        if not isinstance(rows, list) or not rows or not all(
                isinstance(a, dict) and isinstance(a.get("seq"), int) and isinstance(a.get("head_hash"), str)
                for a in rows):
            raise ValidationError("Not a copy of RiskMesh's anchors, or an empty one (riskmesh audit anchors --export).")
        return rows

    def missing_anchors(self, kept: List[Dict[str, Any]], entries_by_seq: Dict[int, AuditEntry]) -> List[Dict[str, Any]]:
        """Which anchors kept elsewhere this chain does not contain: it was rewritten, shortened or replaced."""
        here = {a.id for a in self.repo.list(AuditAnchor)}
        errors = []
        for a in kept:
            entry = entries_by_seq.get(a["seq"])
            error = None
            if entry is None:
                error = f"entry #{a['seq']} is in the copy of the anchors but not in the log: entries were removed"
            elif entry.hash != a["head_hash"]:
                error = f"entry #{a['seq']} is not the one in the copy of the anchors: the log was rewritten"
            elif a.get("id") and a["id"] not in here:
                error = f"the anchor of entry #{a['seq']} is in the copy but no longer here: its record was removed"
            if error:
                errors.append({"seq": a["seq"], "anchor_id": a.get("id"), "error": error})
        return errors

    def check_anchors(self, entries_by_seq: Dict[int, AuditEntry]) -> Dict[str, Any]:
        """
        Used by verify_audit(): every anchor must still match the chain and its proofs must hold.

        Errors make the verification fail. Warnings say what could not be checked because nothing
        outside the database is configured to trust: then the proofs are only consistent with the key
        and certificate stored in the anchor itself, which whoever can write the database can replace.

        Each anchor is also held against its ANCHOR entry in the chain: a record whose entry is missing,
        an entry whose record is gone, and (since the entry keeps the record's fingerprint) a record that
        was emptied or changed afterwards are errors. Someone who can rewrite the whole chain can also
        drop the entry; only a copy of the anchors kept outside the database stops that.
        """
        errors: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []
        checked = []
        anchors = sorted(self.repo.list(AuditAnchor), key=lambda a: a.seq)
        trusted: List[str] = []
        cas = None
        if anchors:
            try:
                trusted = self._trusted_fingerprints()
                cas = self._trusted_cas()
            except ValidationError as e:  # a configured trust that cannot be read: nothing can be trusted
                errors.append({"seq": None, "anchor_id": None, "error": str(e)})
        events = {e.entity_id: e for e in entries_by_seq.values()
                  if e.action == "ANCHOR" and e.entity_type == AuditAnchor.kind and e.entity_id}
        records = {a.id for a in anchors}
        for event_id, made in sorted(events.items(), key=lambda item: item[1].seq):
            if event_id not in records:
                errors.append({"seq": _anchored(made)[0], "anchor_id": event_id,
                               "error": f"the anchor made in entry #{made.seq} is missing: its record was deleted"})
        hybrid_since: Optional[int] = None   # once anchors are signed hybrid, Ed25519 alone is a downgrade
        for a in anchors:
            problems: List[str] = []
            doubts: List[str] = []
            event = events.get(a.id)
            if event is None:
                if a.seq in entries_by_seq:   # else the newest entries were removed, the ANCHOR entry with them
                    problems.append("the anchor is not in the audit log: it was not made by RiskMesh")
            else:
                if _anchored(event) != (a.seq, a.head_hash):
                    problems.append(f"the anchor differs from what entry #{event.seq} recorded")
                elif event.state_hash and event.state_hash not in (audit.state_hash(a), audit.legacy_state_hash(a)):
                    problems.append(f"the anchor was changed after it was made (it differs from entry #{event.seq})")
            if not a.signature and not a.tsa_token:
                problems.append("the anchor has no proof (neither a signature nor a time stamp): it proves nothing")
            if a.public_key and a.key_id != anchoring.key_id(a.public_key):
                problems.append(f"the key id {a.key_id} is not that of the stored key ({anchoring.key_id(a.public_key)})")
            entry = entries_by_seq.get(a.seq)
            if entry is None:
                problems.append(f"entry #{a.seq} was anchored but is gone: the newest entries were removed")
            elif entry.hash != a.head_hash:
                problems.append(f"entry #{a.seq} differs from what was anchored")
            # the algorithm is inside the signed statement: relabelling it breaks this or the signature
            if a.statement != anchoring.statement(a.seq, a.head_hash, a.created_at or "", a.signature_algorithm):
                problems.append("the anchor's statement does not match its fields")
            algorithm = a.signature_algorithm or anchoring.LEGACY_ALGORITHM
            if a.signature_algorithm and not a.signature:
                problems.append(f"the anchor names the signature algorithm {a.signature_algorithm} but has no "
                                "signature: it was removed")
            if a.signature and algorithm not in anchoring.SIGNATURE_ALGORITHMS:
                problems.append(f"signed with {algorithm!r}, an algorithm this RiskMesh does not know")
            elif a.signature:
                if algorithm == anchoring.HYBRID and hybrid_since is None:
                    hybrid_since = a.seq
                elif algorithm != anchoring.HYBRID and hybrid_since is not None:
                    problems.append(f"signed with {algorithm} only, after the anchor at entry #{hybrid_since} was "
                                    f"signed with {anchoring.HYBRID}: a downgrade")
                public_key = a.public_key or ""
                valid: Optional[bool] = None
                try:
                    valid = bool(public_key) and anchoring.verify_signature(public_key, a.statement,
                                                                            a.signature, algorithm)
                except ValidationError as e:   # e.g. no ML-DSA here: an error, never passed unchecked
                    problems.append(f"the signature cannot be checked: {e}")
                if valid is False:
                    problems.append("the signature is not valid")
                elif valid and trusted and not anchoring.key_trusted(public_key, trusted):
                    problems.append(f"signed by key {anchoring.key_id(public_key)}, which is not a trusted key "
                                    "([audit] trusted_keys)")
                elif valid and not trusted:
                    doubts.append("the signature was checked against the key stored in the anchor only; "
                                  "set [audit] trusted_keys to the key's fingerprint")
            if a.tsa_token:
                try:
                    stamp = anchoring.verify_timestamp_token(base64.b64decode(a.tsa_token), bytes.fromhex(a.head_hash),
                                                             trusted_cas=cas)
                except (ValidationError, ValueError) as e:
                    problems.append(f"time stamp: {e}")
                else:
                    if a.tsa_time != stamp["time"]:
                        problems.append(f"time stamp: the stored time {a.tsa_time} is not the stamped time {stamp['time']}")
                    if not stamp["trusted"]:
                        doubts.append(f"the time stamp's signature holds, but its certificate ({stamp['signer']}) was "
                                      "not checked against a trusted authority; set [audit] tsa_ca_file")
            for p in problems:
                errors.append({"seq": a.seq, "anchor_id": a.id, "error": p})
            for d in doubts:
                warnings.append({"seq": a.seq, "anchor_id": a.id, "warning": d})
            checked.append({"id": a.id, "seq": a.seq, "key_id": a.key_id,
                            "signature_algorithm": algorithm if a.signature else None, "tsa_time": a.tsa_time,
                            "reason": a.reason, "ok": not problems, "verified": not problems and not doubts})
        return {"anchors": checked, "anchor_errors": errors, "anchor_warnings": warnings}


def _anchored(entry: AuditEntry) -> Tuple[Optional[int], Optional[str]]:
    """The entry number and hash an ANCHOR entry says were anchored (its changes: {field: [before, after]}).
    Anything else, e.g. in an altered entry, gives None, never an exception."""
    changes = entry.changes if isinstance(entry.changes, dict) else {}

    def after(field: str) -> Any:
        value = changes.get(field)
        return value[1] if isinstance(value, list) and len(value) == 2 else None
    return after("anchored_seq"), after("anchored_hash")


ANCHOR_WRITE_METHODS = ("_store_anchor",)
