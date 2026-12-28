"""
The decision log: what was decided, between which options, by whom, why and on which assumptions.

A decision is open until somebody has taken it. Then it is locked (see duties.py), and the figures it was based
on are kept with it: the loss of each risk it is about, and where its early signals (KRIs) stood. It is to be
looked at again when its date has passed, when a risk's loss has risen by more than RISEN, or when a signal has
turned red since. RiskMesh never decides anything, no figure depends on a decision, and choosing to live with a
risk is not an acceptance of it: that is recorded apart (acceptance.py).

A look back judges the decision on what was known when it was taken, and says whether it stands. If not, the new
decision is another one that replaces it, so that both can be read.
"""

import math
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from ..domain.errors import ValidationError
from ..domain.models import Control, Decision, Kri, Objective, Person, Risk, Supplier
from .acceptance import RISEN
from .core import ServiceCore, person_behind

# all but the last four need someone to look
STATUSES = ("DECIDE_AGAIN", "SIGNAL_RED", "LOSS_HIGHER", "TAIL_HIGHER", "REVIEW_DUE", "OVERDUE", "OPEN", "STANDS",
            "REPLACED", "WITHDRAWN")
LOOK = STATUSES[:6]
OUTCOMES = ("STANDS", "DECIDE_AGAIN")      # what a look back can end with
LINKS = (("risk_ids", Risk), ("control_ids", Control), ("supplier_ids", Supplier), ("objective_ids", Objective),
         ("kri_ids", Kri))
# set by decide_decision and review_decision, never entered
KEPT = {"chosen", "decided_on", "decided_by", "decided_by_id", "reason", "figures", "reviews", "review_on"}
MOST = 50


