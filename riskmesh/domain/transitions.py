"""
Transition matrices: how the risks moved between the levels of the 5x5 heat map from one closed
period to the next.

A risk's level is its score (likelihood x impact, 1-25) in the cut-offs of a 5x5 heat map
(risk_model.severity_level). Each risk that is in both periods is one move, from its level in the
first to its level in the second; risks only in the second are "new", risks only in the first
"removed". Over a series of periods the moves of every consecutive pair are added up.

Estimates that never change can mean they were not reviewed: `unchanged_throughout` lists the
risks whose scores and expected losses (before and after controls) were the same in every closed
period they were in (at least two).
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .risk_model import severity_level

LEVELS = ("Very Low", "Low", "Medium", "High", "Very High")
NEW, REMOVED = "new", "removed"


def level(score: Optional[float]) -> Optional[str]:
    return None if score is None else severity_level(int(round(score)))


def direction(a: Optional[str], b: Optional[str]) -> str:
    if a is None or b is None:
        return NEW if a is None else REMOVED
    i, j = LEVELS.index(a), LEVELS.index(b)
    return "worse" if j > i else "better" if j < i else "same"


def _estimate(r: Dict[str, Any]) -> Tuple[Any, ...]:
    return tuple(r.get(k) for k in ("likelihood", "impact", "eal_inherent", "eal_residual"))


def moves(first: Dict[str, Dict[str, Any]], second: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    first, second: risk id -> {"name", "likelihood", "impact", "score", "eal_inherent",
    "eal_residual"} in two periods. Risks without a score in a period count as not in it. The
    estimate is the same when the scores and both expected losses are.
    """
    a = {rid: r for rid, r in first.items() if r.get("score") is not None}
    b = {rid: r for rid, r in second.items() if r.get("score") is not None}
    out = []
    for rid in sorted(a.keys() | b.keys(), key=lambda r: ((b.get(r) or a.get(r) or {}).get("name") or r)):
        x, y = a.get(rid), b.get(rid)
        la, lb = level(x["score"]) if x else None, level(y["score"]) if y else None
        out.append({"id": rid, "name": (y or x or {}).get("name"), "from": la, "to": lb,
                    "direction": direction(la, lb),
                    "same_estimate": bool(x and y and _estimate(x) == _estimate(y))})
    return out


def matrix(all_moves: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts: rows are the levels in the earlier period (and "new"), columns the later (and "removed")."""
    rows = [*LEVELS, NEW]
    columns = [*LEVELS, REMOVED]
    counts = {r: dict.fromkeys(columns, 0) for r in rows}
    for m in all_moves:
        counts[m["from"] or NEW][m["to"] or REMOVED] += 1
    both = [m for m in all_moves if m["from"] and m["to"]]
    summary = {"moves": len(both), "same": sum(1 for m in both if m["direction"] == "same"),
               "worse": sum(1 for m in both if m["direction"] == "worse"),
               "better": sum(1 for m in both if m["direction"] == "better"),
               "same_estimate": sum(1 for m in both if m["same_estimate"]),
               NEW: sum(1 for m in all_moves if m["direction"] == NEW),
               REMOVED: sum(1 for m in all_moves if m["direction"] == REMOVED)}
    return {"rows": rows, "columns": columns, "counts": counts, "summary": summary}


def unchanged_throughout(pairs: Sequence[Tuple[str, str, List[Dict[str, Any]]]]) -> List[Dict[str, Any]]:
    """Risks in at least two periods whose likelihood and impact never changed between them."""
    seen: Dict[str, Dict[str, Any]] = {}
    for _a, _b, pair_moves in pairs:
        for m in pair_moves:
            if not (m["from"] and m["to"]):
                continue
            s = seen.setdefault(m["id"], {"id": m["id"], "name": m["name"], "level": m["to"], "pairs": 0,
                                         "changed": False})
            s["pairs"] += 1
            s["changed"] = s["changed"] or not m["same_estimate"]
            s["name"], s["level"] = m["name"], m["to"]
    return [{"id": s["id"], "name": s["name"], "level": s["level"], "periods": s["pairs"] + 1}
            for s in sorted(seen.values(), key=lambda s: s["name"] or s["id"]) if not s["changed"]]
