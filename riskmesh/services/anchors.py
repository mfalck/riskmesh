"""Anchoring the audit chain (mixed into RiskService). See domain/anchoring.py for the why."""

import base64
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..domain import anchoring
from ..domain.errors import ValidationError
from ..domain.models import AuditAnchor, AuditEntry
from .core import ServiceCore


class AnchorAdmin(ServiceCore):
    anchor_key_path: Optional[str] = None   # set from [audit] signing_key
    tsa_url: Optional[str] = None           # set from [audit] tsa_url
    tsa_ca_file: Optional[str] = None       # set from [audit] tsa_ca_file: the authorities we trust
    trusted_keys: Optional[List[str]] = None  # set from [audit] trusted_keys: fingerprints of trusted signing keys
    anchor_on_period_close: bool = True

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
        text = anchoring.statement(head.seq, head.hash, created)
        anchor = AuditAnchor(seq=head.seq, head_hash=head.hash, statement=text, reason=reason,
                             created_by=self.actor)
        anchor.created_at = anchor.updated_at = created
        if self.anchor_key_path:
            key = anchoring.load_private_key(self.anchor_key_path)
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
        self._audit("ANCHOR", anchor.kind, anchor.id, anchoring.describe(anchor.to_dict()),
                    changes={"anchored_seq": [None, anchor.seq], "anchored_hash": [None, anchor.head_hash]})

    def list_anchors(self) -> List[AuditAnchor]:
        return sorted(self.repo.list(AuditAnchor), key=lambda a: (a.seq, a.created_at or ""), reverse=True)

    def check_anchors(self, entries_by_seq: Dict[int, AuditEntry]) -> Dict[str, Any]:
        """
        Used by verify_audit(): every anchor must still match the chain and its proofs must hold.

        Errors make the verification fail. Warnings say what could not be checked because nothing
        outside the database is configured to trust: then the proofs are only consistent with the key
        and certificate stored in the anchor itself, which whoever can write the database can replace.

        Every anchor is recorded by an ANCHOR entry in the chain, so an anchor that is deleted, made
        outside RiskMesh, or moved to another entry is found as long as that entry is there. An anchor
        without a signature or a time stamp proves nothing (its statement can be written by anyone).
        Someone who rewrites the whole chain can also drop the ANCHOR entry: only an anchor kept
        outside the database reveals that.
        """
        errors: List[Dict[str, Any]] = []
        warnings: List[Dict[str, Any]] = []
        checked = []
        anchors = sorted(self.repo.list(AuditAnchor), key=lambda a: a.seq)
        recorded = {e.entity_id: e for e in entries_by_seq.values() if e.action == "ANCHOR" and e.entity_id}
        stored = {a.id for a in anchors}
        for anchor_id, e in sorted(recorded.items(), key=lambda item: item[1].seq):
            if anchor_id not in stored:
                errors.append({"seq": _anchored(e)[0], "anchor_id": anchor_id,
                               "error": f"entry #{e.seq} records an anchor that is no longer stored: it was deleted"})
        trusted: List[str] = []
        cas = None
        if anchors:
            try:
                trusted = self._trusted_fingerprints()
                cas = self._trusted_cas()
            except ValidationError as e:  # a configured trust that cannot be read: nothing can be trusted
                errors.append({"seq": None, "anchor_id": None, "error": str(e)})
        for a in anchors:
            problems: List[str] = []
            doubts: List[str] = []
            entry = entries_by_seq.get(a.seq)
            if entry is None:
                problems.append(f"entry #{a.seq} was anchored but is gone: the newest entries were removed")
            elif entry.hash != a.head_hash:
                problems.append(f"entry #{a.seq} differs from what was anchored")
            event = recorded.get(a.id)
            if event is None:
                if entry is not None:  # else the newest entries were removed, the ANCHOR entry with them
                    problems.append("no ANCHOR entry in the audit log records this anchor: RiskMesh did not make it")
            elif event.changes and _anchored(event) != (a.seq, a.head_hash):
                problems.append(f"entry #{event.seq} records entry #{_anchored(event)[0]} as anchored, "
                                "not what this anchor says")
            if a.statement != anchoring.statement(a.seq, a.head_hash, a.created_at or ""):
                problems.append("the anchor's statement does not match its fields")
            if not a.signature and not a.tsa_token:
                problems.append("the anchor has neither a signature nor a time stamp: it proves nothing")
            if a.signature:
                if not (a.public_key and anchoring.verify_signature(a.public_key, a.statement, a.signature)):
                    problems.append("the signature is not valid")
                elif a.key_id != anchoring.key_id(a.public_key):
                    problems.append(f"the key id {a.key_id} is not that of the anchor's key "
                                    f"({anchoring.key_id(a.public_key)})")
                elif trusted and not anchoring.key_trusted(a.public_key, trusted):
                    problems.append(f"signed by key {anchoring.key_id(a.public_key)}, which is not a trusted key "
                                    "([audit] trusted_keys)")
                elif not trusted:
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
            checked.append({"id": a.id, "seq": a.seq, "key_id": a.key_id, "tsa_time": a.tsa_time,
                            "reason": a.reason, "ok": not problems, "verified": not problems and not doubts})
        return {"anchors": checked, "anchor_errors": errors, "anchor_warnings": warnings}


def _anchored(entry: AuditEntry) -> Tuple[Optional[int], Optional[str]]:
    """The entry number and hash an ANCHOR entry says were anchored (its changes: {field: [before, after]})."""
    changes = entry.changes or {}

    def after(field: str) -> Any:
        value = changes.get(field)
        return value[1] if isinstance(value, list) and len(value) == 2 else None
    return after("anchored_seq"), after("anchored_hash")


ANCHOR_WRITE_METHODS = ("_store_anchor",)
