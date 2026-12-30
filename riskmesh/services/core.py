"""
The core every service area builds on: the repository, the audit chain,
generic create / update / delete with reference checks and cascades, and the
small validators. Areas (organisation and risks, third parties, portfolio ...)
inherit from it today and will receive it as a collaborator once they are
split out of RiskService; either way this is the only place that writes.
"""

import copy
import hashlib
import re
import threading
import typing
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set, Tuple, Type, cast

from ..domain import audit, risk_model
from ..domain.calibration import TAIL_ENOUGH
from ..domain.errors import NotFoundError, PermissionDenied, ValidationError
from ..domain.models import NESTED_REFERENCES, REFERENCES, AuditEntry, BusinessUnit, Entity, nested_ids, without_nested
from ..storage.base import E, Repository
from .duties import EvidenceRules
from .integration import OwnedElsewhere


@dataclass
class ScoringScale:
    """Thresholds that turn quantitative specs into 1-5 scores."""
    likelihood_bands: tuple = risk_model.DEFAULT_LIKELIHOOD_BANDS  # P(>=1 event / year)
    impact_bands: tuple = risk_model.DEFAULT_IMPACT_BANDS          # median loss per event


@dataclass
class AuditContext:
    """Who, where and why, as recorded in the audit log."""
    actor: str = "system"
    source: str = "system"
    reason: Optional[str] = None
    actor_id: Optional[str] = None     # the signed-in user's id: a name can be given to someone else later
    correlation_id: Optional[str] = None   # one action followed through RiskMesh, ContractMesh and AssuranceMesh
    on_behalf_of: Optional[str] = None     # the person a calling application says it acts for (never a right)


# One service is shared by all requests, and a request can wait (e.g. for an upload) while others run.
# Each request therefore has its own context; without one (CLI, desktop) the service's own is used.
_request_context: ContextVar[Optional[AuditContext]] = ContextVar("riskmesh_request_context", default=None)


class _WriteState(threading.local):
    """
    The write a thread is in. Each thread has its own: a shared depth would let one thread's write join
    another's transaction, and a shared chain head could give two audit entries the same number.
    """
    depth = 0
    head: Optional[Tuple[int, str]] = None  # (seq, hash) of the latest audit entry; only valid during a write


@contextmanager
def request_context(actor: str = "anonymous", source: str = "api", correlation_id: Optional[str] = None,
                    on_behalf_of: Optional[str] = None):
    """Everything inside (one request) has its own actor, source and reason, and the request's correlation id."""
    token = _request_context.set(AuditContext(actor, source, correlation_id=correlation_id, on_behalf_of=on_behalf_of))
    try:
        yield
    finally:
        _request_context.reset(token)


def _package_version() -> str:
    from .. import __version__
    return __version__


@lru_cache(maxsize=1)
def build_hash() -> str:
    """
    A hash of the program's own source files: two builds with the same version number can calculate differently.
    Line endings do not count, so the same commit gives the same hash on every system.
    """
    root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py"), key=lambda p: p.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()[:16]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_optional(cls: Type[Entity], field_name: str) -> bool:
    return type(None) in typing.get_args(typing.get_type_hints(cls)[field_name])


def person_behind(actor: str) -> str:
    """Who an actor in the audit log is: the computer's login name when it is stated with the name, else the name."""
    m = re.search(r"\(login (.+)\)$", actor)
    return (m.group(1) if m else actor).strip().casefold()


