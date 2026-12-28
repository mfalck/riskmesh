"""
The reverse stress test: which years break a limit, and what would it take to break it more often than is accepted?

An ordinary stress test asks what an event costs. This one starts at the loss that must not happen and works back, over
simulated years: how often it is reached, which risks reach it together, and how many times larger the losses would have
to be before it is reached more often than is accepted. The figures are only as good as the estimates: a year that no
risk describes is not among them.
"""

from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

STORIES = 8          # the most common ways are listed
FEW = 50             # fewer broken years than this say little about how it happens
MOST = 1000.0        # a loss that must be this many times larger is "never" for a decision


def _factor(own: np.ndarray, others: np.ndarray, limit: float, chance: float) -> Optional[float]:
    """The smallest factor (1 or more) on `own` with which the years reach the limit in `chance` of them; None: never."""
    needed = np.full(len(own), np.inf)
    hit = own > 0
    needed[hit] = (limit - others[hit]) / own[hit]
    needed[others >= limit] = 0.0
    place = max(int(np.ceil(chance * len(own))), 1) - 1
    factor = float(np.partition(needed, place)[place])
    return None if factor > MOST else max(factor, 1.0)


def analyse(losses: Dict[str, np.ndarray], limit: float, chance: float) -> Dict[str, Any]:
    """
    losses: per risk the loss of each simulated year. `stories`: the fewest risks that together reach the limit in a
    broken year (the largest first), counted. `factor`: how many times larger all losses, or one risk's alone, must be
    before the limit is reached in `chance` of the years.
    """
    if not losses:
        raise ValueError("there are no losses")
    if not limit > 0 or not 0 < chance < 1:
        raise ValueError("the limit must be positive and the chance between 0 and 1")
    ids = sorted(losses)
    table = np.stack([losses[i] for i in ids])
    total = table.sum(axis=0)
    years = len(total)
    broken = np.flatnonzero(total >= limit)
    part = table[:, broken]
    order = np.argsort(-part, axis=0, kind="stable")
    reached = np.cumsum(np.take_along_axis(part, order, axis=0), axis=0)
    # rounding: the sum in another order can end a hair below the limit
    size = np.argmax(reached >= limit * (1 - 1e-9), axis=0) + 1
    stories: Counter[Tuple[int, ...]] = Counter(tuple(sorted(int(x) for x in order[:n, i])) for i, n in enumerate(size))
    listed: List[Dict[str, Any]] = [
        {"risk_ids": [ids[i] for i in who], "years": n, "share": n / len(broken), "chance": n / years}
        for who, n in sorted(stories.items(), key=lambda x: (-x[1], x[0]))[:STORIES]]
    sums = part.sum(axis=1)
    rows: List[Dict[str, Any]] = [
            {"id": rid, "chance_alone": float((table[i] >= limit).mean()),
             "share_of_loss": float(sums[i] / sums.sum()) if len(broken) else 0.0,
             # in how many broken years the limit would have held without it
             "decisive": float((total[broken] - part[i] < limit).mean()) if len(broken) else 0.0,
             "factor": _factor(table[i], total - table[i], limit, chance)} for i, rid in enumerate(ids)]
    rows.sort(key=lambda r: (-r["share_of_loss"], r["factor"] or MOST, r["id"]))
    p = len(broken) / years
    return {"years": years, "broken": len(broken), "chance_a_year": p, "standard_error": float(np.sqrt(p * (1 - p) / years)),
            "few": len(broken) < FEW, "stories": listed, "other_stories": len(stories) - len(listed),
            "alone": sum(n for who, n in stories.items() if len(who) == 1) / len(broken) if len(broken) else None,
            "risks": rows, "factor": _factor(total, np.zeros(years), limit, chance), "worst": float(total.max())}
