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
from uuid import NAMESPACE_URL, uuid5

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
    CurrencySetting,
    DatasetInfo,
    Entity,
    ImportFile,
    Kri,
    OrgEvent,
    Risk,
    SandboxInfo,
    SandboxRecord,
    nested_ids,
)
from .core import _is_optional, _now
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
        if batch[SandboxRecord] and not replace and not current:
            # the register is only changed by RiskMesh itself (making, extending, archiving, deleting). A
            # merge may bring it back as it is (its own export); a restore of everything (replace) keeps it,
            # and the paths in it are never used (bootstrap.py)
            for record in batch[SandboxRecord]:
                stored = self.repo.get(SandboxRecord, record.id)
                if stored is None or audit.diff(stored, record):
                    raise ConflictError("The file adds or changes sandboxes. They are made, extended, archived and "
                                        "deleted in RiskMesh, not imported: leave sandbox_records out of the file.")
            batch[SandboxRecord] = []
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
        # a sandbox's amounts are in its workspace's currency, whatever it starts with
        currency = {CurrencySetting.collection: [c.to_dict() for c in self.repo.list(CurrencySetting)]}
        if source == "empty":
            return (currency if currency[CurrencySetting.collection] else {}), {}
        types = [cls for cls in DATA_TYPES if cls not in NOT_COPIED and cls is not CurrencySetting]
        stored: Dict[Type[Entity], Dict[str, Entity]] = {cls: {e.id: e for e in self.repo.list(cls)} for cls in types}
        if source == "copy":
            chosen = {cls: set(items) for cls, items in stored.items()}
        else:
            chosen = self._units_closure(stored, set(unit_ids))
        copies = {cls: {i: copy.deepcopy(stored[cls][i]) for i in ids} for cls, ids in chosen.items()}
        self._prune(copies)
        origins = {f"{cls.kind}:{i}": audit.state_hash(stored[cls][i]) or ""
                   for cls, items in copies.items() for i in items}
        data = {cls.collection: [e.to_dict() for e in items.values()] for cls, items in copies.items()}
        data[OrgEvent.collection] = []  # the history starts with the sandbox
        return {**data, **currency}, origins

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




# =========================================================================
# Moving results back (promote): preview, then apply in one change
# =========================================================================

MOVABLE = tuple(cls for cls in DATA_TYPES if cls not in NOT_COPIED and cls not in (DatasetInfo, CurrencySetting))


