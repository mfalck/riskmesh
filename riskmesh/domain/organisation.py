"""
The organisation over time: department numbers, history, lineage and matrix roll-ups (pure parts).

Each OrgEvent holds the affected units as they were after the change. The
organisation on a date is therefore the latest state of every unit among the
events with an effective date up to and including that date.
"""

import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .models import BusinessUnit, OrgEvent

# what history follows about a unit (its number never changes)
TRACKED = ("name", "code", "parent_id", "organization_type", "closed_on", "dimension_node_ids")
PREFIX = "BU-"
_NUMBER = re.compile(r"^BU-(\d{4,9})$")

State = Dict[str, Any]


# -- numbers -------------------------------------------------------------------------------

def format_number(n: int) -> str:
    return f"{PREFIX}{n:04d}"


def number_value(number: str) -> int:
    """12 for "BU-0012"; ValueError when it is not written the way RiskMesh writes it."""
    m = _NUMBER.match(number or "")
    if not m or int(m[1]) < 1 or format_number(int(m[1])) != number:
        raise ValueError(f"{number!r} is not a department number (they look like {format_number(12)})")
    return int(m[1])


def parse_number(text: str) -> Optional[str]:
    """The number someone typed ("bu-12", "0012", "12") as it is written, or None."""
    m = re.match(r"^(?:bu-?)?0*(\d{1,9})$", text.strip(), re.I)
    return format_number(int(m[1])) if m and int(m[1]) > 0 else None


# -- states ----------------------------------------------------------------------------------

def snapshot(unit: BusinessUnit) -> State:
    out: State = {f: getattr(unit, f) for f in TRACKED}
    out["dimension_node_ids"] = sorted(unit.dimension_node_ids or [])
    out["number"] = unit.number
    return out


def ordered(events: Iterable[OrgEvent]) -> List[OrgEvent]:
    return sorted(events, key=lambda e: (e.effective_date, e.seq, e.id))


def states_on(events: Iterable[OrgEvent], day: Optional[str] = None) -> Dict[str, State]:
    """The latest state of every unit, on `day` (or now). Deleted units have "deleted": True."""
    out: Dict[str, State] = {}
    for e in ordered(events):
        if day is None or e.effective_date <= day:
            out.update(e.states)
    return out


def existing(states: Mapping[str, State], day: Optional[str] = None) -> Dict[str, State]:
    """Those that exist: not deleted, and not closed (on `day`)."""
    return {uid: s for uid, s in states.items()
            if not s.get("deleted") and not (s.get("closed_on") and (day is None or s["closed_on"] <= day))}


def changed_fields(old: Optional[State], new: State) -> Dict[str, List[Any]]:
    """{field: [before, after]}"""
    old = old or {}
    return {f: [old.get(f), new.get(f)] for f in (*TRACKED, "deleted")
            if (old.get(f) or None) != (new.get(f) or None)}


def event_type(old: Optional[State], new: State) -> str:
    """What to call the change of one unit from `old` to `new`."""
    if new.get("deleted"):
        return "DELETED"
    if old is None or old.get("deleted"):
        return "CREATED"
    changes = set(changed_fields(old, new))
    if "closed_on" in changes:
        return "CLOSED" if new.get("closed_on") else "REOPENED"
    return {frozenset({"name"}): "RENAMED", frozenset({"parent_id"}): "MOVED"}.get(frozenset(changes), "CHANGED")


def timeline_error(events: Sequence[OrgEvent], since: str) -> Optional[str]:
    """
    Checks the organisation on every date something changed from `since` on: an existing
    unit's parent exists too, and no unit is below itself. Catches changes that are fine
    today but impossible on the (earlier) date they are said to take effect.
    """
    recorded = {uid for e in events for uid in e.states}  # units from before the history are not judged
    for day in sorted({e.effective_date for e in events if e.effective_date >= since} | {since}):
        alive = existing(states_on(events, day), day)
        for uid, s in alive.items():
            parent = s.get("parent_id")
            if parent in recorded and parent not in alive:
                return f"On {day}, '{s['name']}' would be below a unit that did not exist on that date."
            seen = {uid}
            while parent in alive:
                if parent in seen:
                    return f"On {day}, '{s['name']}' would be placed below itself."
                seen.add(parent)
                parent = alive[parent].get("parent_id")
    return None


