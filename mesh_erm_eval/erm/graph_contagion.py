"""
What depends on what: which points much passes through, what can stop a unit or a risk alone or two together, and how
far a finding, an expired declaration or a broken service level can reach.

A link says that one item failing touches another. Links with the same `one_of` into an item are alternatives: the item
is touched only when all of them fail. Whether a failure is passed on is a chance a person states on the link. Where
none is stated the link always passes it on, so the result is the furthest it can reach and says so. None of this
enters the loss figures: nothing here has been measured.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import numpy as np

from riskmesh.domain.network import betweenness

from ..contracts import Dataset, key

TARGETS = ("risk", "unit", "service", "contract")     # what someone would want protected
DERIVED = ("carve_out", "cuec")                       # made from the declarations, one a declaration
PAIRS_UP_TO, TRIPLES_UP_TO = 150, 40                  # items that can reach a target, for the search of sets
TRIALS = 10_000


@dataclass
class Edge:
    a: int
    b: int
    one_of: Optional[str]
    chance: Optional[float]


@dataclass
class Graph:
    names: List[str] = field(default_factory=list)
    kinds: List[str] = field(default_factory=list)
    at: Dict[str, int] = field(default_factory=dict)
    edges: List[Edge] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def add(self, name: str, kind: str = "other") -> int:
        k = key(name)
        if k not in self.at:
            self.at[k] = len(self.names)
            self.names.append(name)
            self.kinds.append(kind)
        i = self.at[k]
        if kind != "other" and self.kinds[i] != kind:
            if self.kinds[i] != "other":
                self.notes.append(f"{self.names[i]} is given both as {self.kinds[i]} and as {kind}: read as {self.kinds[i]}")
            else:
                self.kinds[i] = kind
        return i

    def link(self, a: int, b: int, one_of: Optional[str] = None, chance: Optional[float] = None) -> None:
        self.edges.append(Edge(a, b, key(one_of) if one_of else None, chance))

    def behind(self, name: str) -> Set[int]:
        """Everything that can reach the item, itself included."""
        if key(name) not in self.at:
            return set()
        back: Dict[int, List[int]] = defaultdict(list)
        for e in self.edges:
            back[e.b].append(e.a)
        seen, left = {self.at[key(name)]}, [self.at[key(name)]]
        while left:
            for a in back[left.pop()]:
                if a not in seen:
                    seen.add(a)
                    left.append(a)
        return seen

    def spread(self, start: np.ndarray, passes: Optional[np.ndarray] = None) -> np.ndarray:
        """
        start: (trials, items) that fail by themselves. passes: (trials, links) that pass a failure on (None: all).
        Which items are touched in the end; loops are followed until nothing more is.
        """
        state = start.copy()
        groups: Dict[Tuple[int, Optional[str]], List[int]] = defaultdict(list)
        single: List[int] = []
        for n, e in enumerate(self.edges):
            if e.one_of is None:
                single.append(n)
            else:
                groups[e.b, e.one_of].append(n)
        for _ in range(len(self.names) + 1):
            before = int(state.sum())
            for n in single:
                e = self.edges[n]
                state[:, e.b] |= state[:, e.a] if passes is None else state[:, e.a] & passes[:, n]
            for (b, _), members in groups.items():
                hit = np.ones(len(state), dtype=bool)
                for n in members:
                    hit &= state[:, self.edges[n].a] if passes is None else state[:, self.edges[n].a] & passes[:, n]
                state[:, b] |= hit
            if int(state.sum()) == before:
                break
        return state


def build(data: Dataset) -> Graph:
    """Risks, units and links as given; each carve-out and each customer control not followed up is an item of its own."""
    g = Graph()
    for r in data.records["risks"]:
        g.add(r.id, "risk")
    for x in data.records["links"]:
        g.link(g.add(x.from_id, x.from_kind), g.add(x.to_id, x.to_kind), x.one_of, x.chance)
    for r in data.records["risks"]:
        if r.unit:
            g.link(g.add(r.id, "risk"), g.add(r.unit, "unit"))
    for n, a in enumerate(data.records["attestations"], 1):
        supplier = g.add(a.supplier, "other")
        what = a.title or f"declaration {n}"
        if a.carve_outs:
            g.link(g.add(f"Left out of {what}, {a.supplier}", "carve_out"), supplier)
        if a.cuecs and not a.cuecs_followed_up:
            g.link(g.add(f"Our own controls in {what}, {a.supplier}", "cuec"), supplier)
    for f in data.records["findings"]:
        if key(f.subject) not in g.at:
            g.add(f.subject)
            g.notes.append(f"{f.subject} has the finding {f.id}, but is linked to nothing: it is not known what it touches")
    g.notes = list(dict.fromkeys(g.notes))
    return g


def triggers(data: Dataset, g: Graph) -> Dict[int, List[str]]:
    """The items that have failed or are not proven today, and why."""
    out: Dict[int, List[str]] = defaultdict(list)
    for f in data.records["findings"]:
        if f.state == "OPEN" and key(f.subject) in g.at:
            out[g.at[key(f.subject)]].append(("service level broken" if f.kind == "SLA_BREACH" else
                                              f"open finding ({f.severity.lower()})") + f": {f.id}")
    for a in data.records["attestations"]:
        if a.valid_until and a.valid_until < data.as_of and key(a.supplier) in g.at:
            out[g.at[key(a.supplier)]].append(f"{a.title or 'declaration'} ran out {a.valid_until}")
    return dict(out)


def _targets(g: Graph) -> List[int]:
    found = [i for i, k in enumerate(g.kinds) if k in TARGETS]
    if found:
        return found
    out = {e.a for e in g.edges}
    return [i for i in {e.b for e in g.edges} if i not in out]     # nothing depends on them: the ends


def cut_sets(g: Graph, target: int) -> Dict[str, Any]:
    """
    The smallest sets of items that touch the target when they fail and every link passes it on: one alone (a single
    point of failure), two or three together. A set with a smaller one inside is left out.
    """
    near = sorted(g.behind(g.names[target]) - {target})
    # a declaration's gaps are why a supplier can fail, not items that can be made redundant
    near = [i for i in near if g.kinds[i] not in DERIVED]
    found: List[Tuple[int, ...]] = []
    searched = 3 if len(near) <= TRIPLES_UP_TO else 2 if len(near) <= PAIRS_UP_TO else 1
    for size in range(1, searched + 1):
        sets = [s for s in combinations(near, size) if not any(set(f) <= set(s) for f in found)]
        for at in range(0, len(sets), 2000):
            part = sets[at:at + 2000]
            start = np.zeros((len(part), len(g.names)), dtype=bool)
            for n, s in enumerate(part):
                start[n, list(s)] = True
            hit = g.spread(start)[:, target]
            found += [s for s, h in zip(part, hit) if h]
    return {"single": [g.names[s[0]] for s in found if len(s) == 1],
            "together": [[g.names[i] for i in s] for s in found if len(s) > 1], "searched_up_to": searched,
            "fewest": min((len(s) for s in found), default=None)}


def criticality(g: Graph) -> List[Dict[str, Any]]:
    """Per item: how many targets it can touch alone, and how much of what goes on passes through it."""
    links: Dict[str, List[str]] = defaultdict(list)
    for e in g.edges:
        links[str(e.a)].append(str(e.b))
    into = {e.b for e in g.edges}
    targets = _targets(g)
    through = betweenness(links, [str(e.a) for e in g.edges if e.a not in into], [str(t) for t in targets])
    alone = g.spread(np.eye(len(g.names), dtype=bool)) if g.names else np.zeros((0, 0), dtype=bool)
    rows = [{"name": g.names[i], "kind": g.kinds[i], "touches": [g.names[t] for t in targets if alone[i, t] and t != i],
             "through": through.get(str(i), 0.0)} for i in range(len(g.names)) if g.kinds[i] not in DERIVED]
    return sorted(rows, key=lambda r: (-len(r["touches"]), -float(r["through"]), str(r["name"])))


def cascade(g: Graph, start: Iterable[int], seed: int, trials: int = TRIALS) -> Dict[str, Any]:
    """
    How far failures at `start` reach. `furthest`: every link passes on. `chances`: how often each item is touched when
    the links pass on with the chances stated; None unless every link the failure can use has one.
    """
    start = sorted(set(start))
    first = np.zeros((1, len(g.names)), dtype=bool)
    first[0, start] = True
    reached = g.spread(first)[0]
    # a link into a group matters also when its other members were never reached
    used = [n for n, e in enumerate(g.edges) if reached[e.a]]
    unstated = [n for n in used if g.edges[n].chance is None]
    out: Dict[str, Any] = {
        "start": [g.names[i] for i in start],
        "furthest": [{"name": g.names[i], "kind": g.kinds[i]} for i in np.flatnonzero(reached) if i not in start],
        "links_without_a_chance": [f"{g.names[g.edges[n].a]} -> {g.names[g.edges[n].b]}" for n in unstated],
        "chances": None, "touched": None}
    if start and used and not unstated:
        rng = np.random.default_rng(seed)
        chance = np.array([e.chance if e.chance is not None else 0.0 for e in g.edges])
        passes = rng.random((trials, len(g.edges))) < chance
        state = g.spread(np.repeat(first, trials, axis=0), passes)
        share = state.mean(axis=0)
        number = state.sum(axis=1) - len(start)
        out["chances"] = {g.names[i]: float(share[i]) for i in np.flatnonzero(reached) if i not in start}
        out["touched"] = {"mean": float(number.mean()), "p95": float(np.percentile(number, 95, method="inverted_cdf")),
                          "none": float((number == 0).mean())}
        out["trials"], out["seed"] = trials, seed
    return out


def analyse(data: Dataset, seed: int = 42) -> Dict[str, Any]:
    g = build(data)
    why = triggers(data, g)
    targets = _targets(g)
    return {
        "items": len(g.names), "links": len(g.edges), "notes": g.notes,
        "criticality": criticality(g),
        "single_points": [{"target": g.names[t], "kind": g.kinds[t], **cut_sets(g, t)} for t in targets],
        "triggers": [{"name": g.names[i], "kind": g.kinds[i], "why": w} for i, w in sorted(why.items())],
        "cascade": cascade(g, why, seed) if why else None,
    }
