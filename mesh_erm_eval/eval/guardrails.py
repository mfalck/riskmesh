"""
Fixed rules for when a person must look before an estimate is used: above all when someone has rated a risk low while
there is an open finding, a declaration that has run out, something it leaves out, or a control the customer has to do
itself and nobody has said is done.

A rule never changes an estimate. A person can answer a flag with an override: a reason, who approved it and until
when. The approver cannot be one of the experts whose rating the flag is about, and an answer that has run out does
not count. Who approved is a name in a file, not a signature.
"""

from typing import Any, Dict, List, Optional

from ..contracts import Dataset, Override, SmeRating, key
from ..erm.graph_contagion import Graph
from .sme_consensus import near_risk

LOW_SCORE = 2.0


def _figure(x: float) -> str:
    return f"{x:,.0f}" if x >= 100 else f"{x:.3g}"


RULES = {
    "LOW_DESPITE_FINDING": "rated low, or without a level, while a finding behind it is open",
    "LOW_DESPITE_EXPIRED_PROOF": "rated low, or without a level, while a declaration behind it has run out or has no end date",
    "LOW_DESPITE_CARVE_OUT": "rated low, or without a level, while a declaration behind it leaves something out",
    "LOW_DESPITE_CUEC": "rated low, or without a level, while our own controls in a declaration are not followed up",
    "LOSS_ABOVE_ESTIMATE": "a loss has been larger than any expert's high value",
    "OFTENER_THAN_ESTIMATE": "losses have come more often than any expert's high value",
    "EXPERTS_FAR_APART": "the experts are far apart",
    "NOT_RATED": "the risk is in the register, but nobody has rated it",
}


def _low(ratings: List[SmeRating]) -> Optional[List[str]]:
    """The experts who rated it low; None when nobody gave a level."""
    scores = [r for r in ratings if r.measure == "score"]
    return [r.expert for r in scores if r.likely <= LOW_SCORE] if scores else None


def _answer(data: Dataset, rule: str, subject: str, experts: List[str]) -> Dict[str, Any]:
    found: Optional[Override] = next((o for o in data.records["overrides"]
                                      if key(o.rule) == key(rule) and key(o.subject) == key(subject)), None)
    if found is None:
        return {"needs_review": True, "override": None}
    refused = (f"it ran out {found.valid_until}" if found.valid_until < data.as_of else
               "the approver rated the risk" if key(found.approved_by) in {key(e) for e in experts} else None)
    return {"needs_review": refused is not None,
            "override": {"reason": found.reason, "approved_by": found.approved_by, "valid_until": found.valid_until,
                         "refused": refused}}


def check(data: Dataset, consensus: Dict[str, Any], history: Dict[str, Any], g: Graph) -> List[Dict[str, Any]]:
    """The flags, with the facts each rests on. In the order of the risks; the same data give the same flags."""
    flags: List[Dict[str, Any]] = []
    past = {key(n): v for n, v in history["risks"].items()}
    rated = {key(r["risk"]): r for r in consensus["risks"]}
    names = {**{key(r.id): r.id for r in data.records["risks"]}, **{k: r["risk"] for k, r in rated.items()}}
    for k in sorted(names):
        ratings = [r for r in data.records["ratings"] if key(r.risk) == k]
        experts = sorted({r.expert for r in ratings})

        def flag(rule: str, facts: List[str], subject: str = names[k], who: List[str] = experts) -> None:
            if facts:
                flags.append({"rule": rule, "what": RULES[rule], "subject": subject, "facts": facts,
                              **_answer(data, rule, subject, who)})

        if not ratings:
            flag("NOT_RATED", ["no rating"])
            continue
        low = _low(ratings)
        if low is None or low:
            level = "rated low by " + ", ".join(low) if low else "no expert has given a level (1-5)"
            findings, near = near_risk(data, g, names[k])
            facts = {
                "LOW_DESPITE_FINDING": [f"{f.id} on {f.subject} ({f.severity.lower()}{', service level broken' if f.kind == 'SLA_BREACH' else ''})"
                                        for f in findings],
                "LOW_DESPITE_EXPIRED_PROOF": [
                    f"{a.supplier}: {a.title or 'declaration'} " + (f"ran out {a.valid_until}" if a.valid_until else "has no end date")
                    for a in near if a.valid_until is None or a.valid_until < data.as_of],
                "LOW_DESPITE_CARVE_OUT": [f"{a.supplier}: {'; '.join(a.carve_outs)}" for a in near if a.carve_outs],
                "LOW_DESPITE_CUEC": [f"{a.supplier}: {len(a.cuecs)} not followed up"
                                     + ("" if a.cuecs_followed_up is False else " as far as anyone has said")
                                     for a in near if a.cuecs and not a.cuecs_followed_up],
            }
            for rule, found in facts.items():
                flag(rule, [level, *found] if found else [])
        measures, seen = rated[k]["measures"], past.get(k)
        if seen and seen.get("n"):
            for rule, m, value, what in (("LOSS_ABOVE_ESTIMATE", "loss", seen["max"], "the largest loss"),
                                         ("OFTENER_THAN_ESTIMATE", "frequency", seen["losses_a_year"], "losses a year")):
                if m in measures and value is not None:
                    top = max(e["high"] for e in measures[m]["experts"])
                    flag(rule, [f"{what}: {_figure(value)}; the highest high value: {_figure(top)}"] if value > top else [])
        flag("EXPERTS_FAR_APART", [
            f"{m}: {d['apart']:.3g} {d['apart_is']} apart" + (f"; no overlap: {', '.join(' and '.join(p) for p in d['disjoint'])}"
                                                              if d["disjoint"] else "")
            for m, x in measures.items() for d in [x["disagreement"]] if d["far"]])
    return flags


def unused_overrides(data: Dataset, flags: List[Dict[str, Any]]) -> List[str]:
    """Overrides that answer nothing: a misspelt rule or risk, or a flag that is gone."""
    raised = {(key(f["rule"]), key(f["subject"])) for f in flags}
    return [f"{o.rule} for {o.subject}: " + ("there is no such flag now" if key(o.rule) in map(key, RULES) else "there is no such rule")
            for o in data.records["overrides"] if (key(o.rule), key(o.subject)) not in raised]
