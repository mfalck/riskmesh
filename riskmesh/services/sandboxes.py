"""
Sandboxes: temporary, independent analyses of a workspace (docs/SANDBOXES.md).

A sandbox is a workspace of its own, in a SQLite file that bootstrap.py opens as <workspace>~<slug>.
This mixin holds both sides of it:

- in the main analysis, the register of its sandboxes (SandboxRecord), and what a copy contains;
- in a sandbox, the mark that says what it is (SandboxInfo), and the rules that follow from it:
  never closing periods, users and anchors managed in the main analysis, and read-only once it has
  expired or been archived.

Creating and deleting the files is in bootstrap.py, which knows where they are.
"""

import copy
import re
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple, Type

from ..domain import audit
from ..domain.errors import ConflictError, NotFoundError, ValidationError
from ..domain.models import (
    DATA_TYPES,
    NESTED_REFERENCES,
    REFERENCES,
    SANDBOX_SOURCES,
    SANDBOX_STATUSES,
    BusinessUnit,
    Control,
    Correlation,
    Entity,
    ImportFile,
    Kri,
    OrgEvent,
    Risk,
    SandboxInfo,
    SandboxRecord,
    nested_ids,
)
from .core import _is_optional
from .users import USER_WRITE_METHODS

# never copied into a sandbox: the raw archive of imported files, the organisation's history, and the
# sandboxes' own register and mark
NOT_COPIED = (ImportFile, OrgEvent, SandboxRecord, SandboxInfo)
# a sandbox is not part of the overall risk picture: no closed periods, and users, tokens and anchors
# belong to the main analysis
NOT_IN_SANDBOX = USER_WRITE_METHODS + (
    "_store_anchor", "_close_prepared", "_store_period", "_set_period_anchor", "reopen_period",
    "_start_closing_job", "_store_closing_run", "reset_all", "mark_dataset")
# what may still be written in a sandbox that has expired or is archived: stored analysis runs (reading
# a report stores its run) and the mark itself (extending, archiving)
WHILE_READ_ONLY = ("_store_run", "_sync_sandbox_info")

SANDBOX_WRITE_METHODS = ("_register_sandbox", "_update_sandbox_record", "_mark_sandbox", "_sync_sandbox_info")


def _today() -> str:
    return date.today().isoformat()


def slug_for(title: str, taken: Set[str]) -> str:
    """An address-safe id from a title (never a path): lower-case letters, digits and -, unique."""
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:30].strip("-") or "sandbox"
    slug, n = base, 2
    while slug in taken:
        slug = f"{base}-{n}"
        n += 1
    return slug


