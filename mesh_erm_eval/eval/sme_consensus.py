"""
How far the experts agree, and one estimate from several.

The combined estimate never hides the spread: every expert's own values are kept beside it, and the simulation also
says what the figures would be if the lowest or the highest expert were right.

Frequencies and losses are compared as ratios (on the logarithm), scores as they are. Weights from calibration
questions (Cooke's method, RiskMesh's own) are used only when they foretell the answers better than equal weights do on
questions left out; otherwise the weights are equal and the reason is given.
"""

import math
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from riskmesh.domain import cooke

from ..contracts import Attestation, CalibrationAnswer, Dataset, Finding, SmeRating, key
from ..erm.graph_contagion import Graph

METHODS = ("median", "huber", "calibrated")
HUBER = 1.345            # 95% as good as the mean when nobody is far off
OLD_AFTER = 365          # days
FAR_APART = 5.0          # highest / lowest of the experts' middle values
FAR_APART_SCORE = 2.0    # points of 1-5


def krippendorff(table: np.ndarray) -> Optional[float]:
    """
    Krippendorff's alpha with squared distances (interval data). table: (experts, risks), NaN where not rated.
    1: they agree; 0: as if drawn from one hat; None when there is nothing to compare.
    """
    x = np.asarray(table, dtype=float)
    x = x[:, (~np.isnan(x)).sum(axis=0) >= 2]
    values = x[~np.isnan(x)]
    n = len(values)
    if x.shape[1] < 2 or n < 4:
        return None
    observed = 0.0
    for column in x.T:
        v = column[~np.isnan(column)]
        observed += 2 * len(v) * float(((v - v.mean()) ** 2).sum()) / (len(v) - 1)
    expected = 2 * n * float(((values - values.mean()) ** 2).sum()) / (n - 1)
    if expected <= 1e-12 * max(1.0, float(np.abs(values).max()) ** 2) * n:
        return None                       # everyone said the same about everything: no spread to compare with
    return 1 - observed / expected


def kendall(table: np.ndarray) -> Optional[Dict[str, float]]:
    """Kendall's W, corrected for ties: whether the experts rank the risks alike. Needs all of them on all risks."""
    x = np.asarray(table, dtype=float)
    m, n = x.shape
    if m < 2 or n < 3 or np.isnan(x).any():
        return None
    ranks = np.array([stats.rankdata(row) for row in x])
    ties = sum(float((c ** 3 - c).sum()) for c in (np.unique(row, return_counts=True)[1] for row in x))
    under = float(m ** 2 * (n ** 3 - n)) - m * ties
    if under <= 0:
        return None
    totals = ranks.sum(axis=0)
    w = 12 * float(((totals - totals.mean()) ** 2).sum()) / under
    return {"w": w, "p": float(stats.chi2.sf(m * (n - 1) * w, n - 1))}


def huber(values: Any) -> float:
    """Huber's location: the mean, but what lies far out pulls no harder than what lies at its limit."""
    x = np.asarray(values, dtype=float)
    at = float(np.median(x))
    scale = float(np.median(np.abs(x - at))) * 1.4826
    if scale == 0:
        return at
    for _ in range(200):
        far: np.ndarray = np.abs(x - at) / scale
        w: np.ndarray = np.divide(HUBER, np.maximum(far, HUBER))      # 1 for all but those far out
        new = float((w * x).sum()) / float(w.sum())
        if abs(new - at) < 1e-10 * scale:
            return new
        at = new
    return at


