"""
What is done about a risk, and who has accepted it.

A risk's `treatment` is the choice (mitigate, accept, transfer, avoid) with its reason. An acceptance is the
decision itself: who accepted the risk, when, how much of it, why, and until when. We, a customer and a
regulator can each accept a risk; none stands for another. Only a person records an acceptance: RiskMesh never
makes or renews one, and no figure depends on it.

An acceptance keeps the expected loss the risk had when it was accepted, and its average loss in the worst 1%
of years. When either has since risen by more than RISEN, it was given for something smaller and is up for a new
decision: a rare catastrophe can take the place of a frequent small loss without moving the expected loss.
What was decided is locked (see duties.py): a later date or another name is a new decision.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import analytic
from ..domain.errors import ValidationError
from ..domain.models import ACCEPTANCE_PARTIES, TREATMENTS, Customer, Person, Risk, RiskAcceptance
from .core import ServiceCore

RISEN = 0.05   # an acceptance holds while the figures are at most 5% above what was accepted
TAIL = 0.99    # the tail that is watched: the average loss in the worst 1% of years
LONGEST = 5000
# in the order they are judged; all but VALID need someone to look
STATUSES = ("WITHDRAWN", "REPLACED", "EXPIRED", "LOSS_HIGHER", "TAIL_HIGHER", "VALID")
DECIDE_AGAIN = ("EXPIRED", "LOSS_HIGHER", "TAIL_HIGHER")


class RiskTreatment(ServiceCore):
    """Mixin for RiskService (uses _create/_update/_delete/_require/repo)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def _graph(self) -> Dict[str, Any]: ...
        def engine_risk(self, r: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...

    # -- validation (called from RiskService._validate; no repository access) ------------------

    def _validate_treatment(self, risk: Risk) -> None:
        """The treatment and the review dates of a risk."""
        risk.treatment = risk.treatment or None
        if risk.treatment is not None:
            self._enum(risk.treatment, TREATMENTS, "treatment")
        risk.treatment_reason = self._text(risk.treatment_reason, "The reason for the treatment")
        for name in ("last_reviewed", "next_review"):
            setattr(risk, name, self._day(getattr(risk, name), name))
        if risk.last_reviewed and risk.last_reviewed > date.today().isoformat():
            raise ValidationError(f"Risk '{risk.name}': the last review cannot be in the future.")
        if risk.last_reviewed and risk.next_review and risk.next_review < risk.last_reviewed:
            raise ValidationError(f"Risk '{risk.name}': the next review is before the last one.")

    def _validate_acceptance(self, e: Any) -> bool:
        if not isinstance(e, RiskAcceptance):
            return False
        self._enum(e.party, ACCEPTANCE_PARTIES, "party")
        e.accepted_by = self._text(e.accepted_by, "The name", 255) or ""
        if not e.accepted_by:
            raise ValidationError("Say who accepted the risk.")
        e.justification = self._text(e.justification, "The justification") or ""
        if not e.justification:
            raise ValidationError("Say why the risk is accepted.")
        e.scope = self._text(e.scope, "The scope")
        e.reference = self._text(e.reference, "The reference")
        if not e.accepted_on:
            raise ValidationError("Say when the risk was accepted.")
        for name in ("accepted_on", "valid_until", "withdrawn_on"):
            setattr(e, name, self._day(getattr(e, name), name))
        if e.accepted_on > date.today().isoformat():
            raise ValidationError("An acceptance is recorded when it has been given: its date cannot be in the future.")
        for name, text in (("valid_until", "It cannot expire"), ("withdrawn_on", "It cannot be withdrawn")):
            if getattr(e, name) and getattr(e, name) < e.accepted_on:
                raise ValidationError(f"{text} before it was given ({e.accepted_on}).")
        if e.customer_id and e.party != "CUSTOMER":
            raise ValidationError("Only a customer's acceptance names a customer.")
        self._non_negative(e.accepted_loss, "accepted_loss")
        self._non_negative(e.accepted_tail, "accepted_tail")
        return True

    @staticmethod
    def _text(value: Optional[str], what: str, longest: int = LONGEST) -> Optional[str]:
        value = str(value or "").strip() or None
        if value and len(value) > longest:
            raise ValidationError(f"{what} is at most {longest:,} characters.")
        return value

    def _day(self, value: Optional[str], name: str) -> Optional[str]:
        if not value:
            return None
        self._date(value, name)
        return str(value)[:10]

    # -- CRUD ----------------------------------------------------------------------------------

    def create_acceptance(self, risk_id: str, justification: str, **optional: Any) -> RiskAcceptance:
        """
        Records that someone accepted a risk. Give `accepted_by` (a name) or `accepted_by_id` (a person here).
        `valid_until` and `reference` (where the decision is written down) are required. The risk's expected
        loss, and its loss in the worst 1% of years, are kept with it as they are now.
        """
        risk = self._require(Risk, risk_id, "Risk")
        if "accepted_loss" in optional or "accepted_tail" in optional:
            raise ValidationError("The accepted loss is the risk's own figure: it is not entered.")
        optional["accepted_by"] = self._acceptor(optional)
        optional["accepted_on"] = optional.get("accepted_on") or date.today().isoformat()
        return self._create(RiskAcceptance, risk_id=risk_id, justification=justification,
                            accepted_loss=self._accepted_figure(risk), accepted_tail=self._tail_figure(risk),
                            **optional)

    def _acceptor(self, given: Dict[str, Any]) -> Optional[str]:
        """The name of who accepted: as given, else the person's, so it stays when the person is deleted."""
        if not given.get("accepted_by") and given.get("accepted_by_id"):
            return self._require(Person, given["accepted_by_id"], "Person").name
        return given.get("accepted_by")

    def _accepted_figure(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> float:
        return round(float(self.risk_scores(risk, graph)["residual"]["expected_annual_loss"] or 0.0), 2)

    def _tail_figure(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Optional[float]:
        """The risk's average loss in the worst 1% of years; None when the analytic engine cannot calculate it."""
        try:
            engine = self.engine_risk(risk, graph or self._graph())
            return round(float(analytic.annual_loss(analytic._specs(engine, True)).tvar(TAIL)), 2)
        except ValidationError:
            return None

    def get_acceptance(self, acceptance_id: str) -> RiskAcceptance:
        return self._require(RiskAcceptance, acceptance_id, "Acceptance")

    def update_acceptance(self, acceptance_id: str, **changes: Any) -> RiskAcceptance:
        """
        Withdraws an acceptance (withdrawn_on) or says where the decision is written down (reference). Everything
        else is what was decided: a new decision is a new acceptance.
        """
        return self._update(RiskAcceptance, acceptance_id, changes)

    def delete_acceptance(self, acceptance_id: str) -> None:
        """For one recorded by mistake, with the reason; one that no longer holds is withdrawn, so it can be seen."""
        entity = self.get_acceptance(acceptance_id)
        risk = self.repo.get(Risk, entity.risk_id)
        self._remove(entity, f"{risk.name if risk else entity.risk_id}: accepted by {entity.accepted_by}")

    # -- where they stand -------------------------------------------------------------------------

    def list_acceptances(self, risk_id: Optional[str] = None, status: Optional[str] = None,
                         today: Optional[date] = None) -> List[Dict[str, Any]]:
        """
        Each acceptance with its status, when it was recorded, and the risk's expected loss and its loss in the
        worst 1% of years, then (accepted_loss, accepted_tail) and now (loss_now, tail_now).
        """
        if status is not None:
            self._enum(status, STATUSES, "status")
        day = (today or date.today()).isoformat()
        found = self.repo.list(RiskAcceptance)
        if risk_id:
            found = [a for a in found if a.risk_id == risk_id]
        if not found:
            return []
        risks = {r.id: r for r in self.repo.list(Risk)}
        customers = {c.id: c.name for c in self.repo.list(Customer)}
        graph = self._graph()
        now = {rid: self._accepted_figure(risks[rid], graph) for rid in {a.risk_id for a in found} if rid in risks}
        tails = {rid: self._tail_figure(risks[rid], graph)
                 for rid in {a.risk_id for a in found if a.accepted_tail is not None} if rid in risks}
        # the latest one from each party for a risk (and customer) takes the place of the earlier ones
        latest: Dict[Tuple[str, str, Optional[str]], RiskAcceptance] = {}
        for a in sorted(found, key=lambda a: (a.accepted_on, a.created_at or "")):
            if not a.withdrawn_on or a.withdrawn_on > day:
                latest[(a.risk_id, a.party, a.customer_id)] = a
        out = []
        for a in found:
            loss, tail = now.get(a.risk_id), tails.get(a.risk_id)
            if a.withdrawn_on and a.withdrawn_on <= day:
                state = "WITHDRAWN"
            elif latest.get((a.risk_id, a.party, a.customer_id), a).id != a.id:
                state = "REPLACED"
            elif a.valid_until and a.valid_until < day:
                state = "EXPIRED"
            elif a.accepted_loss is not None and loss is not None and loss > a.accepted_loss * (1 + RISEN) + 0.01:
                state = "LOSS_HIGHER"
            elif a.accepted_tail is not None and tail is not None and tail > a.accepted_tail * (1 + RISEN) + 0.01:
                state = "TAIL_HIGHER"
            else:
                state = "VALID"
            if status in (None, state):
                risk = risks.get(a.risk_id)
                out.append({**a.to_dict(), "status": state, "loss_now": loss, "tail_now": tail,
                            "recorded_on": (a.created_at or "")[:10] or None, "risk": risk.name if risk else a.risk_id,
                            "customer": customers.get(a.customer_id or "")})
        return sorted(out, key=lambda r: (STATUSES.index(r["status"]) < 2, r["risk"].lower(), r["party"],
                                          r["accepted_on"]))

    def acceptance_reviews(self, today: Optional[date] = None) -> List[Dict[str, Any]]:
        """
        Acceptances someone must decide on again (expired, or the loss has risen since), and risks whose
        treatment is to accept although we have no acceptance of our own in place.
        """
        rows = self.list_acceptances(today=today)
        out = [{"risk_id": r["risk_id"], "risk": r["risk"], "acceptance_id": r["id"], "party": r["party"],
                "problem": r["status"], "valid_until": r["valid_until"], "accepted_loss": r["accepted_loss"],
                "loss_now": r["loss_now"], "accepted_tail": r["accepted_tail"], "tail_now": r["tail_now"]}
               for r in rows if r["status"] in DECIDE_AGAIN]
        ours = {r["risk_id"] for r in rows if r["party"] == "INTERNAL" and r["status"] not in ("WITHDRAWN", "REPLACED")}
        for risk in sorted(self.repo.list(Risk), key=lambda r: r.name.lower()):
            if risk.treatment == "ACCEPT" and risk.id not in ours:
                out.append({"risk_id": risk.id, "risk": risk.name, "acceptance_id": None, "party": "INTERNAL",
                            "problem": "NOT_ACCEPTED", "valid_until": None, "accepted_loss": None, "loss_now": None,
                            "accepted_tail": None, "tail_now": None})
        return out


ACCEPTANCE_WRITE_METHODS = ("create_acceptance", "update_acceptance", "delete_acceptance")
