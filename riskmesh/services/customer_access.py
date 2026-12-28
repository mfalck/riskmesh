"""
What a customer can fetch itself: the report somebody read and released to it, and nothing else.

The assurance report (customer_report.py) is calculated from the data as it is now, half-finished changes
included. So a customer never fetches that one:

- somebody prepares a copy, which is stored as a draft. It does not change when the data does;
- somebody reads it and an administrator releases it. With segregation of duties that is someone else than who
  prepared it;
- the customer fetches the newest release with a token of its own. A withdrawn release is not replaced by the
  one before it: the customer gets nothing until there is a new one.

A customer's token is a record of its own (CustomerToken), not an API token: nothing that signs a user in ever
looks at it. It always expires, and only its SHA-256 is stored.
"""

import copy
import secrets
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from ..domain import audit
from ..domain.errors import AuthenticationError, ConflictError, NotFoundError, ValidationError
from ..domain.models import Customer, CustomerRelease, CustomerToken
from .core import ServiceCore, _now
from .users import _now as _moment
from .users import token_hash

MAX_TOKEN_DAYS = 366
NOTHING_RELEASED = "No report has been released to you at the moment."


def customer_token_state(record: CustomerToken) -> str:
    """What must not change of a customer's token, as one hash (see check_customer_tokens)."""
    return audit.sha256({f: getattr(record, f) for f in ("id", "customer_id", "token_hash", "expires_at")})


def report_is_intact(release: CustomerRelease) -> bool:
    body = {k: v for k, v in release.report_data.items() if k != "report_hash"}
    return audit.sha256(body) == release.report_hash == release.report_data.get("report_hash")