def expert_weights(answers: Sequence[CalibrationAnswer]) -> Dict[str, Any]:
    """{"weights": {expert: weight} or None, "why": ...} from the questions with known answers."""
    experts = {key(a.expert): a.expert for a in answers}
    by = {(key(a.expert), key(a.question)): a for a in answers}
    questions = sorted({q for _, q in by if all((e, q) in by for e in experts)})
    if len(experts) < 2 or len(questions) < cooke.NEEDS:
        return {"weights": None, "why": f"it takes at least 2 experts and {cooke.NEEDS} questions that all of them "
                                        f"answered; there are {len(experts)} and {len(questions)}"}
    for q in questions:
        if len({by[e, q].answer for e in experts}) > 1:
            return {"weights": None, "why": f"the question '{by[next(iter(experts)), q].question}' has two known answers"}
    order = sorted(experts)
    first = [by[order[0], q] for q in questions]
    values = np.array([[[by[e, q].low, by[e, q].likely, by[e, q].high] for q in questions] for e in order])
    known = np.array([a.answer for a in first], dtype=float)
    try:
        # on a logarithm where all is above 0 and it spans much; RiskMesh's own way of judging such questions
        log = np.array([bool(values[:, i].min() > 0 and known[i] > 0 and values[:, i].max() > 10 * values[:, i].min())
                        for i in range(len(questions))])
        found = cooke.analyse([experts[e] for e in order], values, known, log)
    except ValueError as e:
        return {"weights": None, "why": str(e)}
    out = {"questions": len(questions), "experts": found["experts"], "score_left_out": found["score_left_out"],
           "score_even": found["score_even"]}
    if not found["score_left_out"]["score"] > found["score_even"]["score"]:
        return {"weights": None, "why": "on questions left out, the weights do no better than equal weights", **out}
    return {"weights": {e: r["weight"] for e, r in zip(order, found["experts"])}, "why": None, **out}


def combine(ratings: Sequence[SmeRating], method: str, weights: Optional[Dict[str, float]]) -> Tuple[Dict[str, Any], str]:
    """(low, likely, high) from several experts, and the method that was used. Ratios for frequencies and losses."""
    log = ratings[0].measure != "score"
    used = method

    def one(name: str) -> Optional[float]:
        some = [(key(r.expert), getattr(r, name)) for r in ratings if getattr(r, name) is not None]
        if not some:
            return None
        x = np.array([math.log(v) if log else v for _, v in some])
        if used == "median":
            at = float(np.median(x))
        elif used == "huber":
            at = huber(x)
        else:
            w = np.array([(weights or {}).get(e, 0.0) for e, _ in some]) if used == "calibrated" else np.ones(len(x))
            at = float((w * x).sum() / w.sum())
        return math.exp(at) if log else at

    if method == "calibrated" and not (weights and all(key(r.expert) in weights for r in ratings)
                                       and sum(weights[key(r.expert)] for r in ratings) > 0):
        used = "equal"
    return {f: one(f) for f in ("low", "likely", "high")}, used


def disagreement(ratings: Sequence[SmeRating]) -> Dict[str, Any]:
    """The spread of the experts' middle values, and the pairs whose ranges do not even touch."""
    x = np.array([r.likely for r in ratings], dtype=float)
    q1, q3 = (float(q) for q in np.percentile(x, (25, 75)))
    score = ratings[0].measure == "score"
    apart = float(x.max() - x.min()) if score else float(x.max() / x.min())
    ranged = [r for r in ratings if r.low is not None and r.high is not None]
    disjoint = [[a.expert, b.expert] for i, a in enumerate(ranged) for b in ranged[i + 1:]
                if (a.high or 0) < (b.low or 0) or (b.high or 0) < (a.low or 0)]
    return {"min": float(x.min()), "q1": q1, "median": float(np.median(x)), "q3": q3, "max": float(x.max()),
            "apart": apart, "apart_is": "points" if score else "times", "disjoint": disjoint,
            "far": bool(disjoint) or apart >= (FAR_APART_SCORE if score else FAR_APART)}


def agreement(ratings: Sequence[SmeRating]) -> Dict[str, Any]:
    """Over all risks of one measure."""
    experts, risks = (sorted({key(getattr(r, f)) for r in ratings}) for f in ("expert", "risk"))
    table = np.full((len(experts), len(risks)), np.nan)
    for r in ratings:
        table[experts.index(key(r.expert)), risks.index(key(r.risk))] = r.likely if r.measure == "score" else math.log(r.likely)
    return {"experts": len(experts), "risks": len(risks), "krippendorff_alpha": krippendorff(table),
            "kendall_w": kendall(table)}


