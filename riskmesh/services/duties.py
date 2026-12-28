"""
What evidence can be changed, by whom and why: a control test's recorded result, a finding's closing, an
acceptance of a risk, and a decision that has been taken.

The rules sit in the shared write layer (ServiceCore._save and _remove), so they hold for every way in: the
program's own functions, a workbook, a merged import, a sandbox's results and the deletion of something the
evidence belongs to. Only a restore, a replacing import (both for administrators) and `riskmesh sync` are taken
as they are: what they bring was decided elsewhere, and they are recorded in the audit log themselves.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Iterator, List, Optional

from ..domain.errors import PermissionDenied, ValidationError
from ..domain.models import AuditEntry, ControlEvent, Decision, Finding, Person, Risk, RiskAcceptance, User

RECORDED = ("PASSED", "PARTIAL", "FAILED")     # a control test's result: evidence once recorded
SETTLED = ("CLOSED", "ACCEPTED")               # a finding nobody works on any more
BACKDATED_DAYS = 31                            # an acceptance older than this when it is recorded needs a reason
CORRECTABLE = {"reference", "withdrawn_on"}    # of an acceptance; everything else is what was decided
# of a decision that was taken; also more controls that carry it out, and a look back (a review)
DECISION_CORRECTABLE = {"reference", "withdrawn_on", "owner_id"}
_STAMPS = {"created_at", "updated_at"}

# findings read from an archived list can arrive closed: the list, which is kept, is the evidence
_archived_list: ContextVar[bool] = ContextVar("riskmesh_archived_list", default=False)


@contextmanager
def from_archived_list() -> Iterator[None]:
    token = _archived_list.set(True)
    try:
        yield
    finally:
        _archived_list.reset(token)


class EvidenceRules:
    """Mixin for ServiceCore."""

    if TYPE_CHECKING:
        repo: Any
        actor: str
        actor_id: Optional[str]
        reason: Optional[str]
        segregation_of_duties: bool
        def last_set_by(self, entity_type: str, entity_id: str, field_name: str) -> Optional[str]: ...
        def _check_duties(self, what: str, by: Optional[str]) -> None: ...

    def created_by(self, entity_type: str, entity_id: str) -> Optional[str]:
        """Who recorded an entity, from the audit log's first entry about it."""
        made = [e for e in self.repo.list(AuditEntry, entity_id=entity_id)
                if e.entity_type == entity_type and e.action == "CREATE"]
        return min(made, key=lambda e: e.seq).user_id if made else None

    def _check_evidence(self, entity: Any, action: str, before: Any = None) -> None:
        if isinstance(entity, ControlEvent):
            self._check_test(entity, action, before)
        elif isinstance(entity, Finding):
            self._check_finding(entity, action, before)
        elif isinstance(entity, RiskAcceptance):
            self._check_acceptance(entity, action, before)
        elif isinstance(entity, Decision):
            self._check_decision(entity, action, before)

    def _need_reason(self, what: str) -> None:
        if not (self.reason or "").strip():
            raise ValidationError(f"{what}: give the reason (recorded in the audit log).")

    def _check_test(self, e: ControlEvent, action: str, before: Optional[ControlEvent]) -> None:
        stored = before if action == "UPDATE" else e if action == "DELETE" else None
        if stored is None or stored.status not in RECORDED or (action == "UPDATE" and not _changed(before, e)):
            return
        doing = "deleting" if action == "DELETE" else "changing"
        self._need_reason(f"The test result was recorded as {stored.status}, so {doing} it needs a reason")
        self._check_duties(f"{doing} a recorded test result", self.last_set_by(e.kind, e.id, "status"))

    def _check_finding(self, f: Finding, action: str, before: Optional[Finding]) -> None:
        if action == "DELETE":
            self._need_reason(f"Deleting the finding '{f.title}' needs a reason")
            self._check_duties("deleting a finding", self.created_by(f.kind, f.id))
            return
        settled = f.status in SETTLED and (before is None or before.status != f.status)
        if settled:
            if before is not None:
                self._check_duties("closing a finding" if f.status == "CLOSED" else "accepting a finding",
                                   self.created_by(f.kind, f.id))
            elif self.segregation_of_duties and not _archived_list.get():
                raise PermissionDenied(f"Segregation of duties: a finding is recorded as open, and someone else "
                                       f"sets it to {f.status}.")
        # the day it was accepted: until then it counts as open (domain/kri.py)
        if f.status != "ACCEPTED":
            f.accepted_on = None
        elif settled and (f.accepted_on is None or (before is not None and f.accepted_on == before.accepted_on)):
            f.accepted_on = date.today().isoformat()

    def _check_acceptance(self, a: RiskAcceptance, action: str, before: Optional[RiskAcceptance]) -> None:
        if action == "DELETE":
            self._need_reason("Deleting an acceptance needs a reason (withdraw one that no longer holds)")
            self._check_duties("deleting an acceptance", self.created_by(a.kind, a.id))
            return
        if action == "UPDATE" and before is not None:
            changed = _changed(before, a)
            if set(changed) - CORRECTABLE or ("withdrawn_on" in changed and before.withdrawn_on):
                raise ValidationError("What was accepted cannot be changed, nor by whom, when or until when: withdraw "
                                      f"it and record a new acceptance ({', '.join(changed)}).")
            if "reference" in changed and before.reference:
                self._need_reason("Changing where the decision is written down needs a reason")
            return
        if not a.valid_until:
            raise ValidationError("Say until when the risk is accepted (valid_until): then it is decided again.")
        if not a.reference:
            raise ValidationError("Say where the decision is written down (reference), e.g. the minutes.")
        if a.accepted_on < (date.today() - timedelta(days=BACKDATED_DAYS)).isoformat():
            self._need_reason(f"The acceptance is from {a.accepted_on}, more than {BACKDATED_DAYS} days ago, but the "
                              "loss kept with it is today's")
        if not self.segregation_of_duties:
            return
        if self._is_actor(a.accepted_by, a.accepted_by_id):
            raise PermissionDenied("Segregation of duties: an acceptance must be recorded by someone other than "
                                   f"{a.accepted_by}, who accepts.")
        risk = self.repo.get(Risk, a.risk_id)
        owner = self.repo.get(Person, risk.owner_id) if risk is not None and risk.owner_id else None
        if a.party == "INTERNAL" and owner is not None and (
                a.accepted_by_id == owner.id or a.accepted_by.strip().casefold() == owner.name.strip().casefold()):
            raise PermissionDenied(f"Segregation of duties: the risk must be accepted by someone other than "
                                   f"{owner.name}, who owns it.")

    def _check_decision(self, d: Decision, action: str, before: Optional[Decision]) -> None:
        if action == "DELETE":
            if d.decided_on:
                self._need_reason("Deleting a decision that was taken needs a reason (withdraw one that no longer holds)")
                self._check_duties("deleting a decision", self.created_by(d.kind, d.id))
            return
        if before is None or not before.decided_on:
            if d.decided_on and before is not None:
                self._check_duties("taking a decision", self.created_by(d.kind, d.id))
            if d.decided_on and d.decided_on < (date.today() - timedelta(days=BACKDATED_DAYS)).isoformat():
                self._need_reason(f"The decision is from {d.decided_on}, more than {BACKDATED_DAYS} days ago, but the "
                                  "figures kept with it are today's")
            return
        changed = set(_changed(before, d))
        allowed = set(DECISION_CORRECTABLE)
        if set(before.control_ids) <= set(d.control_ids):
            allowed.add("control_ids")
        if len(d.reviews) == len(before.reviews) + 1 and d.reviews[:-1] == before.reviews:
            allowed |= {"reviews", "review_on", "figures"}
            self._check_duties("looking back at a decision", self.last_set_by(d.kind, d.id, "decided_on"))
        if before.withdrawn_on:
            allowed.discard("withdrawn_on")
        if changed - allowed:
            raise ValidationError("What was decided cannot be changed: look back at it, or record a new decision that "
                                  f"replaces it ({', '.join(sorted(changed - allowed))}).")
        if "reference" in changed and before.reference:
            self._need_reason("Changing where the decision is written down needs a reason")

    def _is_actor(self, name: str, person_id: Optional[str]) -> bool:
        """Whether a person is the one making the change: by name, user name or e-mail address."""
        from .core import person_behind
        user = self.repo.get(User, self.actor_id) if self.actor_id else None
        person = self.repo.get(Person, person_id) if person_id else None
        stated = self.actor.split(" (login ")[0]
        mine = {_same(x) for x in (person_behind(self.actor), stated, user and user.username,
                                   user and user.display_name, user and user.email) if x}
        return bool(mine & {_same(x) for x in (name, person and person.name, person and person.email) if x})


def _same(name: Any) -> str:
    return str(name).strip().casefold()


def _changed(before: Any, after: Any) -> List[str]:
    return [f for f in after.field_names() if f not in _STAMPS and getattr(before, f) != getattr(after, f)]