class DecisionLog(ServiceCore):
    """Mixin for RiskService (uses _create/_update/_remove/_require/repo and the acceptances' figures)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _graph(self) -> Dict[str, Any]: ...
        def _accepted_figure(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> float: ...
        def _tail_figure(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Optional[float]: ...
        def _day(self, value: Optional[str], name: str) -> Optional[str]: ...
        @staticmethod
        def _text(value: Optional[str], what: str, longest: int = 5000) -> Optional[str]: ...
        def kri_overview(self, as_of: Optional[str] = None, months: int = 12) -> Dict[str, Any]: ...

    # -- validation (called from RiskService._validate; no repository access) ------------------

    def _validate_decision(self, e: Any) -> bool:
        if not isinstance(e, Decision):
            return False
        e.name = self._text(e.name, "The question", 255) or ""
        if not e.name:
            raise ValidationError("Say what is to be decided.")
        for name, what in (("description", "The description"), ("reason", "The reason"),
                           ("premortem", "What could make it go wrong"), ("reference", "The reference")):
            setattr(e, name, self._text(getattr(e, name), what))
        e.assumptions = [t for a in _listed(e.assumptions, "assumptions") if (t := self._text(a, "An assumption", 1000))]
        e.options = [self._option(o) for o in _listed(e.options, "options")]
        names = [o["name"].casefold() for o in e.options]
        if len(set(names)) < len(names):
            raise ValidationError("Two options have the same name.")
        for name in ("due_on", "decided_on", "review_on", "withdrawn_on"):
            setattr(e, name, self._day(getattr(e, name), name))
        e.figures = [self._figure(f) for f in _listed(e.figures, "figures")]
        e.reviews = [self._review(r) for r in _listed(e.reviews, "reviews")]
        if e.replaces_id and e.replaces_id == e.id:
            raise ValidationError("A decision cannot replace itself.")
        if not e.decided_on:
            if e.chosen or e.decided_by or e.decided_by_id or e.reviews or e.figures:
                raise ValidationError("Say when it was decided (decided_on).")
            return True
        e.decided_by = self._text(e.decided_by, "The name", 255)
        if not e.decided_by:
            raise ValidationError("Say who decided.")
        if e.decided_on > date.today().isoformat():
            raise ValidationError("A decision is recorded when it has been taken: its date cannot be in the future.")
        if len(e.options) < 2:
            raise ValidationError("Write at least two options before deciding; doing nothing can be one of them.")
        e.chosen = next((o["name"] for o in e.options if o["name"].casefold() == str(e.chosen or "").strip().casefold()),
                        None)
        if not e.chosen:
            raise ValidationError("Choose one of the decision's own options.")
        if not e.reason:
            raise ValidationError("Say why it was chosen.")
        if not e.review_on:
            raise ValidationError("Say when the decision is to be looked at again (review_on).")
        for name, text in (("review_on", "It cannot be looked at again"), ("withdrawn_on", "It cannot be withdrawn")):
            if getattr(e, name) and getattr(e, name) < e.decided_on:
                raise ValidationError(f"{text} before it was decided ({e.decided_on}).")
        return True

    def _option(self, o: Any) -> Dict[str, Any]:
        o = _fields(o, "An option", ("name", "cost", "note"))
        name = self._text(o.get("name"), "An option's name", 255)
        if not name:
            raise ValidationError("An option needs a name.")
        return {"name": name, "cost": _number(o.get("cost"), "An option's cost a year"),
                "note": self._text(o.get("note"), "An option's note")}

    def _figure(self, f: Any) -> Dict[str, Any]:
        f = _fields(f, "A figure", ("risk_id", "loss", "tail_loss", "kri_id", "reading", "signal"))
        if bool(f.get("risk_id")) == bool(f.get("kri_id")):
            raise ValidationError("A figure belongs to a risk or a KRI.")
        if f.get("risk_id"):
            return {"risk_id": str(f["risk_id"]), "loss": _number(f.get("loss"), "A loss"),
                    "tail_loss": _number(f.get("tail_loss"), "A loss")}
        return {"kri_id": str(f["kri_id"]), "reading": _number(f.get("reading"), "A reading", lowest=None),
                "signal": self._text(f.get("signal"), "A signal", 20)}

    def _review(self, r: Any) -> Dict[str, Any]:
        r = _fields(r, "A review", ("on", "by", "outcome", "note"))
        self._enum(r.get("outcome"), OUTCOMES, "outcome")
        on, by = self._day(r.get("on"), "on"), self._text(r.get("by"), "The name", 255)
        note = self._text(r.get("note"), "The note")
        if not on or not by or not note:
            raise ValidationError("A review says when, by whom and what was found.")
        return {"on": on, "by": by, "outcome": r["outcome"], "note": note}

    # -- CRUD ----------------------------------------------------------------------------------

    def create_decision(self, name: str, **optional: Any) -> Decision:
        """
        Something to decide: the options ({"name", "cost" a year, "note"}), the assumptions, what could make it go
        wrong, and what it is about (risk_ids, control_ids, supplier_ids, objective_ids, and kri_ids as early
        signals). It is open until decide_decision. `replaces_id` is the decision it takes the place of.
        """
        self._not_entered(optional)
        self._check_replaced(None, optional.get("replaces_id"))
        return self._create(Decision, name=name, **optional)

    def get_decision(self, decision_id: str) -> Decision:
        return self._require(Decision, decision_id, "Decision")

    def list_decision_entities(self) -> List[Decision]:
        """The decisions as they are stored, the newest first: a question asked again has the same name."""
        return sorted(self.repo.list(Decision), key=lambda d: d.created_at or "", reverse=True)

    def update_decision(self, decision_id: str, **changes: Any) -> Decision:
        """While it is open, everything about it. Once decided: who follows it up, where it is written down, that it
        is withdrawn, and more controls that carry it out."""
        self._not_entered(changes)
        if changes.get("replaces_id"):
            self._check_replaced(decision_id, changes["replaces_id"])
        return self._update(Decision, decision_id, changes)

    def decide_decision(self, decision_id: str, chosen: str, reason: str, review_on: Optional[str] = None,
                        **optional: Any) -> Decision:
        """
        Records what somebody decided: the option, why, and when to look at it again. Give `decided_by` (a name) or
        `decided_by_id` (a person here); `decided_on` is today unless given; an earlier day needs a `reference`. What the risks cost now, and where the
        signals stand, are kept with it.
        """
        d = self.get_decision(decision_id)
        if d.decided_on or d.withdrawn_on:
            raise ValidationError("It has been decided or withdrawn already. A new decision is another one that "
                                  "replaces it.")
        unknown = set(optional) - {"decided_by", "decided_by_id", "decided_on", "reference"}
        if unknown:
            raise ValidationError(f"Not part of deciding: {', '.join(sorted(unknown))}")
        if not optional.get("decided_by") and optional.get("decided_by_id"):
            optional["decided_by"] = self._require(Person, optional["decided_by_id"], "Person").name
        optional["decided_on"] = optional.get("decided_on") or date.today().isoformat()
        if not optional.get("reference"):
            optional.pop("reference", None)
            if (self._day(optional["decided_on"], "decided_on") or "") < date.today().isoformat() and not d.reference:
                raise ValidationError("A decision from an earlier day needs where it is written down (reference): the "
                                      "figures kept with it are today's.")
        return self._update(Decision, decision_id, {"chosen": chosen, "reason": reason, "review_on": review_on,
                                                    "figures": self._figures_now(d), **optional})

    def review_decision(self, decision_id: str, outcome: str, note: str, review_on: Optional[str] = None,
                        by: Optional[str] = None) -> Decision:
        """
        A look back at a decision: it STANDS (with the next date to look, and today's figures to compare with), or
        it is to be taken again (DECIDE_AGAIN). `note` says how the assumptions held.
        """
        d = self.get_decision(decision_id)
        if not d.decided_on or d.withdrawn_on:
            raise ValidationError("Only a decision that has been taken, and not withdrawn, is looked back at.")
        self._enum(outcome, OUTCOMES, "outcome")
        today = date.today().isoformat()
        review = {"on": today, "by": by or person_behind(self.actor), "outcome": outcome, "note": note}
        changes: Dict[str, Any] = {"reviews": [*d.reviews, review]}
        if outcome == "STANDS":
            following = self._day(review_on, "review_on")
            if not following or following <= today:
                raise ValidationError("Say when it is to be looked at next (review_on), after today.")
            changes.update(review_on=following, figures=self._figures_now(d))
        return self._update(Decision, decision_id, changes)

    def delete_decision(self, decision_id: str) -> None:
        """For one recorded by mistake; one that no longer holds is withdrawn or replaced, so it can be read."""
        self._delete(Decision, decision_id)

    @staticmethod
    def _not_entered(given: Dict[str, Any]) -> None:
        wrong = KEPT & set(given)
        if wrong:
            raise ValidationError(f"Set by deciding or looking back, not entered: {', '.join(sorted(wrong))}")

    def _check_replaced(self, decision_id: Optional[str], replaces_id: Optional[str]) -> None:
        """A decision replaces one that was taken, and not in a circle."""
        if not replaces_id:
            return
        earlier: Optional[Decision] = self.get_decision(replaces_id)
        if earlier is not None and not earlier.decided_on:
            raise ValidationError(f"'{earlier.name}' has not been decided, so there is nothing to replace: change it.")
        seen = {decision_id}
        while earlier is not None:
            if earlier.id in seen:
                raise ValidationError("A decision cannot replace one that replaces it.")
            seen.add(earlier.id)
            earlier = self.repo.get(Decision, earlier.replaces_id) if earlier.replaces_id else None

    def _figures_now(self, d: Decision) -> List[Dict[str, Any]]:
        risks, signals = self._figures([d])
        return ([{"risk_id": i, "loss": loss, "tail_loss": tail} for i in d.risk_ids if i in risks
                 for loss, tail in [risks[i]]]
                + [{"kri_id": i, "reading": signals[i]["value"], "signal": signals[i]["status"]}
                   for i in d.kri_ids if i in signals])

    def _figures(self, decisions: Sequence[Decision]) -> Tuple[Dict[str, Tuple[float, Optional[float]]],
                                                               Dict[str, Dict[str, Any]]]:
        """The loss a year and in the worst 1% of years of the decisions' risks, and their KRIs, as they are now."""
        ids = {i for d in decisions for i in d.risk_ids}
        risks: Dict[str, Tuple[float, Optional[float]]] = {}
        if ids:
            graph = self._graph()
            risks = {r.id: (self._accepted_figure(r, graph), self._tail_figure(r, graph))
                     for r in self.repo.list(Risk) if r.id in ids}
        kris = {}
        if any(d.kri_ids for d in decisions):
            kris = {k["id"]: k for k in self.kri_overview(months=0)["kris"]}
        return risks, kris

    # -- where they stand -------------------------------------------------------------------------

    def list_decisions(self, status: Optional[str] = None, risk_id: Optional[str] = None,
                       today: Optional[date] = None) -> List[Dict[str, Any]]:
        """
        Each decision with its status, every reason to look at it (`look`: code, item, then, now), the names of what
        it is about (`about`) and, per risk and KRI, the figures then and now (`compared`).
        """
        if status is not None:
            self._enum(status, STATUSES, "status")
        day = (today or date.today()).isoformat()
        every = self.repo.list(Decision)
        found = [d for d in every if risk_id is None or risk_id in d.risk_ids]
        if not found:
            return []
        replaced = {d.replaces_id: d for d in every if d.replaces_id and d.decided_on and not d.withdrawn_on}
        live = [d for d in found if d.decided_on and not d.withdrawn_on and d.id not in replaced]
        risks, kris = self._figures(live)
        items: Dict[str, Any] = {e.id: e for _, cls in LINKS for e in self.repo.list(cls)}
        people = {p.id: p.name for p in self.repo.list(Person)}
        titles = {d.id: d.name for d in every}
        out = []
        for d in found:
            compared = self._compared(d, risks, kris, items) if d in live else []
            look = self._reasons(d, day, compared) if d in live else []
            if d.withdrawn_on and d.withdrawn_on <= day:
                state = "WITHDRAWN"
            elif d.id in replaced:
                state = "REPLACED"
            elif not d.decided_on:
                state = "OVERDUE" if d.due_on and d.due_on < day else "OPEN"
                if state == "OVERDUE":
                    look = [{"code": state, "item": None, "then": d.due_on, "now": None}]
            else:
                state = look[0]["code"] if look else "STANDS"
            if status in (None, state):
                out.append({**d.to_dict(), "status": state, "look": look, "compared": compared,
                            "about": {field: [items[i].name for i in getattr(d, field) if i in items]
                                      for field, _ in LINKS},
                            "controls": [{"name": c.name, "status": c.implementation_status}
                                         for i in d.control_ids if (c := items.get(i))],
                            "owner": people.get(d.owner_id or ""), "replaces": titles.get(d.replaces_id or ""),
                            "replaced_by": replaced[d.id].name if d.id in replaced else None})
        return sorted(out, key=lambda r: (STATUSES.index(r["status"]), r["review_on"] or r["due_on"] or "9",
                                          r["name"].lower()))

    @staticmethod
    def _compared(d: Decision, risks: Dict[str, Any], kris: Dict[str, Any], items: Dict[str, Any]
                  ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for f in d.figures:
            rid, kid = f.get("risk_id"), f.get("kri_id")
            if rid in risks:
                out.append({"risk_id": rid, "item": items[rid].name, "loss_then": f["loss"], "loss_now": risks[rid][0],
                            "tail_then": f["tail_loss"], "tail_now": risks[rid][1]})
            elif kid in kris:
                out.append({"kri_id": kid, "item": items[kid].name, "signal_then": f["signal"],
                            "signal_now": kris[kid]["status"], "reading_then": f["reading"],
                            "reading_now": kris[kid]["value"]})
        return out

    @staticmethod
    def _reasons(d: Decision, day: str, compared: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Why someone must look at a decision that was taken, the most important first."""
        look = []
        if d.reviews and d.reviews[-1]["outcome"] == "DECIDE_AGAIN":
            look.append({"code": "DECIDE_AGAIN", "item": None, "then": d.reviews[-1]["on"], "now": None})
        for c in compared:
            if c.get("signal_now") == "red" and c["signal_then"] != "red":
                look.append({"code": "SIGNAL_RED", "item": c["item"], "then": c["reading_then"],
                             "now": c["reading_now"]})
            for code, figure in (("LOSS_HIGHER", "loss"), ("TAIL_HIGHER", "tail")):
                then, now = c.get(f"{figure}_then"), c.get(f"{figure}_now")
                if then is not None and now is not None and now > then * (1 + RISEN) + 0.01:
                    look.append({"code": code, "item": c["item"], "then": then, "now": now})
        if d.review_on and d.review_on < day:
            look.append({"code": "REVIEW_DUE", "item": None, "then": d.review_on, "now": None})
        return sorted(look, key=lambda x: STATUSES.index(x["code"]))

    def decision_reviews(self, today: Optional[date] = None) -> List[Dict[str, Any]]:
        """The decisions someone must look at: overdue, or taken on something that has changed since."""
        return [d for d in self.list_decisions(today=today) if d["status"] in LOOK]


def _listed(value: Any, what: str) -> List[Any]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or len(value) > MOST:
        raise ValidationError(f"{what} must be a list of at most {MOST}.")
    return list(value)


def _fields(value: Any, what: str, allowed: Tuple[str, ...]) -> Dict[str, Any]:
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise ValidationError(f"{what} has only these fields: {', '.join(allowed)}.")
    return value


def _number(value: Any, what: str, lowest: Optional[float] = 0.0) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or (lowest is not None and value < lowest):
        raise ValidationError(f"{what} must be a number" + (", 0 or more." if lowest is not None else "."))
    return float(value)


DECISION_LOG_WRITE_METHODS = ("create_decision", "update_decision", "decide_decision", "review_decision",
                              "delete_decision")
