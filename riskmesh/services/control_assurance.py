"""
What AssuranceMesh's conclusions on a control mean for the figures: the state, and whether its effect counts.

A control kept in AssuranceMesh counts only while it is concluded to work. Any other state gives 0% of the effect set
on it in RiskMesh, whatever its implementation status says. Pure functions: services/effectiveness.py stores the
answer on the control (`Control.assurance`) and moves the figures, and services/decisions.py multiplies by the factor.
"""

from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from ..domain.models import MAX_PROOF_AGE_DAYS, Control

OPERATING = "OPERATING_EFFECTIVENESS"
DIMENSION = {"DESIGN": "Design", "IMPLEMENTATION": "Implementation", OPERATING: "Operating effectiveness"}

EFFECTIVE, PARTLY, INEFFECTIVE, UNASSESSED, STALE = ("effective", "partly_effective", "ineffective", "unassessed",
                                                     "stale")
# where the factor comes from
CONCLUDED, FAILURE_RATE, OVERRIDE = "assurance_conclusion", "manual_failure_rate", "override_note"
MAX_AGE_DAYS = 365       # [integration] max_conclusion_age_days
PROOF_OLD = "PROOF_OLD"
OUT_OF_DATE = ("FAILED_SINCE", "OLD_VERSION", "REVIEW_OVERDUE")   # of the doubts on a conclusion: it no longer holds


def credit(c: Control) -> float:
    """The share of the control's effect that counts: 1, or 0 when AssuranceMesh does not conclude that it works."""
    return float((c.assurance or {}).get("factor", 1.0))


def _too_old(assessed_on: Any, today: date, max_age_days: int) -> bool:
    try:
        return date.fromisoformat(str(assessed_on)[:10]) < today - timedelta(days=max_age_days)
    except ValueError:
        return True      # nobody can say that it is recent


def _proof_too_old(about: Dict[str, Any], today: date, limits: Dict[str, int]) -> bool:
    """Whether the last day there is proof for that the control ran is too long ago for how often it runs. Without such
    a day it is that of the conclusion. An AssuranceMesh that does not say how often it runs asks for nothing."""
    limit = limits.get(str(about.get("frequency") or ""))
    return bool(limit) and _too_old(about.get("proven_until") or about.get("assessed_on"), today, int(limit or 0))


def state_of(conclusions: Dict[str, Any], today: date, max_age_days: int,
             max_proof_age_days: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """{"state", "why"}: `why` has the dimensions concluded ineffective, or what makes the conclusion out of date."""
    said = {d: str((conclusions.get(d) or {}).get("conclusion") or "NOT_ASSESSED") for d in DIMENSION}
    bad = [d for d, x in said.items() if x == "INEFFECTIVE"]
    if bad:
        return {"state": INEFFECTIVE, "why": bad}
    if said[OPERATING] not in ("EFFECTIVE", "PARTIALLY_EFFECTIVE"):
        return {"state": UNASSESSED, "why": []}
    about = conclusions[OPERATING]
    why = [d for d in about.get("doubts") or [] if d in OUT_OF_DATE]
    if _too_old(about.get("assessed_on"), today, max_age_days):
        why.append("TOO_OLD")
    elif _proof_too_old(about, today, MAX_PROOF_AGE_DAYS if max_proof_age_days is None else max_proof_age_days):
        why.append(PROOF_OLD)
    if why:
        return {"state": STALE, "why": why}
    return {"state": EFFECTIVE if said[OPERATING] == "EFFECTIVE" else PARTLY, "why": []}


def override_holds(c: Control, state: Dict[str, Any], today: date) -> bool:
    """An override holds until its last day, and only for what it was given on: a new state or a new reason to doubt
    the conclusion needs a new one. A control concluded ineffective has none."""
    o = c.assurance_override or {}
    return bool(o) and state["state"] in (PARTLY, UNASSESSED, STALE) and o.get("state") == state["state"] \
        and set(state["why"]) <= set(o.get("why") or []) and today.isoformat() <= str(o.get("expires") or "")


def assess(c: Control, today: Optional[date] = None, max_age_days: int = MAX_AGE_DAYS,
           max_proof_age_days: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """What to keep on the control. Empty, so that nothing is asked of it: AssuranceMesh concludes nothing on it, or
    it is not implemented (a plan is valued by the effect it is expected to have)."""
    if not c.conclusions or c.implementation_status != "IMPLEMENTED":
        return {}
    today = today or date.today()
    state = state_of(c.conclusions, today, max_age_days, max_proof_age_days)
    factor, source = (1.0 if state["state"] == EFFECTIVE else 0.0), CONCLUDED
    if state["state"] == PARTLY and c.failure_rate is not None:
        factor, source = 1.0, FAILURE_RATE         # the rate says how much of the time it works
    elif not factor and override_holds(c, state, today):
        factor, source = 1.0, OVERRIDE
    ids: List[str] = [x for d in DIMENSION if (x := (c.conclusions.get(d) or {}).get("assessment_id"))]
    as_of = (c.conclusions.get(OPERATING) or {}).get("assessed_on")
    return {**state, "factor": factor, "effective_factor_source": source, "assessment_ids": ids,
            **({"as_of": as_of} if as_of else {})}
