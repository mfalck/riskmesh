"""
The value of information: which estimate is worth improving because it could change a decision.

The decisions are the planned controls, each on its own: is it worth its cost? A control saves, a year,

    the sum over its risks of  frequency x loss per event x the share of it the control removes

and costs what it costs. Each estimate in that is uncertain. Frequency and loss have the factors of
domain/uncertainty.py: the true value is, with 90% probability, between the estimate divided by k and times k, and
the errors are partly shared by all estimates and by those of the same basis. A control's effect has one error: its
odds are, with 90% probability, between the estimate's divided by and times a factor (2: a stated effect of 50% lies
between 33% and 67%, one of 80% between 67% and 89%), so an effect always stays between 0 and 100%.

Without knowing more, the best choice is the one with the best net benefit on average over all of that. If one
estimate were known, the choice could follow it. The value of knowing it is how much better the net benefit then is
on average:

    E[ max(net benefit given the estimate, 0) ] - max( E[net benefit], 0 )

It is 0 when no value the estimate could have would change the choice, however uncertain it is. That is what sets it
apart from the sensitivity, which says what moves the figures. It is the most a study can be worth, since no study
gives the exact truth. `worth_improving` is what a study is worth that leaves a stated part of the uncertainty (half:
a factor of 2 becomes 1.4, one of 3 becomes 1.7): the same calculation, with a signal that only follows the truth
that far.

The average of a lognormal factor is a closed formula, also given another error it goes together with, so a single
estimate needs no simulation: only a sum over the values it can have. The value of knowing everything at once, and
the chance that today's choice is the wrong one, are worked out over many draws with a seed.
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats as sps

from .uncertainty import COMMON, SHARED, Z90, basis_of

EFFECT_FACTOR = 2.0    # how uncertain a control's stated effect is: its odds divided by and times this (a convention)
REMAINING = 0.5        # the part of an estimate's uncertainty that a study is thought to leave (a convention)
DRAWS = 20_000         # for the value of knowing everything
_Z = np.linspace(-8.0, 8.0, 1601)
_W = sps.norm.pdf(_Z) / sps.norm.pdf(_Z).sum()
_U = np.linspace(-6.0, 6.0, 121)
_WU = sps.norm.pdf(_U) / sps.norm.pdf(_U).sum()


def _factor_given(sigma: float, along: float, cap: float = math.inf) -> np.ndarray:
    """
    The average of min(factor, cap) at each value in _Z of a signal that goes together with the factor's error as
    much as `along` (its correlation; 1: the error itself).
    """
    mu, s = sigma * along * _Z, sigma * math.sqrt(max(1.0 - along * along, 0.0))
    if s < 1e-9:
        return np.minimum(np.exp(mu), cap)
    mean = np.exp(mu + s * s / 2)
    if math.isinf(cap):
        return mean
    c = math.log(cap)
    return mean * sps.norm.cdf((c - mu - s * s) / s) + cap * sps.norm.sf((c - mu) / s)


def _effect_at(effect: float, z: np.ndarray, sigma: float) -> np.ndarray:
    """The effect when its error is z: its odds times exp(sigma z)."""
    if effect <= 0 or effect >= 1:
        return np.full_like(z, min(max(effect, 0.0), 1.0))
    return 1.0 / (1.0 + (1.0 - effect) / effect * np.exp(-sigma * z))


def _effect_given(effect: float, sigma: float, along: float) -> np.ndarray:
    rest = math.sqrt(max(1.0 - along * along, 0.0))
    if rest < 1e-9:
        return _effect_at(effect, _Z, sigma)
    return _WU @ _effect_at(effect, along * _Z[None, :] + rest * _U[:, None], sigma)


def _sigma(factor: float) -> float:
    return math.log(factor) / Z90


def value(controls: Sequence[Dict[str, Any]], risks: Dict[str, Dict[str, Any]],
          uncertainty: Dict[str, Dict[str, Any]], effect_factor: float = EFFECT_FACTOR, remaining: float = REMAINING,
          common: float = COMMON, shared: float = SHARED, seed: int = 42) -> Dict[str, Any]:
    """
    controls: {"id", "name", "cost" (a year), "lifetime_years", "savings": {risk id: (what it saves a year, the
    risk's expected loss without it)}}. risks: {"name", "estimate_basis", "cap": the most its frequency can be
    multiplied by (a probability cannot pass 1), or None}. uncertainty: per risk, the output of
    uncertainty.factors. Amounts are a year; `once` is over the controls' lifetimes, not discounted.
    """
    if not 1.0 < effect_factor <= 100:
        raise ValueError("The uncertainty of the effects must be a factor above 1 and at most 100.")
    if not 0 <= remaining < 1:
        raise ValueError("The part of the uncertainty a study leaves must be from 0 and below 1.")
    if not (0 <= common <= 1 and 0 <= shared <= 1 and common + shared <= 1):
        raise ValueError("The common and shared parts of the errors must be from 0 to 1, and at most 1 together.")
    effect_sigma = _sigma(effect_factor)
    strength = math.sqrt(1.0 - remaining ** 2)   # how closely such a study follows the truth, as a correlation
    sig = {rid: (_sigma(uncertainty[rid]["frequency"]), _sigma(uncertainty[rid]["loss"])) for rid in risks}
    cap = {rid: float(r["cap"]) if r.get("cap") else math.inf for rid, r in risks.items()}
    basis = {rid: basis_of(r) for rid, r in risks.items()}

    def along(a: str, b: str) -> float:
        """How the errors of two risks' estimates go together."""
        return 1.0 if a == b else common + (shared if basis[a] is not None and basis[a] == basis[b] else 0.0)

    def net(c: Dict[str, Any], what: Optional[str], rid: Optional[str], strength: float) -> np.ndarray:
        """The average net benefit at each value of a signal about one estimate (none: strength 0)."""
        total = np.full_like(_Z, -float(c["cost"]))
        for r, (saving, without) in c["savings"].items():
            rho = strength * along(rid, r) if rid is not None else 0.0
            f = _factor_given(sig[r][0], rho if what == "frequency" else 0.0, cap[r])
            k = _factor_given(sig[r][1], rho if what == "loss" else 0.0)
            e = saving / without if without > 0 else 0.0
            removes = _effect_given(e, effect_sigma, strength if what == "effect" else 0.0)
            total += without * f * k * removes
        return total

    def worth(x: np.ndarray) -> float:
        return max(float(_W @ np.maximum(x, 0.0)) - max(float(_W @ x), 0.0), 0.0)

    rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
    decisions: List[Dict[str, Any]] = []
    for c in controls:
        life = float(c.get("lifetime_years") or 1.0)
        at_estimates = sum(s for s, _ in c["savings"].values()) - float(c["cost"])
        average = float(_W @ net(c, None, None, 0.0))
        inputs = [(what, rid) for rid in c["savings"] for what in ("frequency", "loss")] + [("effect", c["id"])]
        largest = 0.0
        for what, key in inputs:
            rid = None if what == "effect" else key
            factor = effect_factor if rid is None else float(uncertainty[rid][what])
            known = net(c, what, rid, 1.0)
            gain = worth(known)
            largest = max(largest, gain)
            study = min(worth(net(c, what, rid, strength)), gain) if gain > 0 else 0.0
            turn = None
            above = np.nonzero((known[:-1] < 0) != (known[1:] < 0))[0]
            if len(above):   # the net benefit rises with every estimate, so there is one place at most
                i = int(above[0])
                z = _Z[i] - known[i] * (_Z[i + 1] - _Z[i]) / (known[i + 1] - known[i])
                turn = math.exp(_sigma(factor) * float(z))   # times the estimate, or times the odds of the effect
            row = rows.setdefault((what, key), {
                "what": what, "id": key, "name": c["name"] if rid is None else risks[rid]["name"], "factor": factor,
                "factor_from": "assumed for every control" if rid is None else uncertainty[rid][f"{what}_from"],
                "worth_knowing": 0.0, "worth_improving": 0.0, "once": 0.0, "controls": []})
            row["worth_knowing"] += gain
            row["worth_improving"] += study
            row["once"] += study * life
            row["controls"].append({"id": c["id"], "name": c["name"], "worth_knowing": gain, "worth_improving": study,
                                    "turns_at": turn})
        everything, wrong = _all_known(c, sig, cap, basis, effect_sigma, common, shared, average, seed)
        decisions.append({"id": c["id"], "name": c["name"], "annualised_cost": float(c["cost"]), "lifetime_years": life,
                          "net_at_estimates": at_estimates, "net_on_average": average,
                          "choice": "FUND" if average > 0 else "LEAVE_OUT",
                          "choice_at_estimates": "FUND" if at_estimates > 0 else "LEAVE_OUT",
                          "chance_wrong": wrong, "worth_knowing": max(everything, largest)})
    estimates = sorted(rows.values(), key=lambda r: (-r["worth_improving"], -r["worth_knowing"], r["name"], r["what"]))
    for r in estimates:
        r["controls"].sort(key=lambda x: (-x["worth_knowing"], x["name"]))
    decisions.sort(key=lambda d: (-d["worth_knowing"], d["name"]))
    return {"decisions": decisions, "estimates": estimates, "effect_factor": effect_factor, "remaining": remaining,
            "errors": {"common": common, "shared": shared}, "seed": seed}


def _all_known(c: Dict[str, Any], sig: Dict[str, Tuple[float, float]], cap: Dict[str, float],
               basis: Dict[str, Optional[str]], effect_sigma: float, common: float, shared: float, average: float,
               seed: int) -> Tuple[float, float]:
    """What knowing every estimate is worth for one control, and the chance that the choice on average is wrong."""
    order = sorted(c["savings"])
    if not order:
        return 0.0, 0.0
    bases = sorted({b for r in order if (b := basis[r]) is not None})
    one = 1 + len(bases) + len(order)   # the errors of the frequencies, and as many of the losses
    rng = np.random.default_rng(seed)   # Latin hypercube: every error has one draw in each of equally likely slices
    slices = rng.permuted(np.tile(np.arange(DRAWS), (2 * one + 1, 1)), axis=1)
    z = sps.norm.ppf((slices + rng.random(slices.shape)) / DRAWS).T
    total = np.full(len(z), -float(c["cost"]))
    for i, r in enumerate(order):
        b = basis[r]

        own = math.sqrt(max(1.0 - common - (shared if b is not None else 0.0), 0.0))
        f_error, k_error = (
            math.sqrt(common) * z[:, start] + own * z[:, start + 1 + len(bases) + i]
            + (math.sqrt(shared) * z[:, start + 1 + bases.index(b)] if b is not None else 0.0)
            for start in (0, one))
        saving, without = c["savings"][r]
        f = np.minimum(np.exp(sig[r][0] * f_error), cap[r])
        k = np.exp(sig[r][1] * k_error)
        total += without * f * k * _effect_at(saving / without if without > 0 else 0.0, z[:, -1], effect_sigma)
    gain = float(np.maximum(total, 0.0).mean()) - max(float(total.mean()), 0.0)
    wrong = float((total < 0).mean() if average > 0 else (total > 0).mean())
    return max(gain, 0.0), wrong


def moved_effect(effect: float, times_odds: float) -> float:
    """The effect whose odds are those of `effect` times `times_odds`."""
    return float(_effect_at(effect, np.array([math.log(times_odds)]), 1.0)[0]) if times_odds > 0 else 0.0
