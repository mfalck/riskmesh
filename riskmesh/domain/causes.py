"""
A Bayesian network of the common causes: the drivers above, the risks below. What is seen at one risk says something
about the causes behind it, and so about the other risks they drive.

The model is the one the simulation uses (drivers.py, risk_model.driver_multipliers): each driver has a good or bad year
(a normal draw), which multiplies how often its risks happen and what they cost, 1 on average. Given the drivers, the
risks are independent. The drivers of a connected group are summed over a grid of equally likely values; a group of more
than GRID_DRIVERS is drawn at random instead, with a seed.
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.stats import norm

Z90 = 1.2815515655446004
CELLS = {1: 400, 2: 100, 3: 40, 4: 10}     # per driver; 10 divides them all, so the 1-in-10 bad year is an edge
GRID_DRIVERS = max(CELLS)
DRAWS = 100_000
SEEN = ("HAPPENED", "NOT_HAPPENED")
YEARS = ("BAD", "GOOD")                    # among the worst tenth, or not
FEW = 200                                  # draws left that fit what was seen


def _points(k: int, seed: int) -> np.ndarray:
    """(points, k): equally likely values of k independent standard normals."""
    if k > GRID_DRIVERS:
        return np.random.default_rng(seed).standard_normal((DRAWS, k))
    n = CELLS[k]
    edges = norm.ppf(np.linspace(0, 1, n + 1))
    middle = -np.diff(norm.pdf(edges)) * n      # the mean of each cell
    return np.stack(np.meshgrid(*[middle] * k, indexing="ij"), axis=-1).reshape(-1, k)


def none_in_a_year(frequency: Dict[str, Any], factor: np.ndarray) -> np.ndarray:
    """The chance that a risk does not happen in a year whose frequency is multiplied by `factor`."""
    if frequency["type"] == "bernoulli":
        return np.asarray(1 - np.minimum(float(frequency["p"]) * factor, 1.0))
    rate = float(frequency["rate"]) * factor
    if frequency["type"] == "negbin":
        shape = float(frequency["shape"])
        return np.asarray((shape / (shape + rate)) ** shape)
    return np.asarray(np.exp(-rate))


def _groups(risks: Dict[str, Dict[str, Any]]) -> List[Tuple[List[str], List[str]]]:
    """(drivers, risks) of each connected part; a risk without a driver that varies is on its own."""
    of: Dict[str, int] = {}
    groups: Dict[int, Tuple[set, set]] = {}
    for n, rid in enumerate(sorted(risks)):
        drivers = {link["id"] for link in risks[rid]["links"]}
        joined = {of[d] for d in drivers if d in of}
        group: Tuple[set, set] = (set(drivers), {rid})
        for j in joined:
            old = groups.pop(j)
            group[0].update(old[0])
            group[1].update(old[1])
        groups[n] = group
        of.update(dict.fromkeys(group[0], n))
    return [(sorted(d), sorted(r)) for d, r in groups.values()]


def _count(p: np.ndarray, w: np.ndarray, most: int) -> np.ndarray:
    """The chances of 0, 1, ... most (or more) of the risks happening in the same year. p: (risks, points)."""
    out = np.zeros((most + 1, p.shape[1]))
    out[0] = 1
    for row in p:
        moved = out * row
        out *= 1 - row
        out[1:] += moved[:-1]
        out[-1] += moved[-1]
    return np.asarray(out @ w)


def _join(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    most = len(a) - 1
    full = np.convolve(a, b)
    return np.append(full[:most], full[most:].sum())


def analyse(risks: Dict[str, Dict[str, Any]], seen: Optional[Dict[str, str]] = None,
            years: Optional[Dict[str, str]] = None, seed: int = 42, together: Sequence[int] = (2, 3)) -> Dict[str, Any]:
    """
    risks: id -> {"frequency", "mean" (expected loss a year), "links": [{"id", "sigma", "f", "i"}]}. seen: risk id ->
    HAPPENED or NOT_HAPPENED this year; years: driver id -> BAD (among the worst tenth) or GOOD. Per risk the chance in
    a year and the expected loss, before and given what was seen; per driver the chance of a bad year.
    """
    seen, years = seen or {}, years or {}
    known = {link["id"] for r in risks.values() for link in r["links"]}
    for what, ids, allowed, there in (("risk", seen, SEEN, set(risks)), ("driver", years, YEARS, known)):
        for key, value in ids.items():
            if key not in there:
                raise ValueError(f"unknown {what} {key}")
            if value not in allowed:
                raise ValueError(f"what was seen at a {what} must be {' or '.join(allowed)}")
    most = max(together)
    out_risks: List[Dict[str, Any]] = []
    out_drivers: List[Dict[str, Any]] = []
    zero = np.append(1.0, np.zeros(most))
    counts, alone = zero, zero
    likely, sampled, thin = 1.0, False, False
    for drivers, members in _groups(risks):
        z = _points(len(drivers), seed) if drivers else np.zeros((1, 0))
        sampled |= len(drivers) > GRID_DRIVERS
        w = np.full(len(z), 1 / len(z))
        place = {d: i for i, d in enumerate(drivers)}
        happens, cost = [], []
        for rid in members:
            f, i = np.zeros(len(z)), np.zeros(len(z))
            for link in risks[rid]["links"]:
                f += link["f"] * link["sigma"] * z[:, place[link["id"]]]
                i += link["i"] * link["sigma"] * z[:, place[link["id"]]]
            often = np.exp(f)
            often /= often.mean()                  # 1 on average, also on the grid
            both = np.exp(f + i)
            happens.append(1 - none_in_a_year(risks[rid]["frequency"], often))
            cost.append(both / both.mean())
        p = np.stack(happens)
        g = w.copy()
        for rid, row in zip(members, p):
            if rid in seen:
                g *= row if seen[rid] == "HAPPENED" else 1 - row
        for d in drivers:
            if d in years:
                bad = z[:, place[d]] > Z90
                g *= bad if years[d] == "BAD" else ~bad
        chance = float(g.sum())
        if not chance > 0:
            raise ValueError("what was seen cannot happen with these estimates")
        likely *= chance
        g /= chance
        thin |= len(drivers) > GRID_DRIVERS and 1 / float((g ** 2).sum()) < FEW
        before, after = p @ w, p @ g
        for n, rid in enumerate(members):
            fixed = seen.get(rid)
            out_risks.append({
                "id": rid, "seen": fixed, "drivers": [link["id"] for link in risks[rid]["links"]],
                "before": float(before[n]), "after": None if fixed else float(after[n]),
                "loss_before": float(risks[rid]["mean"]),
                "loss_after": None if fixed else float(risks[rid]["mean"] * (cost[n] @ g))})
        for d in drivers:
            bad = z[:, place[d]] > Z90
            out_drivers.append({"id": d, "seen": years.get(d), "before": float(bad @ w), "after": float(bad @ g)})
        counts = _join(counts, _count(p, w, most))
        alone = _join(alone, _count(before[:, None], np.ones(1), most))
    return {"risks": out_risks, "drivers": out_drivers, "chance_of_what_was_seen": likely if seen or years else None,
            "together": [{"risks": k, "chance": float(counts[k:].sum()), "independent": float(alone[k:].sum())}
                         for k in together if k <= len(risks)],
            "sampled": sampled, "thin": thin}
