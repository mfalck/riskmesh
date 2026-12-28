"""
Betweenness (Brandes 2001) in a network of what depends on what: how large a part of the shortest ways from a source
to an end goes through each point in between. High where much passes through one place, also when that place has few
links of its own.
"""

from collections import deque
from typing import Dict, Iterable, List, Mapping, Set


def betweenness(links: Mapping[str, Iterable[str]], sources: Iterable[str], ends: Iterable[str]) -> Dict[str, float]:
    """Per point the share (0 to 1) of the connected pairs (source, end) whose shortest ways pass through it."""
    goal: Set[str] = set(ends)
    score: Dict[str, float] = {}
    pairs = 0
    for start in sorted(set(sources)):
        distance = {start: 0}
        ways = {start: 1.0}
        before: Dict[str, List[str]] = {start: []}
        seen: List[str] = []
        queue = deque([start])
        while queue:
            at = queue.popleft()
            seen.append(at)
            for other in sorted(set(links.get(at, ()))):
                if other not in distance:
                    distance[other] = distance[at] + 1
                    ways[other], before[other] = 0.0, []
                    queue.append(other)
                if distance[other] == distance[at] + 1:
                    ways[other] += ways[at]
                    before[other].append(at)
        part = dict.fromkeys(seen, 0.0)
        for at in reversed(seen):
            own = 1.0 if at in goal and at != start else 0.0
            pairs += int(own)
            for prior in before[at]:
                part[prior] += ways[prior] / ways[at] * (own + part[at])
            if at != start:
                score[at] = score.get(at, 0.0) + part[at]
    return {i: s / pairs for i, s in score.items()} if pairs else {}