class Sandboxes:
    if TYPE_CHECKING:
        repo: Any
        actor: str
        def _create(self, cls: Any, **data: Any) -> Any: ...
        def _update(self, cls: Any, entity_id: str, changes: Dict[str, Any]) -> Any: ...
        def _delete(self, cls: Any, entity_id: str) -> None: ...
        def _descendant_ids(self, unit_id: str, units: Optional[List[BusinessUnit]] = None) -> List[str]: ...

    # =====================================================================
    # In a sandbox: what it is
    # =====================================================================

    def sandbox_info(self) -> Optional[SandboxInfo]:
        found = self.repo.list(SandboxInfo)
        return found[0] if found else None

    @property
    def is_sandbox(self) -> bool:
        return self.sandbox_info() is not None

    @staticmethod
    def _lifecycle(status: str, expires_on: str) -> str:
        if status != "active":
            return status
        return "expired" if _today() > expires_on else "active"

    def sandbox_state(self) -> Optional[str]:
        """active, expired or archived; None outside a sandbox."""
        info = self.sandbox_info()
        return self._lifecycle(info.status, info.expires_on) if info else None

    def sandbox_notice(self) -> Optional[str]:
        """The line every client and report shows in a sandbox; None elsewhere."""
        info = self.sandbox_info()
        if info is None:
            return None
        notice = (f"TEMPORARY - not part of the overall risk picture: {info.title} "
                  f"(owner {info.owner}, expires {info.expires_on})")
        state = self._lifecycle(info.status, info.expires_on)
        return notice + {"expired": " - EXPIRED, read-only", "archived": " - ARCHIVED, read-only"}.get(state, "")

    def _check_writable(self, method: str, nested: bool = False) -> None:
        """
        Called before every write (risk_service._write). A write inside another (nested) was let in
        with it, but what is never done in a sandbox is checked there too.
        """
        if nested and method not in NOT_IN_SANDBOX:
            return
        info = self.sandbox_info()
        if info is None:
            return
        if method in NOT_IN_SANDBOX:
            raise ConflictError(
                f"'{info.title}' is a sandbox, not part of the overall risk picture: periods are not closed in it, "
                f"and users, tokens and anchors are managed in the main analysis ({info.parent}).")
        state = self._lifecycle(info.status, info.expires_on)
        if state != "active" and method not in WHILE_READ_ONLY:
            why = (f"expired on {info.expires_on}" if state == "expired" else "is archived")
            raise ConflictError(f"The sandbox '{info.title}' {why} and is read-only."
                                + (" Its owner or an administrator can extend it." if state == "expired" else ""))

    def _mark_sandbox(self, **fields: Any) -> SandboxInfo:
        """Marks a new sandbox's data. Only bootstrap.py calls it, when the sandbox is made."""
        if self.repo.list(SandboxInfo):
            raise ConflictError("The data is already marked as a sandbox.")
        return self._create(SandboxInfo, **fields)

    def _sync_sandbox_info(self, **changes: Any) -> SandboxInfo:
        """Keeps the mark in step with the register (extending, archiving)."""
        info = self.sandbox_info()
        if info is None:
            raise NotFoundError("This data is not a sandbox.")
        return self._update(SandboxInfo, info.id, changes)

    def _sandbox_import(self, batch: Dict[Any, List[Any]], replace: bool) -> None:
        """
        Called by import_data. A sandbox stays one whatever the file says, and has no sandboxes of its
        own. A sandbox's export brings its mark along, so it is only imported where nothing is lost:
        into empty storage (anywhere else, the main analysis would turn into a sandbox).
        """
        current = self.repo.list(SandboxInfo)
        if current:
            batch[SandboxInfo] = current
            batch[SandboxRecord] = []
        elif batch[SandboxInfo]:
            if not replace or any(self.repo.list(cls) for cls in DATA_TYPES):
                info = batch[SandboxInfo][0]
                raise ConflictError(
                    f"The file is an export of the sandbox '{getattr(info, 'title', '?')}'. Importing it here would "
                    "mark this workspace as a sandbox: import it into empty storage, or move chosen results "
                    "from the sandbox itself.")
            batch[SandboxRecord] = []

    # =====================================================================
    # In the main analysis: the register
    # =====================================================================

    def list_sandboxes(self, include_deleted: bool = False) -> List[SandboxRecord]:
        found = [r for r in self.repo.list(SandboxRecord) if include_deleted or r.status != "deleted"]
        return sorted(found, key=lambda r: (r.created_at or "", r.slug))

    def get_sandbox(self, slug: str) -> SandboxRecord:
        for record in self.repo.list(SandboxRecord):
            if record.slug == slug:
                return record
        raise NotFoundError(f"Sandbox '{slug}' not found.")

    def sandbox_view(self, record: SandboxRecord) -> Dict[str, Any]:
        """A register entry as clients show it, with its state worked out from the date."""
        view = {k: v for k, v in record.to_dict().items() if k != "file"}
        view["state"] = self._lifecycle(record.status, record.expires_on)
        return view

    def check_sandbox_request(self, title: str, expires_on: str, source: str, unit_ids: List[str],
                              limit: int) -> List[str]:
        """Checks a new sandbox before anything is made; returns the units to copy (with those below them)."""
        if self.is_sandbox:
            raise ConflictError("A sandbox cannot have sandboxes of its own.")
        if not (title or "").strip():
            raise ValidationError("A sandbox needs a title.")
        if source not in SANDBOX_SOURCES:
            raise ValidationError(f"source must be one of {', '.join(SANDBOX_SOURCES)}")
        try:
            day = date.fromisoformat(str(expires_on)[:10])
        except ValueError as e:
            raise ValidationError(f"expires_on must be a date (YYYY-MM-DD), not {expires_on!r}") from e
        if day.isoformat() < _today():
            raise ValidationError("expires_on cannot be in the past.")
        if len([r for r in self.repo.list(SandboxRecord) if r.status != "deleted"]) >= limit:
            raise ConflictError(f"This workspace already has {limit} sandboxes (sandboxes.max): archive or delete "
                                "one first.")
        if source != "units":
            if unit_ids:
                raise ValidationError("unit_ids are only for source 'units'.")
            return []
        if not unit_ids:
            raise ValidationError("Choose the business units to copy.")
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        missing = [u for u in unit_ids if u not in units]
        if missing:
            raise NotFoundError(f"Business unit '{missing[0]}' not found.")
        chosen: Set[str] = set()
        for unit_id in unit_ids:
            chosen |= {unit_id, *self._descendant_ids(unit_id, list(units.values()))}
        return sorted(chosen)

    def _register_sandbox(self, **fields: Any) -> SandboxRecord:
        taken = {r.slug for r in self.repo.list(SandboxRecord)}
        fields["slug"] = slug_for(fields.get("title") or "", taken)
        fields.setdefault("owner", self.actor)
        if fields.get("status", "active") not in SANDBOX_STATUSES:
            raise ValidationError(f"status must be one of {', '.join(SANDBOX_STATUSES)}")
        return self._create(SandboxRecord, **fields)

    def _update_sandbox_record(self, slug: str, **changes: Any) -> SandboxRecord:
        return self._update(SandboxRecord, self.get_sandbox(slug).id, changes)

    # =====================================================================
    # In the main analysis: what a copy contains
    # =====================================================================

    def sandbox_selection(self, source: str, unit_ids: List[str]) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """
        The data a new sandbox starts with, in the export format, and the fingerprint of each copied
        entity's original. `units`: the units (with those below them), what belongs to them (risks,
        controls, assets, services, objectives, appetites, KRIs, findings and incidents of their risks),
        and what those refer to (people, suppliers, drivers, units above them, ...). References to
        anything not copied are left out, and an entity that cannot do without one is not copied.
        """
        if source == "empty":
            return {}, {}
        types = [cls for cls in DATA_TYPES if cls not in NOT_COPIED]
        stored: Dict[Type[Entity], Dict[str, Entity]] = {cls: {e.id: e for e in self.repo.list(cls)} for cls in types}
        if source == "copy":
            chosen = {cls: set(items) for cls, items in stored.items()}
        else:
            chosen = self._units_closure(stored, set(unit_ids))
        copies = {cls: {i: copy.deepcopy(stored[cls][i]) for i in ids} for cls, ids in chosen.items()}
        self._prune(copies)
        origins = {f"{cls.kind}:{i}": audit.state_hash(stored[cls][i]) or ""
                   for cls, items in copies.items() for i in items}
        data = {cls.kind + "s": [e.to_dict() for e in items.values()] for cls, items in copies.items()}
        data[OrgEvent.kind + "s"] = []  # the history starts with the sandbox
        return data, origins

    @staticmethod
    def _units_closure(stored: Dict[Type[Entity], Dict[str, Entity]], units: Set[str]) -> Dict[Type[Entity], Set[str]]:
        chosen: Dict[Type[Entity], Set[str]] = {cls: set() for cls in stored}
        chosen[BusinessUnit] = set(units)
        owners = (BusinessUnit, Risk, Control, Kri)  # what belongs to these is copied with them
        changed = True
        while changed:  # what belongs to the chosen units
            changed = False
            for src, name, dst, is_list, _ in REFERENCES:
                if src not in stored or dst not in owners or src is BusinessUnit:
                    continue
                if is_list and not (src is Control and dst is Risk):  # a control on a copied risk comes along
                    continue
                for entity in stored[src].values():
                    if entity.id in chosen[src]:
                        continue
                    value = getattr(entity, name)
                    hits = set(value or []) if is_list else ({value} if value else set())
                    if hits & chosen[dst]:
                        chosen[src].add(entity.id)
                        changed = True
        changed = True
        while changed:  # and what those refer to (never more risks, controls or KRIs)
            changed = False
            for src, name, dst, is_list, _ in REFERENCES:
                if src not in stored or dst not in stored or dst in (Risk, Control, Kri) or src is Correlation:
                    continue
                for entity_id in list(chosen[src]):
                    value = getattr(stored[src][entity_id], name)
                    for target in (value or []) if is_list else ([value] if value else []):
                        if target in stored[dst] and target not in chosen[dst]:
                            chosen[dst].add(target)
                            changed = True
            for src, name, where, dst in NESTED_REFERENCES:
                if src not in stored or dst not in stored:
                    continue
                for entity_id in list(chosen[src]):
                    for target in nested_ids(getattr(stored[src][entity_id], name), where):
                        if target in stored[dst] and target not in chosen[dst]:
                            chosen[dst].add(target)
                            changed = True
        return chosen

    @staticmethod
    def _prune(copies: Dict[Type[Entity], Dict[str, Entity]]) -> None:
        """Leaves out references to what is not copied; drops an entity that needs one, until none is left."""
        changed = True
        while changed:
            changed = False
            for src, name, dst, is_list, _ in REFERENCES:
                if src not in copies:
                    continue
                present = copies.get(dst, {})
                for entity_id, entity in list(copies[src].items()):
                    value = getattr(entity, name)
                    if is_list:
                        kept = [v for v in value or [] if v in present]
                        if kept != list(value or []):
                            setattr(entity, name, kept)
                    elif value and value not in present:
                        if _is_optional(src, name):
                            setattr(entity, name, None)
                        else:
                            del copies[src][entity_id]
                            changed = True
            for src, name, where, dst in NESTED_REFERENCES:
                if src not in copies:
                    continue
                present = copies.get(dst, {})
                for entity in copies[src].values():
                    value = getattr(entity, name)
                    if where in ("key", "value"):
                        kept_dict = {k: v for k, v in (value or {}).items()
                                     if (k if where == "key" else v) in present}
                        if kept_dict != (value or {}):
                            setattr(entity, name, kept_dict)
                    else:
                        kept_list = [d for d in value or []
                                     if not (isinstance(d, dict) and d.get(where)) or d[where] in present]
                        if kept_list != list(value or []):
                            setattr(entity, name, kept_list)


__all__ = ["NOT_COPIED", "NOT_IN_SANDBOX", "SANDBOX_WRITE_METHODS", "Sandboxes", "slug_for"]
