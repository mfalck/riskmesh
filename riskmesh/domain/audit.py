"""
Hashing for the tamper-evident audit chain. The general part (canonical JSON, the chain) is in
coremesh.audit; what knows RiskMesh's entities is here.

Everything is hashed as canonical JSON (sorted keys, no whitespace) so the
result is identical whichever backend stored the data. Integral floats are
written as integers because some backends return 400000 as 400000.0.
"""

from dataclasses import MISSING, fields
from typing import Any, Dict, Optional

from coremesh.audit import GENESIS, canonical, record_hash, sha256

from .models import AuditEntry, Entity

__all__ = ["GENESIS", "HASHED_FIELDS", "HASHED_FIELDS_V1", "HASHED_FIELDS_V2", "HASHED_FIELDS_V3", "HASH_VERSION", "canonical", "diff", "entry_hash", "legacy_state_hash", "sha256",
           "state_hash"]


def _without_defaults(entity: Entity) -> Dict[str, Any]:
    data = entity.to_dict()
    for f in fields(entity):
        if f.default is not MISSING:
            default = f.default
        elif f.default_factory is not MISSING:
            default = f.default_factory()
        else:
            continue
        if f.name != "id" and canonical(data.get(f.name)) == canonical(default):
            data.pop(f.name, None)
    return data


def state_hash(entity: Optional[Entity]) -> Optional[str]:
    """
    Fingerprint of an entity's stored state. Fields that hold their default
    value are left out, so adding a new field to the model (whose existing
    rows get the default) does not change the fingerprint of existing data.
    """
    return sha256(_without_defaults(entity)) if entity is not None else None


def legacy_state_hash(entity: Optional[Entity]) -> Optional[str]:
    """Fingerprint used before RiskMesh 0.2 (all fields); still accepted by verify."""
    return sha256(entity.to_dict()) if entity is not None else None


# The fields covered by an entry's hash. Frozen: adding a field to AuditEntry
# must not change the hash of existing entries (it would break every chain).
# A future field that needs protecting gets a new list plus a hash version.
HASHED_FIELDS_V1 = ("id", "created_at", "updated_at", "action", "entity_type", "entity_id", "details",
                    "user_id", "timestamp", "seq", "source", "reason", "changes", "state_hash", "prev_hash")


# Version 2 also covers who the user was by id: a user name can be given to someone else after a user is
# deleted, the id cannot.
HASHED_FIELDS_V2 = HASHED_FIELDS_V1 + ("actor_id", "hash_version")
# Version 3 also covers the request's correlation id and whom another application said it acted for.
HASHED_FIELDS_V3 = HASHED_FIELDS_V2 + ("correlation_id", "on_behalf_of")
HASH_VERSION = 3
HASHED_FIELDS = {1: HASHED_FIELDS_V1, 2: HASHED_FIELDS_V2, 3: HASHED_FIELDS_V3}


def entry_hash(entry: AuditEntry) -> str:
    """Hash of an audit entry over the fields of its hash version (everything except `hash` itself)."""
    covered = HASHED_FIELDS.get(entry.hash_version or 1)
    if covered is None:
        raise ValueError(f"Audit entry {entry.seq} has hash version {entry.hash_version}, which this RiskMesh "
                         "does not know; update RiskMesh to check it.")
    return record_hash(entry.to_dict(), covered)


IGNORED_IN_DIFF = {"updated_at"}
SECRET_FIELDS = {"password_hash", "token_hash"}  # changes on every save; covered by state_hash


LARGE_FIELDS = {"report_data"}


def diff(before: Optional[Entity], after: Optional[Entity]) -> Dict[str, list]:
    """Field-level changes as {field: [before, after]}; one side is None for create/delete."""
    b = before.to_dict() if before is not None else {}
    a = after.to_dict() if after is not None else {}
    out = {}
    for key in sorted(set(a) | set(b)):
        if key in IGNORED_IN_DIFF:
            continue
        old, new = b.get(key), a.get(key)
        if canonical(old) != canonical(new):
            if key in SECRET_FIELDS:  # never copy password/token hashes into the audit log
                old, new = ("***" if old else None), ("***" if new else None)
            elif key in LARGE_FIELDS:  # a whole report: its fingerprint, not a second copy that can never be removed
                old, new = (f"sha256 {sha256(old)}" if old else None), (f"sha256 {sha256(new)}" if new else None)
            out[key] = [old, new]
    return out