class ServiceCore(OwnedElsewhere, EvidenceRules):
    """Repository, audit chain and generic persistence. Subclasses provide _validate."""

    # [audit] segregation_of_duties: who records a control's test result cannot change it, who creates a finding
    # cannot close it, and who reopens a period cannot close it again (see _check_duties and duties.py)
    segregation_of_duties: bool = False

    # [audit] residual_check: "warn", or "require": no period is closed while an estimate after controls that the
    # implemented controls contradict has no explanation (see Decisions.explain_residual)
    residual_check: str = "warn"

    # [calibration] tail_min_exceedances: losses above the threshold needed before a fitted tail may be applied
    tail_min_exceedances: int = TAIL_ENOUGH

    # the settings outside the data that decide figures and controls; set where a service is made from a
    # configuration (bootstrap.py). The audit log then says when they changed (see _note_settings)
    effective_settings: Optional[Dict[str, Any]] = None
    _settings_noted = False

    # the role of the one signed in on the command line or in the desktop app: every write is checked against it
    # (see _check_role). None: no login, or the API, which checks each request itself.
    role: Optional[str] = None

    def __init__(self, repo: Repository, scoring: Optional[ScoringScale] = None, actor: str = "system",
                 source: str = "system"):
        self.repo = repo
        self.scoring = scoring or ScoringScale()
        # Recorded in the audit log outside requests (CLI, desktop); see AuditContext.
        self._own_context = AuditContext(actor, source)
        self._last_audit_ts: Optional[datetime] = None
        self._state = _WriteState()

    @property
    def _tx_depth(self) -> int:
        return self._state.depth

    @_tx_depth.setter
    def _tx_depth(self, value: int) -> None:
        self._state.depth = value

    @property
    def _head(self) -> Optional[Tuple[int, str]]:
        return self._state.head

    @_head.setter
    def _head(self, value: Optional[Tuple[int, str]]) -> None:
        self._state.head = value

    def _audit_context(self) -> AuditContext:
        return _request_context.get() or self._own_context

    @property
    def actor(self) -> str:
        return self._audit_context().actor

    @actor.setter
    def actor(self, value: str) -> None:
        context = self._audit_context()
        if value != context.actor:
            context.actor_id = None     # the id was the earlier actor's
        context.actor = value

    @property
    def actor_id(self) -> Optional[str]:
        return self._audit_context().actor_id

    @actor_id.setter
    def actor_id(self, value: Optional[str]) -> None:
        self._audit_context().actor_id = value

    def act_as(self, user: Any) -> None:
        """The signed-in user makes the changes from now on: their name, id and role."""
        self.actor = user.username
        self.actor_id = user.id
        self.role = user.role

    @property
    def source(self) -> str:
        return self._audit_context().source

    @source.setter
    def source(self, value: str) -> None:
        self._audit_context().source = value

    @property
    def correlation_id(self) -> Optional[str]:
        return self._audit_context().correlation_id

    @correlation_id.setter
    def correlation_id(self, value: Optional[str]) -> None:
        self._audit_context().correlation_id = value

    @property
    def on_behalf_of(self) -> Optional[str]:
        return self._audit_context().on_behalf_of

    @on_behalf_of.setter
    def on_behalf_of(self, value: Optional[str]) -> None:
        self._audit_context().on_behalf_of = value

    @property
    def reason(self) -> Optional[str]:
        return self._audit_context().reason

    @reason.setter
    def reason(self, value: Optional[str]) -> None:
        self._audit_context().reason = value

    def last_set_by(self, entity_type: str, entity_id: str, field_name: str) -> Optional[str]:
        """Who last set a field of an entity, from the audit log: its creator, or the last to change it."""
        for e in sorted(self.repo.list(AuditEntry, entity_id=entity_id), key=lambda a: a.seq, reverse=True):
            if e.entity_type == entity_type and (e.action == "CREATE" or field_name in (e.changes or {})):
                return e.user_id
        return None

    def _check_duties(self, what: str, by: Optional[str]) -> None:
        """
        With segregation of duties: the one who did `by`'s part cannot do this one too. Names stated on the same
        computer login are the same person: 'Anna (login x)' and 'Bob (login x)'.
        """
        if self.segregation_of_duties and by and person_behind(by) == person_behind(self.actor):
            raise PermissionDenied(f"Segregation of duties: {what} must be done by someone other than {by}.")

    @contextmanager
    def context(self, actor: Optional[str] = None, source: Optional[str] = None, reason: Optional[str] = None,
                actor_id: Optional[str] = None):
        """Temporarily set who/where/why for the audit log."""
        saved = (self.actor, self.actor_id, self.source, self.reason)
        self.actor = actor or self.actor
        if actor_id is not None:
            self.actor_id = actor_id
        self.source = source or self.source
        self.reason = reason if reason is not None else self.reason
        try:
            yield self
        finally:
            self.actor, self.source, self.reason = saved[0], saved[2], saved[3]
            self.actor_id = saved[1]

    # =====================================================================
    # Generic machinery
    # =====================================================================

    def _require(self, cls: Type[E], entity_id: Optional[str], what: Optional[str] = None) -> E:
        label = what or cls.__name__
        if not entity_id:
            raise ValidationError(f"{label} ID cannot be empty.")
        entity = self.repo.get(cls, entity_id)
        if entity is None:
            raise NotFoundError(f"{label} '{entity_id}' not found.")
        return entity

    def _chain_head(self) -> Tuple[int, str]:
        if self._head is not None and self._tx_depth:
            return self._head
        # outside a write, another thread or process may have added entries since
        last = self.repo.latest(AuditEntry, "seq")
        self._head = (last.seq, last.hash) if last else (0, audit.GENESIS)
        return self._head

    def _audit(self, action: str, entity_type: str, entity_id: Optional[str], details: Optional[str] = None,
               changes: Optional[Dict[str, Any]] = None, state: Optional[str] = None) -> AuditEntry:
        """Appends one entry to the hash chain."""
        # Microsecond timestamps, forced strictly increasing so the log order is exact.
        ts = datetime.now(timezone.utc)
        if self._last_audit_ts and ts <= self._last_audit_ts:
            ts = self._last_audit_ts + timedelta(microseconds=1)
        self._last_audit_ts = ts
        seq, prev = self._chain_head()
        entry = AuditEntry(action=action, entity_type=entity_type, entity_id=entity_id, details=details,
                           user_id=self.actor, actor_id=self.actor_id,
                           timestamp=ts.isoformat(timespec="microseconds"),
                           seq=seq + 1, source=self.source, reason=self.reason, changes=changes,
                           state_hash=state, prev_hash=prev, hash_version=audit.HASH_VERSION,
                           correlation_id=self.correlation_id, on_behalf_of=self.on_behalf_of)
        entry.hash = audit.entry_hash(entry)
        self.repo.save(entry)
        self._head = (entry.seq, entry.hash)
        return entry

    def _note_settings(self) -> None:
        """
        Before the first write with these settings: one entry in the audit log, if they differ from the last
        ones recorded. Only reading writes nothing, so a change shows from the first change of data under it.
        """
        if self.effective_settings is None or self._settings_noted:
            return
        noted = max(self.repo.list(AuditEntry, action="SETTINGS"), key=lambda e: e.seq, default=None)
        before = ((noted.changes or {}).get("settings") or [None, None])[1] if noted else None
        if before != self.effective_settings:
            now = self.effective_settings
            what = "first recorded" if before is None else "changed: " + ", ".join(
                sorted(k for k in {*before, *now} if before.get(k) != now.get(k)))
            self._audit("SETTINGS", "settings", None, what, changes={"settings": [before, now]})
        self._settings_noted = True

    def _save(self, entity: Entity, action: str, before: Optional[Entity] = None,
              details: Optional[str] = None, stamp: bool = True, cascade: bool = False) -> None:
        """cascade: a reference is cleared because what it pointed to is deleted (nobody edits the entity)."""
        self.check_owner(entity, action, before)
        if not cascade and not self._syncing:
            self._check_evidence(entity, action, before)
        if stamp:
            now = _now()
            entity.created_at = entity.created_at or now
            entity.updated_at = now
        self.repo.save(entity)
        # hash what the backend actually stored, so verify() compares like with like
        stored = self.repo.get(type(entity), entity.id) or entity
        self._audit(action, entity.kind, entity.id, details or getattr(entity, "name", None),
                    changes=audit.diff(before, stored), state=audit.state_hash(stored))

    def _remove(self, entity: Entity, details: Optional[str] = None) -> None:
        self.check_owner(entity, "DELETE")
        if not self._syncing:
            self._check_evidence(entity, "DELETE")
        self.repo.delete(type(entity), entity.id)
        self._audit("DELETE", entity.kind, entity.id, details or getattr(entity, "name", None),
                    changes=audit.diff(entity, None), state=None)

    def _create(self, cls: Type[E], **data: Any) -> E:
        try:
            entity = cls(**data)
        except TypeError as e:
            raise ValidationError(str(e)) from e
        self._validate(entity)
        self._check_refs(entity)
        self._save(entity, "CREATE")
        return entity

    def _update(self, cls: Type[E], entity_id: str, changes: Dict[str, Any]) -> E:
        entity = self._require(cls, entity_id)
        before = copy.deepcopy(entity)
        unknown = set(changes) - (set(cls.field_names()) - {"id", "created_at", "updated_at"})
        if unknown:
            raise ValidationError(f"Unknown fields for {cls.__name__}: {', '.join(sorted(unknown))}")
        for key, value in changes.items():
            setattr(entity, key, value)
        self._validate(entity)
        self._check_refs(entity)
        self._save(entity, "UPDATE", before)
        return entity

    def _delete(self, cls: Type[Entity], entity_id: str) -> None:
        """
        Deletes an entity and keeps the data consistent:
        required references to it -> the referring entities are deleted too;
        optional references -> set to None; list references -> ID removed.
        """
        entity = self._require(cls, entity_id)
        for src, field_name, dst, is_list, _ in REFERENCES:
            if dst is not cls:
                continue
            for ref in self.repo.list(cast(Type[Entity], src)):
                value = getattr(ref, field_name)
                before = copy.deepcopy(ref)
                if is_list and entity_id in value:
                    setattr(ref, field_name, [v for v in value if v != entity_id])
                    self._save(ref, "UPDATE", before, f"removed reference to deleted {cls.kind} {entity_id}",
                               cascade=True)
                elif not is_list and value == entity_id:
                    if _is_optional(src, field_name):
                        setattr(ref, field_name, None)
                        self._save(ref, "UPDATE", before, f"cleared {field_name} (deleted {cls.kind})",
                                   cascade=True)
                    else:
                        self._delete(src, ref.id)
        for src, field_name, where, dst in NESTED_REFERENCES:
            if dst is not cls:
                continue
            for ref in self.repo.list(cast(Type[Entity], src)):
                value = getattr(ref, field_name)
                if entity_id in nested_ids(value, where):
                    before = copy.deepcopy(ref)
                    setattr(ref, field_name, without_nested(value, where, entity_id))
                    self._save(ref, "UPDATE", before, f"removed {field_name} entry of deleted {cls.kind} {entity_id}",
                               cascade=True)
        self._remove(entity)

    def _check_refs(self, entity: Entity, known_ids: Optional[Dict[type, Set[str]]] = None) -> None:
        """Every referenced ID must exist (in the repo, or in known_ids during import)."""
        for src, field_name, dst, is_list, _ in REFERENCES:
            if src is not type(entity):
                continue
            value = getattr(entity, field_name)
            for ref_id in (value or []) if is_list else ([value] if value else []):
                target = self.repo.get(dst, ref_id) if known_ids is None else None
                if not (target if known_ids is None else ref_id in known_ids[dst]):
                    raise NotFoundError(f"{type(entity).__name__}.{field_name}: {dst.__name__} '{ref_id}' not found.")
                if isinstance(target, BusinessUnit):
                    self._check_not_closed(entity, target)
        for src, field_name, where, dst in NESTED_REFERENCES:
            if src is not type(entity):
                continue
            for ref_id in nested_ids(getattr(entity, field_name), where):
                found = self.repo.get(dst, ref_id) is not None if known_ids is None else ref_id in known_ids[dst]
                if not found:
                    raise NotFoundError(f"{type(entity).__name__}.{field_name}: {dst.__name__} '{ref_id}' not found.")

    @staticmethod
    def _check_not_closed(entity: Entity, unit: BusinessUnit) -> None:
        """Nothing can belong to a closed unit, except units that are closed themselves."""
        if unit.closed_on and not (isinstance(entity, BusinessUnit) and entity.closed_on):
            label = getattr(entity, "name", None) or getattr(entity, "title", None) or entity.kind
            raise ValidationError(f"'{label}' cannot belong to '{unit.name}' ({unit.number}): "
                                  f"the unit was closed on {unit.closed_on}.")

    # -- field validation (no repository access, so it also works on import batches) --

    @staticmethod
    def _name(entity: Entity, what: str) -> None:
        name = getattr(entity, "name", None)  # every entity validated here has a name
        if not name or not str(name).strip():
            raise ValidationError(f"{what} name cannot be empty.")
        setattr(entity, "name", str(name).strip())  # noqa: B010

    @staticmethod
    def _enum(value: Any, allowed: Iterable[str], field_name: str) -> None:
        if value not in allowed:
            raise ValidationError(f"{field_name} must be one of {', '.join(allowed)} (got {value!r}).")

    @staticmethod
    def _date(value: Any, field_name: str) -> None:
        try:
            date.fromisoformat(str(value)[:10])
        except ValueError as e:
            raise ValidationError(f"{field_name} must be an ISO date (YYYY-MM-DD), got {value!r}.") from e

    @staticmethod
    def _non_negative(value: Any, field_name: str) -> None:
        if value is not None and (not isinstance(value, (int, float)) or value < 0):
            raise ValidationError(f"{field_name} must be a non-negative number.")

    def _validate(self, e: Entity) -> None:  # provided by the service that knows the entity types
        raise NotImplementedError