def last_change(events: Iterable[OrgEvent], unit_ids: Iterable[str]) -> Optional[str]:
    """The latest effective date on which one of the units changed."""
    ids = set(unit_ids)
    return max((e.effective_date for e in events if ids & set(e.states)), default=None)


def tree(states: Mapping[str, State]) -> List[Dict[str, Any]]:
    """Nested, sorted by name: [{id, number, name, ..., children: [...]}]"""
    nodes: Dict[str, Dict[str, Any]] = {uid: {"id": uid, **s, "children": []} for uid, s in states.items()}
    roots: List[Dict[str, Any]] = []
    for uid in sorted(nodes, key=lambda i: (nodes[i]["name"].lower(), i)):
        parent = nodes[uid].get("parent_id")
        (nodes[parent]["children"] if parent in nodes else roots).append(nodes[uid])
    return roots


# -- lineage -----------------------------------------------------------------------------------

def lineage(events: Iterable[OrgEvent], unit_id: str, forwards: bool) -> List[str]:
    """
    Every unit this one became (forwards) or came from (backwards), through all splits and
    mergers, nearest first. Follows time, so a unit that continued after a merger does not
    inherit what happened to it before.
    """
    rows = [e for e in ordered(events) if e.predecessor_ids and e.successor_ids]
    reached = {unit_id}
    found: List[str] = []
    for e in rows if forwards else reversed(rows):
        here, there = ((e.predecessor_ids, e.successor_ids) if forwards else (e.successor_ids, e.predecessor_ids))
        if reached & set(here):
            for uid in there:
                if uid not in reached:
                    reached.add(uid)
                    found.append(uid)
    return found


def current_unit(events: Sequence[OrgEvent], states: Mapping[str, State], unit_id: Optional[str]) -> Optional[str]:
    """
    Where a unit's history belongs today: the unit itself while it exists, or the single
    unit it ended up in. None when it was split between several (it cannot be decided) or
    closed without a successor.
    """
    if not unit_id:
        return None
    alive = existing(states)
    if unit_id in alive:
        return unit_id
    candidates = [u for u in lineage(events, unit_id, forwards=True) if u in alive]
    return candidates[0] if len(candidates) == 1 else None


# -- matrix ---------------------------------------------------------------------------------------

def effective_nodes(units: Mapping[str, Tuple[Optional[str], Sequence[str]]], nodes: Set[str]) -> Dict[str, Set[str]]:
    """
    The nodes (of one dimension) each unit belongs to. `units` is {id: (parent id, node ids)}.
    A unit without its own membership in the dimension has the nearest unit above's.
    """
    out: Dict[str, Set[str]] = {}
    for uid in units:
        current: Optional[str] = uid
        seen: Set[str] = set()
        own: Set[str] = set()
        while current is not None and current in units and current not in seen and not own:
            seen.add(current)
            parent, members = units[current]
            own = set(members) & nodes
            current = parent
        out[uid] = own
    return out


def below(parents: Mapping[str, Optional[str]]) -> Dict[str, Set[str]]:
    """{id: itself and everything below it} for a {id: parent id} hierarchy."""
    children: Dict[Optional[str], List[str]] = defaultdict(list)
    for nid, parent in parents.items():
        children[parent].append(nid)
    out: Dict[str, Set[str]] = {}
    for nid in parents:
        found: Set[str] = set()
        stack = [nid]
        while stack:
            current = stack.pop()
            if current not in found:
                found.add(current)
                stack.extend(children[current])
        out[nid] = found
    return out