class CustomerAccess(ServiceCore):

    if TYPE_CHECKING:  # from the other areas of the assembled service
        def customer_report(self, customer_id: str, leave_out: Sequence[str] = ()) -> Dict[str, Any]: ...
        def customer_report_docx(self, customer_id: str, language: str = "en",
                                 report: Optional[Dict[str, Any]] = None) -> bytes: ...
        def customer_report_html(self, customer_id: str, language: str = "en",
                                 report: Optional[Dict[str, Any]] = None) -> str: ...

    # -- releases ----------------------------------------------------------------------------------

    def customer_releases(self, customer_id: str) -> List[CustomerRelease]:
        """What was prepared for and released to a customer, the newest first."""
        return sorted(self.repo.list(CustomerRelease, customer_id=customer_id), key=lambda r: r.number, reverse=True)

    def get_customer_release(self, release_id: str) -> CustomerRelease:
        return self._require(CustomerRelease, release_id, "Release")

    def prepare_customer_release(self, customer_id: str, leave_out: Sequence[str] = ()) -> CustomerRelease:
        """The report as it is now, stored as a draft to read. An earlier draft is replaced. leave_out: see there."""
        return self._store_customer_draft(customer_id, self.customer_report(customer_id, leave_out))

    def _hold_back_releases(self) -> int:
        """After a restore: what customers could fetch is withdrawn, as it may be old. Somebody releases it again."""
        held = 0
        for c in self.repo.list(Customer):
            current = self.current_customer_release(c.id)
            if current is not None:
                self.withdraw_customer_release(current.id, "restored from a backup: read it and release a new one")
                held += 1
        return held

    def _store_customer_draft(self, customer_id: str, report: Dict[str, Any]) -> CustomerRelease:
        name = self._require(Customer, customer_id).name
        earlier = self.customer_releases(customer_id)
        for r in earlier:
            if r.status == "draft":
                self._remove(r, f"draft report for {name}, replaced by a new one")
        number = max((r.number for r in earlier if r.status != "draft"), default=0) + 1
        release = CustomerRelease(customer_id=customer_id, number=number, report_hash=report["report_hash"],
                                  report_data=report, prepared_by=self.actor)
        self._save(release, "CREATE", details=f"draft of report {number} for {name}")
        return release

    def release_customer_report(self, release_id: str) -> CustomerRelease:
        """The draft becomes what the customer fetches."""
        release = self.get_customer_release(release_id)
        if release.status != "draft":
            raise ConflictError("Only a draft can be released. Prepare a new one.")
        if not report_is_intact(release):
            raise ConflictError("The draft was changed outside RiskMesh. Prepare a new one.")
        self._check_duties("releasing a customer's report", release.prepared_by)
        name = self._require(Customer, release.customer_id).name
        before = copy.deepcopy(release)
        release.status, release.released_by, release.released_at = "released", self.actor, _now()
        self._save(release, "UPDATE", before, f"report {release.number} released to {name}")
        return release

    def withdraw_customer_release(self, release_id: str, reason: str) -> CustomerRelease:
        """The customer can no longer fetch it. A copy it already has cannot be taken back."""
        release = self.get_customer_release(release_id)
        if release.status != "released":
            raise ConflictError("Only a released report can be withdrawn.")
        if not (reason or "").strip():
            raise ValidationError("Say why the report is withdrawn.")
        before = copy.deepcopy(release)
        release.status, release.withdrawn_by, release.withdrawn_at = "withdrawn", self.actor, _now()
        release.reason = reason.strip()
        self._save(release, "UPDATE", before, f"report {release.number} withdrawn")
        return release

    def current_customer_release(self, customer_id: str) -> Optional[CustomerRelease]:
        """What the customer can fetch now: the newest that is not a draft, unless it was withdrawn."""
        newest = next((r for r in self.customer_releases(customer_id) if r.status != "draft"), None)
        return newest if newest and newest.status == "released" else None

    def customer_release_docx(self, release_id: str, language: str = "en") -> bytes:
        r = self.get_customer_release(release_id)
        return self.customer_report_docx(r.customer_id, language, report=copy.deepcopy(r.report_data))

    def customer_release_html(self, release_id: str, language: str = "en") -> str:
        r = self.get_customer_release(release_id)
        return self.customer_report_html(r.customer_id, language, report=copy.deepcopy(r.report_data))

    # -- the customers' tokens ---------------------------------------------------------------------

    def customer_tokens(self, customer_id: Optional[str] = None) -> List[CustomerToken]:
        tokens = self.repo.list(CustomerToken, **({"customer_id": customer_id} if customer_id else {}))
        return sorted(tokens, key=lambda t: t.created_at or "", reverse=True)

    def issue_customer_token(self, customer_id: str, name: Optional[str] = None,
                             days: int = 365) -> Tuple[str, CustomerToken]:
        """Returns (token, record). The token itself is not stored and cannot be shown again."""
        customer = self._require(Customer, customer_id)
        if not isinstance(days, int) or not 1 <= days <= MAX_TOKEN_DAYS:
            raise ValidationError(f"A customer's token lasts from 1 to {MAX_TOKEN_DAYS} days.")
        token = "rmc_" + secrets.token_urlsafe(32)
        record = CustomerToken(customer_id=customer.id, token_hash=token_hash(token),
                               name=(name or "").strip()[:100] or customer.name[:100],
                               expires_at=(_moment() + timedelta(days=days)).isoformat())
        record.created_at = record.updated_at = _now()
        self.repo.save(record)
        self._audit("TOKEN", record.kind, record.id, f"token '{record.name}' for the customer {customer.name}",
                    state=customer_token_state(record))
        return token, record

    def revoke_customer_token(self, token_id: str) -> None:
        record = self._require(CustomerToken, token_id, "Token")
        if not record.revoked:
            record.revoked = True
            self.repo.save(record)
            self._audit("TOKEN", record.kind, record.id, f"token '{record.name}' of a customer revoked")

    def _revoke_customer_tokens(self, customer_id: str) -> None:
        for record in self.customer_tokens(customer_id):
            self.revoke_customer_token(record.id)

    def resolve_customer_token(self, token: Optional[str]) -> CustomerToken:
        """The working token, or AuthenticationError. The same answer whatever is wrong with it."""
        found = self.repo.list(CustomerToken, token_hash=token_hash(token)) if token else []
        record = found[0] if found else None
        if (record is None or record.revoked or not record.expires_at
                or datetime.fromisoformat(record.expires_at) < _moment()
                or self.repo.get(Customer, record.customer_id) is None):
            raise AuthenticationError("The token is not valid (any more).")
        return record

    def fetch_customer_release(self, record: CustomerToken) -> CustomerRelease:
        """What the token's customer may fetch. The first time a token fetches a release is in the audit log."""
        release = self.current_customer_release(record.customer_id)
        if release is None:
            raise NotFoundError(NOTHING_RELEASED)
        if not report_is_intact(release):   # verify_audit says so too
            raise ConflictError("The report cannot be shown: ask the one who gave you the token.")
        last = datetime.fromisoformat(record.last_used_at) if record.last_used_at else None
        if record.last_release_id != release.id or last is None or _moment() - last > timedelta(minutes=5):
            self._note_customer_fetch(record.id, release.id)
        return release

    def _note_customer_fetch(self, token_id: str, release_id: str) -> None:
        record = self._require(CustomerToken, token_id, "Token")   # read again, under the lock
        if record.revoked:
            raise AuthenticationError("The token is not valid (any more).")
        release = self.get_customer_release(release_id)
        first = record.last_release_id != release_id
        record.last_used_at, record.last_release_id = _now(), release_id
        self.repo.save(record)
        if first:
            self._audit("FETCH", release.kind, release.id,
                        f"report {release.number} fetched with the customer's token '{record.name}'")

    def check_customer_tokens(self, issued: Dict[str, Any]) -> List[Dict[str, Any]]:
        """For verify_audit(): a token the log does not know, or not as it was issued. `issued`: id -> first entry."""
        errors = []
        for t in self.repo.list(CustomerToken):
            made = issued.get(t.id)
            if made is None:
                error = "a customer's token that is not in the audit log: it was not issued by RiskMesh"
            elif made.state_hash != customer_token_state(t):
                error = "a customer's token that was changed outside RiskMesh (another customer, secret or expiry)"
            else:
                continue
            errors.append({"entity_type": t.kind, "entity_id": t.id, "error": error})
        return errors


# preparing a draft shows a customer nothing, so an editor may; the rest is for administrators
CUSTOMER_ACCESS_ADMIN = ("release_customer_report", "withdraw_customer_release", "issue_customer_token",
                         "revoke_customer_token")
CUSTOMER_ACCESS_WRITE_METHODS = (*CUSTOMER_ACCESS_ADMIN, "_store_customer_draft", "_note_customer_fetch",
                                 "_revoke_customer_tokens")