def basis(data: Dataset, ratings: Sequence[SmeRating], history: Optional[Dict[str, Any]],
          near: Sequence[Attestation], spread: Sequence[Dict[str, Any]], in_quarantine: int = 0) -> Dict[str, Any]:
    """
    What the estimate rests on, in four parts that are never added up: a fresh rating does not make up for a
    declaration that leaves the backup out. Each is ok, weak or unknown; `weakest` is what to look at first.
    """
    out: Dict[str, Dict[str, str]] = {}
    days = [(data.as_of - r.rated_on).days if r.rated_on else None for r in ratings]
    if None in days:
        out["freshness"] = {"state": "unknown", "fact": "a rating has no date"}
    else:
        oldest = max(d for d in days if d is not None)
        out["freshness"] = {"state": "weak" if oldest > OLD_AFTER else "ok", "fact": f"the oldest rating is {oldest} days old"}
    flag = (history or {}).get("coverage_flag", "none")
    out["coverage"] = {"state": {"full": "ok", "gaps": "weak"}.get(flag, "unknown"),
                       "fact": {"full": "losses were reported for every month", "gaps": "months are missing from the losses",
                                "unknown": "nobody has said for which months losses were reported",
                                "none": "no losses are linked to the risk"}[flag]}
    if in_quarantine and flag != "none":
        out["coverage"] = {"state": "weak", "fact": out["coverage"]["fact"] + f"; {in_quarantine} rows with losses are in quarantine"}
    left_out = [a.supplier for a in near if a.carve_outs]
    out["carve_outs"] = ({"state": "weak", "fact": "left out of a declaration at " + ", ".join(sorted(set(left_out)))} if left_out
                         else {"state": "ok", "fact": "no declaration behind the risk leaves anything out"} if near
                         else {"state": "unknown", "fact": "no declaration is linked to the risk"})
    alone = len({key(r.expert) for r in ratings}) < 2
    out["spread"] = ({"state": "unknown", "fact": "only one expert"} if alone else
                     {"state": "weak", "fact": "the experts are far apart"} if any(s["far"] for s in spread) else
                     {"state": "ok", "fact": "the experts are not far apart"})
    order = ("weak", "unknown", "ok")
    worst = min((v["state"] for v in out.values()), key=order.index)
    return {**out, "weakest": [k for k, v in out.items() if v["state"] == worst] if worst != "ok" else []}


def near_risk(data: Dataset, g: Graph, risk: str) -> Tuple[List[Finding], List[Attestation]]:
    """The open findings and the declarations on the risk itself or on anything that can reach it."""
    behind = {key(g.names[i]) for i in g.behind(risk)} | {key(risk)}
    return ([f for f in data.records["findings"] if f.state == "OPEN" and key(f.subject) in behind],
            [a for a in data.records["attestations"] if key(a.supplier) in behind])


def evaluate(data: Dataset, history: Dict[str, Any], g: Graph, method: str = "median") -> Dict[str, Any]:
    """Agreement per measure, and per risk the combined estimate, the spread and what it rests on."""
    ratings: List[SmeRating] = data.records["ratings"]
    weights = expert_weights(data.records["calibration"])
    by_measure: Dict[str, List[SmeRating]] = defaultdict(list)
    by_risk: Dict[str, List[SmeRating]] = defaultdict(list)
    for r in ratings:
        by_measure[r.measure].append(r)
        by_risk[key(r.risk)].append(r)
    names = {key(r.id): r for r in data.records["risks"]}
    past = {key(n): v for n, v in history["risks"].items()}
    risks = []
    for k in sorted(by_risk):
        some = by_risk[k]
        measures: Dict[str, Any] = {}
        for m in ("score", "frequency", "loss"):
            here = [r for r in some if r.measure == m]
            if here:
                value, used = combine(here, method, weights["weights"])
                measures[m] = {"combined": value, "method": used, "disagreement": disagreement(here),
                               "experts": [{"expert": r.expert, "low": r.low, "likely": r.likely, "high": r.high,
                                            "rated_on": r.rated_on, "basis": r.basis} for r in here]}
        _, near = near_risk(data, g, some[0].risk)
        risks.append({"risk": names[k].id if k in names else some[0].risk, "name": names[k].name if k in names else None,
                      "unit": names[k].unit if k in names else None, "measures": measures,
                      "basis": basis(data, some, past.get(k), near, [m["disagreement"] for m in measures.values()],
                                     history["in_quarantine"])})
    return {"agreement": {m: agreement(r) for m, r in sorted(by_measure.items())}, "weights": weights, "method": method,
            "risks": risks}
