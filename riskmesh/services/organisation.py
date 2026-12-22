"""
An organisation that changes: department numbers, history, splits and mergers, and the matrix.

- Numbers: every unit has a permanent number (BU-0012). It survives a change
  of name or parent and is never reused, not even after the unit is deleted.
- History: every change is recorded with the date it took effect. Only ever
  added to. A date may be in the past, but not before the unit's latest
  change, and not in the future (plan a reorganisation in its own workspace).
- A unit that no longer exists is closed, not deleted, and only when nothing
  belongs to it any more.
- Splits and mergers: everything that belongs to a closing unit must be given
  to a successor, and who owns the risk in each successor must be decided.
  It is all one transaction.
- Matrix: units also belong to nodes of other dimensions (product, project,
  country ...). Each dimension rolls up by itself, and a risk counts once in
  each total.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Type, cast

import numpy as np

from ..domain import analytic, audit, risk_model
from ..domain import organisation as org
from ..domain.errors import ConflictError, NotFoundError, ValidationError
from ..domain.models import (
    ORG_EVENT_TYPES,
    REFERENCES,
    Asset,
    AuditEntry,
    BusinessUnit,
    Entity,
    NumberSeries,
    OrgDimension,
    OrgEvent,
    OrgNode,
    Person,
    Risk,
    Vulnerability,
)
from .core import ServiceCore

SERIES_ID = "business_unit"
MAX_NOTE = 250
MATRIX_TRIALS = 50_000   # simulated years for a dimension with dependence
# (type, field) of everything that belongs to a unit; units below it are handled separately
BELONGS: List[Tuple[Type[Entity], str]] = [(cast(Type[Entity], src), f) for src, f, dst, is_list, _ in REFERENCES
           if dst is BusinessUnit and src is not BusinessUnit and not is_list]


def _label(e: Entity) -> str:
    return str(getattr(e, "name", None) or getattr(e, "title", None)
               or " ".join(str(v) for v in (getattr(e, "date", None), getattr(e, "category", None)) if v) or e.id)


class Organisation(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        copula: Any   # dependence.Copula, see RiskService.copula
        def _check_unit_rules(self, bu: BusinessUnit) -> None: ...
        def get_business_unit(self, unit_id: str) -> BusinessUnit: ...
        def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]: ...
        def correlation_pairs(self, risk_ids: Any = None) -> List[Any]: ...
        def _check_accountable_change(self, dimension_id: str, changes: Dict[str, Any]) -> None: ...

    # -- validation (called from RiskService._validate) --------------------------------------

    def _validate_organisation(self, e: Entity) -> bool:
        if isinstance(e, OrgDimension):
            self._name(e, "Dimension")
            return True
        if isinstance(e, OrgNode):
            self._name(e, "Dimension value")
            if e.parent_id == e.id:
                raise ValidationError("A dimension value cannot be placed below itself.")
            return True
        if isinstance(e, OrgEvent):
            self._enum(e.event_type, ORG_EVENT_TYPES, "event_type")
            self._date(e.effective_date, "effective_date")
            if not isinstance(e.states, dict) or not all(isinstance(s, dict) and s.get("name")
                                                         for s in e.states.values()):
                raise ValidationError("An organisation event needs the state of each unit it changed.")
            if e.note and len(e.note) > MAX_NOTE:
                raise ValidationError(f"The note can be at most {MAX_NOTE} characters.")
            return True
        return False

    # -- numbers ---------------------------------------------------------------------------------

    def _org_events(self) -> List[OrgEvent]:
        return org.ordered(self.repo.list(OrgEvent))

    def _number_units(self, units: Sequence[BusinessUnit], others: Iterable[BusinessUnit] = (),
                      events: Optional[Sequence[OrgEvent]] = None) -> None:
        """
        Gives units without a number their permanent one, and refuses numbers that were
        changed or belong (or once belonged) to another unit. Saves only the series.
        """
        known = org.states_on(self._org_events() if events is None else events)
        used: Dict[str, str] = {s["number"]: uid for uid, s in known.items() if s.get("number")}
        permanent = {uid: n for n, uid in used.items()}
        for u in others:
            if u.number:
                used.setdefault(u.number, u.id)
        for u in units:
            permanent_number = permanent.get(u.id)
            u.number = (str(u.number).strip() or None) if u.number else None
            if u.number is None:
                u.number = permanent_number
            elif permanent_number and u.number != permanent_number:
                raise ConflictError(f"'{u.name}' has the permanent number {permanent_number}; "
                                    f"it cannot be changed to {u.number}.")
            if u.number:
                try:
                    org.number_value(u.number)
                except ValueError as e:
                    raise ValidationError(str(e)) from e
                if used.setdefault(u.number, u.id) != u.id:
                    raise ConflictError(f"The number {u.number} belongs or belonged to another unit; "
                                        "numbers are never reused.")
        series = self.repo.get(NumberSeries, SERIES_ID) or NumberSeries(id=SERIES_ID)
        before = series.last_number
        series.last_number = max([before, *(org.number_value(n) for n in used)])
        for u in units:
            if u.number is None:
                series.last_number += 1
                u.number = org.format_number(series.last_number)
        if series.last_number != before:
            self.repo.save(series)

    # -- recording changes --------------------------------------------------------------------------

    def _effective(self, effective_date: Optional[str], unit_ids: Iterable[str],
                   events: Sequence[OrgEvent]) -> str:
        """The date a change takes effect, checked against today and the units' latest change."""
        last = org.last_change(events, unit_ids)
        today = date.today().isoformat()
        if not effective_date:
            return max(today, last or today)
        self._date(effective_date, "effective_date")
        day = date.fromisoformat(str(effective_date)[:10]).isoformat()
        if day > today:
            raise ValidationError("A change cannot take effect in the future. "
                                  "Plan a coming reorganisation in its own workspace.")
        if last and day < last:
            raise ValidationError(f"The change cannot take effect on {day}: the unit's latest change is from {last}.")
        return day

    def _add_event(self, event_type: str, day: str, states: Dict[str, Any], predecessors: Sequence[str] = (),
                   successors: Sequence[str] = (), note: Optional[str] = None) -> OrgEvent:
        seq = max((e.seq for e in self.repo.list(OrgEvent)), default=0) + 1
        event = OrgEvent(event_type=event_type, effective_date=day, seq=seq, unit_ids=sorted(states), states=states,
                         predecessor_ids=list(predecessors), successor_ids=list(successors), note=note)
        self._validate(event)
        self._save(event, "CREATE", details=f"{event_type.lower()} {day}: "
                   + ", ".join(f"{s.get('number')} {s['name']}" for s in states.values())[:200])
        return event

    def _check_timeline(self, since: str) -> None:
        problem = org.timeline_error(self._org_events(), since)
        if problem:
            raise ValidationError(problem)

    def _sync_history(self, effective_date: Optional[str] = None, note: Optional[str] = None) -> None:
        """
        Records every difference between the units as stored and as last recorded. All
        ways to change units (forms, Excel, import, deletion) end here, so none of them
        can leave a gap in the history.
        """
        events = self._org_events()
        known = org.states_on(events)
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        first: Optional[str] = None
        for uid in sorted(set(units) | set(known), key=lambda i: (known.get(i) or {}).get("number") or "~"):
            old = known.get(uid)
            if uid in units:
                new = org.snapshot(units[uid])
                if old is None and not new["number"]:
                    continue  # from before the history: see register_organisation
                if old is not None and not old.get("deleted") and not org.changed_fields(old, new):
                    continue
            elif old is not None and not old.get("deleted"):
                new = {**old, "deleted": True}
            else:
                continue
            kind = org.event_type(old, new)
            wanted = effective_date or (new["closed_on"] if kind == "CLOSED" else None)
            day = self._effective(wanted, [uid], events)
            self._add_event(kind, day, {uid: new}, note=note)
            first = min(first or day, day)
        if first:
            self._check_timeline(first)

    def register_organisation(self) -> int:
        """
        For data from before numbers and history existed: gives each unit its number and
        records the organisation as it is today as the start of its history. Does nothing
        once every unit is registered. A unit that was changed outside RiskMesh is left
        alone, so that verify_audit() still reports it. Returns how many were registered.
        """
        known = org.states_on(self._org_events())
        missing = [u for u in self.repo.list(BusinessUnit) if not u.number and u.id not in known]
        todo = []
        for u in sorted(missing, key=lambda u: (u.created_at or "", u.name, u.id)):
            entries = [e for e in self.repo.list(AuditEntry, entity_id=u.id) if e.entity_type == u.kind]
            last = max(entries, key=lambda e: e.seq or 0, default=None)
            if last is not None and last.state_hash in (audit.state_hash(u), audit.legacy_state_hash(u)):
                todo.append(u)
        if not todo:
            return 0
        self._number_units(todo)
        today = date.today().isoformat()
        for u in todo:
            before = self.repo.get(BusinessUnit, u.id)
            number, u = u.number, self.get_business_unit(u.id)
            u.number = number
            self._save(u, "UPDATE", before, details=f"{number} given to '{u.name}'")
        self._add_event("REGISTERED", today, {u.id: org.snapshot(self.get_business_unit(u.id)) for u in todo},
                        note="The start of the recorded history")
        return len(todo)

    # -- closing and reopening ---------------------------------------------------------------------------

    def unit_contents(self, unit_id: str) -> List[Dict[str, Any]]:
        """Everything that belongs directly to the unit, including the units right below it."""
        self.get_business_unit(unit_id)
        out = [{"id": u.id, "kind": u.kind, "name": u.name, "unit_id": unit_id}
               for u in self.repo.list(BusinessUnit, parent_id=unit_id) if not u.closed_on]
        for cls, field_name in BELONGS:
            out += [{"id": e.id, "kind": cls.kind, "name": _label(e), "unit_id": unit_id}
                    for e in self.repo.list(cls, **{field_name: unit_id})]
        return sorted(out, key=lambda x: (x["kind"], x["name"].lower(), x["id"]))

    def close_business_unit(self, unit_id: str, effective_date: Optional[str] = None,
                            note: Optional[str] = None) -> BusinessUnit:
        """Closes a unit that nothing belongs to. It keeps its number and its history."""
        unit = self._open_unit(unit_id)
        contents = self.unit_contents(unit_id)
        if contents:
            listed = ", ".join(f"{x['name']} ({x['kind'].replace('_', ' ')})" for x in contents[:8])
            raise ConflictError(f"'{unit.name}' still has {len(contents)} items: {listed}"
                                + (" ..." if len(contents) > 8 else "")
                                + ". Move them, or split or merge the unit instead.")
        day = self._effective(effective_date, [unit_id], self._org_events())
        self._update(BusinessUnit, unit_id, {"closed_on": day})
        self._sync_history(day, note)
        return self.get_business_unit(unit_id)

    def reopen_business_unit(self, unit_id: str, effective_date: Optional[str] = None,
                             note: Optional[str] = None) -> BusinessUnit:
        unit = self.get_business_unit(unit_id)
        if not unit.closed_on:
            raise ConflictError(f"'{unit.name}' is not closed.")
        day = self._effective(effective_date, [unit_id], self._org_events())
        unit.closed_on = None
        self._check_unit_rules(unit)
        self._update(BusinessUnit, unit_id, {"closed_on": None})
        self._sync_history(day, note)
        return self.get_business_unit(unit_id)

    def _open_unit(self, unit_id: str) -> BusinessUnit:
        unit = self.get_business_unit(unit_id)
        if unit.closed_on:
            raise ConflictError(f"'{unit.name}' ({unit.number}) was closed on {unit.closed_on}.")
        return unit

    # -- splits and mergers ---------------------------------------------------------------------------------

    def plan_reorganisation(self, predecessor_ids: Sequence[str]) -> Dict[str, Any]:
        """What must be decided before these units are split or merged."""
        ids = list(dict.fromkeys(predecessor_ids))
        units = [self._open_unit(i) for i in ids]
        people = {p.id: p.name for p in self.repo.list(Person)}
        return {
            "units": [{"id": u.id, "number": u.number, "name": u.name, "parent_id": u.parent_id,
                       "risk_owner_id": u.risk_owner_id, "risk_owner": people.get(u.risk_owner_id or ""),
                       "delegate_ids": u.delegate_ids,
                       "delegates": [people[d] for d in u.delegate_ids if d in people],
                       "dimension_node_ids": u.dimension_node_ids} for u in units],
            "items": [x for i in ids for x in self.unit_contents(i) if x["id"] not in ids],
            "earliest_date": org.last_change(self._org_events(), ids),
        }

    def reorganise(self, predecessor_ids: Sequence[str], successors: Sequence[Mapping[str, Any]],
                   assignments: Optional[Mapping[str, str]] = None, default: Optional[str] = None,
                   effective_date: Optional[str] = None, note: Optional[str] = None) -> Dict[str, Any]:
        """
        Splits, merges or otherwise replaces units, in one step.

        successors: what the units become. Either an existing unit, {"id": ...} (which may
        be one of the predecessors: it continues), or a new one, {"key": "a", "name": ...,
        "parent_id": ...} with optional code, organization_type, description and
        dimension_node_ids. Each needs "risk_owner_id" and "delegate_ids" (null and [] for
        nobody): who owns the risk afterwards is a decision. When a predecessor belongs to
        values in the matrix, so is "dimension_node_ids" for each successor ([] for none);
        otherwise its risk would quietly leave those roll-ups. Predecessors that are not
        successors are closed.

        assignments: {item id: successor id or key} for everything that belongs to a
        closing unit, including the units below it. Nothing moves silently: an item
        without an assignment is refused, unless `default` names the successor for the
        rest. Items of a unit that continues stay unless they are assigned.
        """
        chosen = dict(assignments or {})
        preds = list(dict.fromkeys(predecessor_ids))
        if not preds or not successors:
            raise ValidationError("Choose the units that change and what they become.")
        if note and len(note) > MAX_NOTE:
            raise ValidationError(f"The note can be at most {MAX_NOTE} characters.")
        old = {i: self._open_unit(i) for i in preds}
        kept, new_specs = self._check_successors(successors)
        if len(kept) == 1 and not new_specs and kept[0]["id"] not in old:
            preds.append(kept[0]["id"])  # merged into an existing unit, which continues
            old[kept[0]["id"]] = self._open_unit(kept[0]["id"])
        n_after = len(kept) + len(new_specs)
        if len(preds) == 1 and n_after == 1:
            raise ValidationError("One unit that becomes one unit is not a split or a merger: rename or move it.")
        kept_ids = {s["id"] for s in kept}
        closing = [i for i in preds if i not in kept_ids]
        if not closing and not new_specs:
            raise ValidationError("Nothing would change: no unit closes and no new unit is made.")
        in_matrix = any(u.dimension_node_ids for u in old.values())
        for spec in [*kept, *new_specs]:
            if in_matrix and spec.get("dimension_node_ids") is None:
                label = spec.get("name") or self.get_business_unit(spec["id"]).name
                raise ValidationError(f"Decide which values of the matrix '{label}' belongs to (none is fine).")
            if spec.get("dimension_node_ids") is not None:
                spec["dimension_node_ids"] = sorted(set(spec["dimension_node_ids"]))
            if spec.get("parent_id") in closing:
                raise ValidationError("A successor cannot be placed below a unit that closes.")
        for s in kept:
            if self.get_business_unit(s["id"]).parent_id in closing and "parent_id" not in s:
                raise ValidationError(f"'{self.get_business_unit(s['id']).name}' is below a unit that closes: "
                                      "choose its new parent.")

        # every item of a closing unit needs a destination
        items = {x["id"]: x for i in preds for x in self.unit_contents(i)
                 if x["id"] not in old and x["id"] not in kept_ids}
        keys = {s["key"] for s in new_specs}
        unknown = set(chosen) - set(items)
        if unknown:
            raise ValidationError(f"{len(unknown)} assigned items do not belong to these units "
                                  f"(any more): {', '.join(sorted(unknown)[:5])}. Load the plan again.")
        for target in [*chosen.values(), *([default] if default else [])]:
            if target not in keys | kept_ids:
                raise ValidationError(f"'{target}' is not one of the successors.")
        missing = [x for x in items.values() if x["unit_id"] in closing and x["id"] not in chosen]
        if missing and not default:
            listed = ", ".join(f"{x['name']} ({x['kind'].replace('_', ' ')})" for x in missing[:8])
            raise ValidationError(f"Decide where these {len(missing)} items go: {listed}"
                                  + (" ..." if len(missing) > 8 else "") + ".")
        for x in missing:
            chosen[x["id"]] = str(default)

        moved_units = [i for i, x in items.items() if x["kind"] == BusinessUnit.kind and i in chosen]
        touched = [*preds, *kept_ids, *moved_units]
        events = self._org_events()
        day = self._effective(effective_date, touched, events)
        known = org.states_on(events)
        kind = ("SPLIT" if len(preds) == 1 else "MERGED" if n_after == 1 else "REORGANISED")
        basis = f"{kind.lower()} {day}: " + ", ".join(f"{u.number} {u.name}" for u in old.values())
        with self.context(reason=f"{self.reason} - {basis}" if self.reason else basis):
            for uid in closing:
                self._update(BusinessUnit, uid, {"closed_on": day})
            created: Dict[str, str] = {}
            for spec in new_specs:
                unit = BusinessUnit(**{f: v for f, v in spec.items() if f != "key" and
                                       not (f in ("dimension_node_ids", "organization_type") and v is None)})
                self._validate(unit)
                self._check_unit_rules(unit)
                self._number_units([unit], self.repo.list(BusinessUnit))
                created[spec["key"]] = unit.id
                self._create(BusinessUnit, **{f: v for f, v in unit.to_dict().items()
                                              if f not in ("created_at", "updated_at")})
            for s in kept:
                current = self.get_business_unit(s["id"])
                changes = {f: v for f, v in s.items() if f != "id" and getattr(current, f) != v
                           and not (f == "dimension_node_ids" and v is None)}
                if changes:
                    self._update(BusinessUnit, s["id"], changes)
            classes: Dict[str, Tuple[Type[Entity], str]] = {cls.kind: (cls, f) for cls, f in BELONGS}
            classes[BusinessUnit.kind] = (BusinessUnit, "parent_id")
            moved = []
            for item_id, choice in chosen.items():
                item, target = items[item_id], created.get(choice, choice)
                if target == item["unit_id"]:
                    continue
                cls, field_name = classes[item["kind"]]
                self._update(cls, item_id, {field_name: target})
                moved.append({**item, "to": target})
            after = [*[s["id"] for s in kept], *created.values()]
            states = {uid: org.snapshot(self.get_business_unit(uid))
                      for uid in dict.fromkeys([*touched, *after])}
            event = self._add_event(kind, day, states, preds, after, note)
            self._sync_history(day)  # nothing left to record unless something else changed
            self._check_timeline(day)
            self._move_vulnerabilities(closing, {m["id"] for m in moved})
        return {"event": self._event_view(event, known), "closed": closing,
                "created": list(created.values()), "moved": moved}

    def _check_successors(self, successors: Sequence[Mapping[str, Any]]):
        """(existing, new) successor specs, checked."""
        allowed_new = {"key", "name", "parent_id", "code", "organization_type", "description",
                       "dimension_node_ids", "risk_owner_id", "delegate_ids", "lei", "country"}
        kept: List[Dict[str, Any]] = []
        new: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for raw in successors:
            spec = dict(raw)
            if bool(spec.get("id")) == bool(spec.get("key")):
                raise ValidationError("A successor is either an existing unit (id) or a new one (key and name).")
            ref = str(spec.get("id") or spec["key"])
            if ref in seen:
                raise ValidationError("The same successor is listed twice.")
            seen.add(ref)
            if spec.get("id"):
                spec.pop("key", None)
                label = self._open_unit(ref).name
                extra = set(spec) - {"id", "parent_id", "risk_owner_id", "delegate_ids", "dimension_node_ids"}
            else:
                spec.pop("id", None)
                label = str(spec.get("name") or ref)
                extra = set(spec) - allowed_new
                if not spec.get("name"):
                    raise ValidationError("A new unit needs a name.")
                if "parent_id" not in spec:
                    raise ValidationError(f"Choose the parent of '{label}' (null for a top unit).")
            if extra:
                raise ValidationError(f"Unknown fields for a successor: {', '.join(sorted(extra))}")
            if "risk_owner_id" not in spec or spec.get("delegate_ids") is None:
                raise ValidationError(f"Decide who owns the risk in '{label}', and the delegates (nobody is fine).")
            if spec["risk_owner_id"]:
                self._require(Person, spec["risk_owner_id"], "Person")
            if spec.get("parent_id"):
                self._open_unit(spec["parent_id"])
            (kept if "id" in spec else new).append(spec)
        return kept, new

    def _move_vulnerabilities(self, closing: Sequence[str], moved: Set[str]) -> None:
        """Vulnerabilities are derived: they follow their asset, or else the unit's only successor."""
        for v in self.repo.list(Vulnerability):
            if v.asset_id in moved or v.business_unit_id in closing:
                asset = self.repo.get(Asset, v.asset_id) if v.asset_id else None
                v.business_unit_id = asset.business_unit_id if asset else self.current_unit_id(v.business_unit_id)
                self.repo.save(v)

    # -- looking back ---------------------------------------------------------------------------------------

    def current_unit_id(self, unit_id: Optional[str]) -> Optional[str]:
        """Where a unit's history belongs today (see domain.organisation.current_unit)."""
        events = self._org_events()
        return org.current_unit(events, org.states_on(events), unit_id)

    def find_unit(self, text: str) -> str:
        """The id of a unit from its id, its number ("BU-0012", "12"), its name or a name it once had."""
        wanted = (text or "").strip()
        events = self._org_events()
        known = org.states_on(events)
        if wanted in known:
            return wanted
        number = org.parse_number(wanted)
        for uid, s in known.items():
            if number and s.get("number") == number:
                return uid
        low = wanted.lower()
        alive = org.existing(known)
        former = {uid for e in events for uid, s in e.states.items() if s["name"].lower() == low}
        for group in ({u for u, s in alive.items() if s["name"].lower() == low},
                      {u for u, s in known.items() if s["name"].lower() == low}, former):
            if len(group) == 1:
                return group.pop()
            if group:
                raise ConflictError(f"Several units are or were called '{wanted}': "
                                    + ", ".join(sorted(str(known[u].get("number")) for u in group))
                                    + ". Use the number.")
        raise NotFoundError(f"No unit has or had the number or name '{wanted}'.")

    def organisation_as_of(self, day: str) -> Dict[str, Any]:
        """
        The organisation on a date. `complete` is False before the date the history was
        started for data that is older than it: nothing is known about those units then.
        """
        self._date(day, "date")
        day = date.fromisoformat(str(day)[:10]).isoformat()
        if day > date.today().isoformat():
            raise ValidationError("The organisation can be shown up to today, not in the future.")
        events = self._org_events()
        alive = org.existing(org.states_on(events, day), day)
        started = [e.effective_date for e in events if e.event_type == "REGISTERED"]
        known_since = max(started) if started else min((e.effective_date for e in events), default=None)
        return {"date": day, "known_since": known_since, "complete": not started or day >= max(started),
                "unit_count": len(alive), "tree": org.tree(alive)}

    def _event_view(self, e: OrgEvent, before: Mapping[str, Any]) -> Dict[str, Any]:
        def brief(uid: str) -> Dict[str, Any]:
            s = e.states.get(uid) or before.get(uid) or {}
            return {"id": uid, "number": s.get("number"), "name": s.get("name")}

        units = []
        for uid in e.unit_ids:
            changes = org.changed_fields(before.get(uid), e.states[uid])
            if "parent_id" in changes:  # with names, as they were then
                changes["parent"] = [brief(p)["name"] if p else None for p in changes["parent_id"]]
            units.append({**brief(uid), "before": (before.get(uid) or {}).get("name"), "changes": changes})
        return {"id": e.id, "event_type": e.event_type, "effective_date": e.effective_date, "seq": e.seq,
                "recorded_at": e.created_at, "note": e.note, "units": units,
                "predecessors": [brief(u) for u in e.predecessor_ids],
                "successors": [brief(u) for u in e.successor_ids]}

    def organisation_history(self, unit_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """What changed and when, newest first; for one unit or the whole organisation."""
        out = []
        states: Dict[str, Any] = {}
        for e in self._org_events():
            if unit_id is None or unit_id in e.states or unit_id in (*e.predecessor_ids, *e.successor_ids):
                out.append(self._event_view(e, states))
            states = {**states, **e.states}
        return out[::-1]

    def unit_history(self, unit: str) -> Dict[str, Any]:
        """A unit (id, number, name or former name): its history, and what it came from and became."""
        uid = self.find_unit(unit)
        events = self._org_events()
        known = org.states_on(events)

        def brief(i: str) -> Dict[str, Any]:
            s = known.get(i, {})
            return {"id": i, "number": s.get("number"), "name": s.get("name"),
                    "closed_on": s.get("closed_on"), "deleted": bool(s.get("deleted"))}

        return {**brief(uid), "code": known[uid].get("code"), "current_id": self.current_unit_id(uid),
                "names": list(dict.fromkeys(e.states[uid]["name"] for e in events if uid in e.states)),
                "came_from": [brief(i) for i in org.lineage(events, uid, forwards=False)],
                "became": [brief(i) for i in org.lineage(events, uid, forwards=True)],
                "events": self.organisation_history(uid)}

    # -- matrix ------------------------------------------------------------------------------------------------

    def create_org_dimension(self, name: str, description: Optional[str] = None,
                             accountable: bool = False) -> OrgDimension:
        self._unique_name(OrgDimension, name)
        return self._create(OrgDimension, name=name, description=description, accountable=accountable)

    def list_org_dimensions(self) -> List[OrgDimension]:
        return sorted(self.repo.list(OrgDimension), key=lambda d: d.name.lower())

    def update_org_dimension(self, dimension_id: str, **changes: Any) -> OrgDimension:
        if "name" in changes:
            self._unique_name(OrgDimension, changes["name"], dimension_id)
        self._check_accountable_change(dimension_id, changes)
        return self._update(OrgDimension, dimension_id, changes)

    def delete_org_dimension(self, dimension_id: str) -> None:
        d = self._require(OrgDimension, dimension_id, "Dimension")
        if self.repo.list(OrgNode, dimension_id=dimension_id):
            raise ConflictError(f"'{d.name}' still has values; delete them first.")
        self._delete(OrgDimension, dimension_id)

    def create_org_node(self, dimension_id: str, name: str, **optional: Any) -> OrgNode:
        self._require(OrgDimension, dimension_id, "Dimension")
        node = OrgNode(name=name, dimension_id=dimension_id, parent_id=optional.get("parent_id"))
        self._check_node(node)
        return self._create(OrgNode, dimension_id=dimension_id, name=name, **optional)

    def list_org_nodes(self, dimension_id: Optional[str] = None) -> List[OrgNode]:
        filters = {"dimension_id": dimension_id} if dimension_id else {}
        return sorted(self.repo.list(OrgNode, **filters), key=lambda n: n.name.lower())

    def update_org_node(self, node_id: str, **changes: Any) -> OrgNode:
        node = self._require(OrgNode, node_id, "Dimension value")
        if "dimension_id" in changes and changes["dimension_id"] != node.dimension_id:
            raise ValidationError("A value cannot be moved to another dimension.")
        for f in ("name", "parent_id"):
            if f in changes:
                setattr(node, f, changes[f])
        self._check_node(node)
        return self._update(OrgNode, node_id, changes)

    def delete_org_node(self, node_id: str) -> None:
        """Units no longer belong to it, which is recorded in their history."""
        node = self._require(OrgNode, node_id, "Dimension value")
        if self.repo.list(OrgNode, parent_id=node_id):
            raise ConflictError(f"'{node.name}' has values below it; move or delete them first.")
        self._delete(OrgNode, node_id)
        self._sync_history(note=f"'{node.name}' was deleted")

    def _unique_name(self, cls: Type[Entity], name: Any, own_id: Optional[str] = None) -> None:
        low = str(name or "").strip().lower()
        if any(x.id != own_id and getattr(x, "name", "").lower() == low for x in self.repo.list(cls)):
            raise ConflictError(f"'{name}' already exists.")

    def _check_node(self, node: OrgNode, nodes: Optional[Sequence[OrgNode]] = None) -> None:
        others = {n.id: n for n in (self.repo.list(OrgNode) if nodes is None else nodes)
                  if n.dimension_id == node.dimension_id and n.id != node.id}
        name = str(node.name or "").strip().lower()
        if any(n.name.strip().lower() == name for n in others.values()):
            raise ConflictError(f"'{node.name}' already exists in this dimension.")
        current = node.parent_id
        seen: Set[str] = set()
        while current:
            if current == node.id or current in seen:
                raise ValidationError(f"'{node.name}' cannot be placed below itself.")
            if current not in others:
                raise ValidationError("The parent must be a value of the same dimension.")
            seen.add(current)
            current = others[current].parent_id

    def dimension_overview(self, dimension_id: str, residual: bool = True, dependence: str = "auto",
                           n_trials: int = MATRIX_TRIALS, seed: Optional[int] = 42) -> Dict[str, Any]:
        """
        The risk seen across the line organisation: for each value of the dimension, the
        risks of its units (own), and with everything below it (rolled up). A risk that
        several values share counts in each of them, but only once in every roll-up and in
        the total, so the values can add up to more than the total. A risk with its own place
        in the dimension counts there instead (e.g. where line and project meet); each value
        lists those risks.

        dependence: "independent" (the analytic engine, exact, risks independent), "simulated"
        (Monte Carlo once for all risks, with the correlations and the drivers' variation from
        year to year; every value's figures are read from the same simulated years, so a value
        whose risks have their bad years together shows it) or "auto" (simulated when there is
        dependence to include, else independent).
        """
        if dependence not in ("auto", "independent", "simulated"):
            raise ValidationError("dependence must be 'auto', 'independent' or 'simulated'.")
        if not 1_000 <= n_trials <= 1_000_000:
            raise ValidationError("n_trials must be between 1,000 and 1,000,000.")
        d = self._require(OrgDimension, dimension_id, "Dimension")
        nodes = {n.id: n for n in self.list_org_nodes(dimension_id)}
        units = {u.id: u for u in self.repo.list(BusinessUnit) if not u.closed_on}
        member = org.effective_nodes({u.id: (u.parent_id, u.dimension_node_ids) for u in units.values()}, set(nodes))
        stored = self.repo.list(Risk)
        risks = self.engine_risks(stored)
        specs = {rid: analytic._specs(r, residual) for rid, r in risks.items()}
        placed = {r.id: set(r.dimension_node_ids) & set(nodes) for r in stored}
        of_risk = {rid: placed[rid] or member.get(str(r.get("business_unit_id")), set()) for rid, r in risks.items()}
        names = {r.id: r.name for r in stored}
        cache: Dict[frozenset, Dict[str, Any]] = {}
        pairs = self.correlation_pairs(list(risks))
        driven = sum(1 for r in risks.values() if any(link.get("sigma") for link in r.get("drivers") or []))
        simulated = dependence == "simulated" or (dependence == "auto" and bool(pairs or driven))
        sim = None
        if simulated and risks:
            units_d = {u.id: u.to_dict() for u in units.values()}
            sim = risk_model.run_simulation(risks, units_d, n_trials=n_trials, seed=seed, residual=residual,
                                            correlations=pairs, copula=self.copula)

        def figures(ids: Iterable[str]) -> Dict[str, Any]:
            key = frozenset(ids)
            if key not in cache:
                if sim is not None:
                    years = sum((sim.risk_losses[i] for i in key if i in sim.risk_losses), np.zeros(sim.n_trials))
                    stats = {"mean": float(years.mean()),
                             **{f"p{q}": risk_model.sample_percentile(years, q) for q in (50, 80, 90, 99)}}
                else:
                    try:
                        stats = analytic.aggregate([specs[i] for i in sorted(key)]).statistics()
                    except ValueError as e:
                        raise ValidationError(str(e)) from e
                cache[key] = {"risk_count": len(key), **{f: stats[f] for f in ("mean", "p50", "p80", "p90", "p99")}}
            return dict(cache[key])

        under = org.below({n.id: n.parent_id for n in nodes.values()})
        rows = []
        for n in nodes.values():
            own = {rid for rid, mine in of_risk.items() if n.id in mine}
            rolled = {rid for rid, mine in of_risk.items() if mine & under[n.id]}
            rows.append({
                "id": n.id, "name": n.name, "code": n.code, "parent_id": n.parent_id, "owner_id": n.owner_id,
                "description": n.description, "own": figures(own), "rolled_up": figures(rolled),
                "units": [{"id": u.id, "number": u.number, "name": u.name,
                           "inherited": n.id not in u.dimension_node_ids}
                          for u in sorted(units.values(), key=lambda u: u.name) if n.id in member[u.id]],
                "placed_risks": sorted(({"id": rid, "name": names[rid]} for rid, mine in placed.items()
                                        if n.id in mine), key=lambda r: r["name"].lower()),
            })
        return {
            "id": d.id, "name": d.name, "description": d.description, "residual": residual, "nodes": rows,
            "total": figures(of_risk), "unassigned": figures(r for r, mine in of_risk.items() if not mine),
            "shared_risks": sum(1 for mine in of_risk.values() if len(mine) > 1),
            "placed_risks": sum(1 for mine in placed.values() if mine),
            "unassigned_units": [{"id": u.id, "number": u.number, "name": u.name}
                                 for u in sorted(units.values(), key=lambda u: u.name) if not member[u.id]],
            "dependence": {"simulated": sim is not None, "correlations": len(pairs), "driven_risks": driven,
                           "n_trials": sim.n_trials if sim is not None else None,
                           "seed": seed if sim is not None else None},
            "note": (f"Simulated {sim.n_trials:,} years with the correlations ({len(pairs)}) and the drivers' "
                     f"variation ({driven} risks): every value's figures come from the same years, so risks that "
                     "have their bad years together count so. The percentiles have sampling error; the expected "
                     "loss is exact in the independent view." if sim is not None else
                     "From the analytic engine: the risks are treated as independent"
                     + (" (there are no correlations or varying drivers)." if not (pairs or driven) else
                        "; with dependence='simulated' the correlations and drivers count.")),
        }


ORGANISATION_WRITE_METHODS = (
    "register_organisation", "close_business_unit", "reopen_business_unit", "reorganise", "create_org_dimension",
    "update_org_dimension", "delete_org_dimension", "create_org_node", "update_org_node", "delete_org_node")