class Promotion:
    """
    Moves chosen entities of a sandbox to the main analysis (the methods are on the main analysis's
    service; `sandbox` is the sandbox's). Each chosen entity is:

    - new: made in the sandbox (or chosen to be moved as new): created;
    - update: copied, its original unchanged since: replaced by the sandbox's version;
    - unchanged: nothing to move;
    - conflict: copied, but its original changed (or was deleted) since: refused, unless moved as new.

    Anything a moved entity refers to must exist in the main analysis, be moved as well, or be
    mapped to one there; otherwise it is listed as missing and nothing is moved.
    """

    if TYPE_CHECKING:
        repo: Any
        actor: str
        def sandbox_info(self) -> Optional[SandboxInfo]: ...
        def import_data(self, data: Dict[str, Any], replace: bool = True) -> Dict[str, int]: ...
        def context(self, actor: Optional[str] = None, source: Optional[str] = None,
                    reason: Optional[str] = None, actor_id: Optional[str] = None) -> Any: ...
        def as_one_change(self, work: Any) -> Any: ...
        @property
        def currency_code(self) -> str: ...

    def promotion_preview(self, sandbox: Any, ids: List[str], mapping: Optional[Dict[str, str]] = None,
                          as_new: Optional[List[str]] = None) -> Dict[str, Any]:
        """What moving `ids` from the sandbox would do; nothing is changed."""
        return self._promotion(sandbox, ids, mapping or {}, as_new or [])[0]

    def promote_from(self, sandbox: Any, ids: List[str], preview_hash: str, mapping: Optional[Dict[str, str]] = None,
                     as_new: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Moves the entities as previewed, in one change of the main analysis, recorded with the sandbox as
        its source. Refused if the preview has conflicts or missing references, or if either side
        changed since the preview (preview_hash).
        """
        preview, data, moved = self._promotion(sandbox, ids, mapping or {}, as_new or [])
        if preview["preview_hash"] != preview_hash:
            raise ConflictError("The main analysis or the sandbox changed since the preview: preview again.")
        if not preview["ok"]:
            raise ConflictError("The preview has conflicts or missing references: resolve them first.")
        info = sandbox.sandbox_info()
        fingerprint = audit.sha256(sandbox.export_data())
        if any(data.values()):
            with self.context(source=f"sandbox:{info.parent}~{info.slug}",
                              reason=f"moved from sandbox '{info.title}' (export {fingerprint[:16]})"):
                self.import_data(data, replace=False)
        # the sandbox remembers what it moved, and that the main analysis now holds its versions
        origins = dict(info.origins)
        for cls, sandbox_id, main_id in moved:
            stored = self.repo.get(cls, main_id)
            if sandbox_id == main_id and stored is not None:
                origins[f"{cls.kind}:{main_id}"] = audit.state_hash(stored) or ""
        record = {"at": _now(), "by": self.actor, "items": [i for i in preview["items"] if i["status"] != "unchanged"],
                  "fingerprint": fingerprint}
        sandbox._sync_sandbox_info(origins=origins, promotions=[*info.promotions, record])
        return {**preview, "moved": len(moved), "fingerprint": fingerprint}

    def _promotion(self, sandbox: Any, ids: List[str], mapping: Dict[str, str],
                   as_new: List[str]) -> Tuple[Dict[str, Any], Dict[str, Any], List[Tuple[Any, str, str]]]:
        info = sandbox.sandbox_info()
        if info is None:
            raise ConflictError("Results are only moved from a sandbox.")
        if self.sandbox_info() is not None:
            raise ConflictError("Results are moved to the main analysis, not to another sandbox.")
        if sandbox.currency_code != self.currency_code:
            raise ConflictError(f"The sandbox's amounts are in {sandbox.currency_code}, the main analysis's in "
                                f"{self.currency_code}: amounts are never mixed.")
        if not ids and not as_new:
            raise ValidationError("Choose what to move.")
        where: Dict[str, Any] = {}  # sandbox id -> its type
        theirs: Dict[str, Entity] = {}
        for cls in MOVABLE:
            for entity in sandbox.repo.list(cls):
                where[entity.id] = cls
                theirs[entity.id] = entity
        for entity_id in [*ids, *as_new]:
            if entity_id not in where:
                raise NotFoundError(f"'{entity_id}' is not something in the sandbox that can be moved.")
        for source_id, target_id in mapping.items():
            kind = where.get(source_id)
            if kind is None or self.repo.get(kind, target_id) is None:
                raise NotFoundError(f"Cannot map '{source_id}' to '{target_id}': both must exist, of the same kind.")
        chosen = list(dict.fromkeys([*ids, *as_new]))
        # a new id the preview shows and the move then uses: the same for the same sandbox and move
        new_ids = {i: (str(uuid5(NAMESPACE_URL, f"riskmesh:{info.parent}~{info.slug}:{len(info.promotions)}:{i}"))
                       if i in as_new else i) for i in chosen}
        items: List[Dict[str, Any]] = []
        moved: List[Tuple[Any, str, str]] = []
        copies: Dict[Any, List[Entity]] = {cls: [] for cls in MOVABLE}
        states: Dict[str, Any] = {}
        for entity_id in chosen:
            cls, mine = where[entity_id], theirs[entity_id]
            current = self.repo.get(cls, entity_id)
            origin = info.origins.get(f"{cls.kind}:{entity_id}")
            states[entity_id] = [audit.state_hash(mine), audit.state_hash(current) if current else None]
            item: Dict[str, Any] = {"kind": cls.kind, "id": entity_id, "name": getattr(mine, "name", None)
                                    or getattr(mine, "title", None) or entity_id}
            if entity_id in as_new:
                item["status"], item["new_id"] = "new", new_ids[entity_id]
            elif origin is None and current is None:
                item["status"] = "new"
            elif current is None:
                item.update(status="conflict", reason="deleted in the main analysis since it was copied")
            elif origin is None or audit.state_hash(current) != origin:
                item.update(status="conflict", reason="changed in the main analysis since it was copied",
                            differences=audit.diff(current, mine))
            elif not audit.diff(current, mine):
                item["status"] = "unchanged"
            else:
                item.update(status="update", changes=audit.diff(current, mine))
            items.append(item)
            if item["status"] in ("new", "update"):
                moved.append((cls, entity_id, new_ids[entity_id]))
                copies[cls].append(mine)
        missing: Dict[str, Dict[str, Any]] = {}
        renamed = {**mapping, **{k: v for k, v in new_ids.items() if k != v}}
        out: Dict[Any, List[Entity]] = {cls: [] for cls in MOVABLE}
        for cls, items_of in copies.items():
            for mine in items_of:
                entity = copy.deepcopy(mine)
                entity.id = new_ids[mine.id]
                self._promote_refs(entity, mine, chosen, renamed, missing, theirs)
                out[cls].append(entity)
        ok = not missing and all(i["status"] != "conflict" for i in items)
        preview = {"sandbox": info.slug, "items": items, "missing": list(missing.values()), "ok": ok}
        preview["preview_hash"] = audit.sha256({"states": states, "mapping": mapping, "as_new": sorted(as_new),
                                                "ids": chosen,
                                                "refs": sorted(missing)})
        data = {cls.collection: [e.to_dict() for e in entities] for cls, entities in out.items() if entities}
        return preview, data, moved

    def _promote_refs(self, entity: Entity, mine: Entity, chosen: List[str], renamed: Dict[str, str],
                      missing: Dict[str, Dict[str, Any]], theirs: Dict[str, Entity]) -> None:
        """Points the references of a moved entity at the main analysis; lists what is not there."""
        def resolve(target_cls: Any, target: str) -> str:
            if target in renamed:
                return renamed[target]
            if target in chosen or self.repo.get(target_cls, target) is not None:
                return target
            gone = theirs.get(target)
            entry = missing.setdefault(target, {
                "kind": target_cls.kind, "id": target,
                "name": (getattr(gone, "name", None) or getattr(gone, "title", None)) if gone else None,
                "needed_by": []})
            entry["needed_by"].append(getattr(mine, "name", None) or mine.id)
            return target
        for src, name, dst, is_list, _ in REFERENCES:
            if not isinstance(entity, src):
                continue
            value = getattr(entity, name)
            if is_list:
                setattr(entity, name, [resolve(dst, v) for v in value or []])
            elif value:
                setattr(entity, name, resolve(dst, value))
        for src, name, where, dst in NESTED_REFERENCES:
            if not isinstance(entity, src):
                continue
            value = getattr(entity, name)
            if where == "key":
                setattr(entity, name, {resolve(dst, k): v for k, v in (value or {}).items()})
            elif where == "value":
                setattr(entity, name, {k: resolve(dst, v) if v else v for k, v in (value or {}).items()})
            else:
                setattr(entity, name, [{**d, where: resolve(dst, d[where])} if isinstance(d, dict) and d.get(where)
                                       else d for d in value or []])


__all__ = ["MOVABLE", "NOT_COPIED", "NOT_IN_SANDBOX", "SANDBOX_WRITE_METHODS", "Promotion", "Sandboxes", "slug_for"]
