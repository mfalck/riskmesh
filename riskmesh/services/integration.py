"""
RiskMesh next to ContractMesh and AssuranceMesh.

When [integration] names ContractMesh, it owns the suppliers, services and customers; when it names
AssuranceMesh, that owns the controls' definitions, their tests (RiskMesh's control events), the findings and
the assurance reports. RiskMesh then keeps a copy, brought up to date by `riskmesh sync`, and refuses to change
what the other application owns. What RiskMesh needs for its models stays its own and can be changed as before:
a service's redundancy, failover and outage cost, a control's effects, cost and lifetime, the risks it is on.

Without [integration] nothing here has any effect.
"""

import dataclasses
import os
import re
import uuid
from contextlib import contextmanager, suppress
from typing import Any, Dict, FrozenSet, Iterable, Iterator, List, Optional, Tuple

from ..domain.errors import ConflictError, ValidationError
from ..domain.frameworks import reference
from ..domain.models import AssuranceReport, Control, ControlEvent, Customer, Finding, Risk, Service, Supplier

ALL = frozenset({"*"})

# kind -> (owner, the fields it owns; ALL: every field)
OWNED: Dict[str, Tuple[str, FrozenSet[str]]] = {
    Supplier.kind: ("ContractMesh", ALL),
    Service.kind: ("ContractMesh", frozenset({"name", "description", "criticality", "supplier_ids", "rto_hours",
                                              "rpo_hours", "ict_service_type", "data_locations"})),
    Customer.kind: ("ContractMesh", frozenset({"name", "notes", "sector", "regulations", "critical_function", "contract_start",
                                                     "contract_end",
                                               "service_ids", "contract_value", "notification_hours", "audit_rights",
                                               "exit_support", "penalty_per_hour", "penalty_grace_hours",
                                               "penalty_cap", "penalty_annual_cap"})),
    Control.kind: ("AssuranceMesh", frozenset({"name", "description", "iso_refs", "implementation_status",
                                               "control_type", "conclusions"})),
    ControlEvent.kind: ("AssuranceMesh", ALL),
    Finding.kind: ("AssuranceMesh", ALL),
    # what RiskMesh adds to a report for its own analysis stays its own: SOC 2 criteria, the subservice suppliers
    # it knows, the bridge letter, the tested controls read from the PDF, and which of our controls do each CUEC
    AssuranceReport.kind: ("AssuranceMesh", frozenset({"name", "supplier_id", "standard", "report_type",
                                                        "period_start", "period_end", "issued_on", "auditor",
                                                        "opinion", "subservice_method",
                                                        "subservice_organisations"})),
}
NO_DESCRIPTION = "(no description in RiskMesh)"   # what AssuranceMesh's import writes for a control without one
RECORDED_HERE = "recorded in RiskMesh"            # and as who performed a test that was moved from RiskMesh
TEST_TYPES = {"REPERFORMANCE": ("TEST",), "AUTOMATED": ("TEST",), "INSPECTION": ("REVIEW", "AUDIT"),
              "OBSERVATION": ("REVIEW", "AUDIT"), "INQUIRY": ("REVIEW", "AUDIT")}
STANDARDS = {"ISAE_3402": "ISAE 3402", "ISAE_3000": "ISAE 3000", "SOC_1": "SOC 1", "SOC_2": "SOC 2", "SOC_3": "SOC 3"}
DIMENSIONS = ("DESIGN", "IMPLEMENTATION", "OPERATING_EFFECTIVENESS")   # what a control is concluded on
TOKEN_VARIABLES = {"ContractMesh": "RISKMESH_CONTRACTMESH_TOKEN", "AssuranceMesh": "RISKMESH_ASSURANCEMESH_TOKEN"}


def owned_elsewhere(contractmesh_url: Optional[str], assurancemesh_url: Optional[str]
                    ) -> Dict[str, Tuple[str, FrozenSet[str]]]:
    """What is owned by the applications that are configured."""
    on = {"ContractMesh": bool(contractmesh_url), "AssuranceMesh": bool(assurancemesh_url)}
    return {kind: owner for kind, owner in OWNED.items() if on[owner[0]]}


def _said(field: str) -> str:
    """A field's name in words: supplier_ids -> suppliers."""
    return re.sub(r"_id$", "", re.sub(r"_ids$", "s", field)).replace("_", " ")


class OwnedElsewhere:
    """Mixin for the service: refuses changes to what another application owns, except from `riskmesh sync`."""

    owned: Dict[str, Tuple[str, FrozenSet[str]]] = {}
    _syncing = False

    def check_owner(self, entity: Any, action: str, before: Any = None) -> None:
        rule = self.owned.get(getattr(entity, "kind", ""))
        if rule is None or self._syncing:
            return
        owner, fields = rule
        name = getattr(entity, "name", None) or getattr(entity, "title", None) or entity.id
        if action in ("CREATE", "DELETE"):
            raise ConflictError(f"{type(entity).__name__} '{name}' is kept in {owner}: {action.lower()} it there; "
                                "`riskmesh sync` brings it here.")
        if before is None:
            return
        changed = [f for f in (entity.field_names() if fields == ALL else fields)
                   if f not in ("updated_at", "created_at") and getattr(before, f, None) != getattr(entity, f, None)]
        if changed:
            raise ConflictError(f"Kept in {owner}: the {', '.join(_said(f) for f in changed)} of "
                                f"{type(entity).__name__} '{name}'. Change it there; `riskmesh sync` brings it here.")

    @contextmanager
    def syncing(self) -> Iterator[None]:
        saved = self._syncing
        self._syncing = True
        try:
            yield
        finally:
            self._syncing = saved


# -- sync --------------------------------------------------------------------------------------------------

def _client(base_url: str, owner: str) -> Any:
    import httpx

    from ..config import is_secure_url
    if not is_secure_url(base_url):
        raise ValidationError(f"The {owner} address must be https (http only on this computer): {base_url!r}")
    token = os.environ.get(TOKEN_VARIABLES[owner])
    if not token:
        raise ValidationError(f"Put a {owner} API token (role viewer) in {TOKEN_VARIABLES[owner]}.")
    # http is only to this computer: then no proxy is used, which would be given the token in clear text
    return httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0, follow_redirects=False,
                        trust_env=not base_url.strip().lower().startswith("http:"),
                        headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                 "User-Agent": "RiskMesh"})


def _get(client: Any, path: str, may_lack: bool = False) -> Any:
    """What the other application answers. may_lack: None when it does not have the address (an earlier version)."""
    import httpx
    try:
        r = client.get(path)
    except httpx.HTTPError as e:
        raise ValidationError(f"{client.base_url} could not be reached ({type(e).__name__}). Is it running?") from None
    if may_lack and r.status_code == 404:
        return None
    if r.status_code != 200:
        raise ValidationError(f"{client.base_url}{path} answered {r.status_code}.")
    try:
        return r.json()
    except ValueError:
        raise ValidationError(f"{client.base_url}{path} did not answer with JSON.") from None


def _source_head(client: Any) -> Optional[Dict[str, Any]]:
    """The end of the other application's audit log, when it says: which state of its data was read."""
    try:
        said = _get(client, "/api/v1/audit-log/verify")
    except ValidationError:
        return None
    return {k: said[k] for k in ("ok", "entries", "head_seq", "head_hash") if k in said} \
        if isinstance(said, dict) else None


def _reason(owner: str, head: Optional[Dict[str, Any]]) -> str:
    """Why these changes: who made them and why is in the other application's log, up to the entry named here."""
    seq = (head or {}).get("head_seq")
    return f"From {owner}" + (f", as of entry {seq} of its audit log" if seq is not None else "")


def _record(svc: Any, owner: str, client: Any, head: Optional[Dict[str, Any]], counts: Dict[str, int],
            missing: int, assured: Iterable[Dict[str, Any]] = (), moved: Iterable[Dict[str, Any]] = ()) -> None:
    """One entry in the audit log for each sync, also one that changed nothing: how fresh the copy is."""
    svc._audit("SYNC", "data", None, f"{owner}: {counts['created']} created, {counts['updated']} updated"
               + (f", {missing} no longer there" if missing else ""),
               changes={"owner": [None, owner], "address": [None, str(client.base_url)], "source": [None, head],
                        **({"controls": [None, [{k: v for k, v in x.items() if k != "name"} for x in assured]]}
                           if assured else {}),
                        **({"expected_loss": [{x["risk_id"]: round(x["before"], 2) for x in moved},
                                              {x["risk_id"]: round(x["after"], 2) for x in moved}]} if moved else {})})


def last_syncs(svc: Any) -> Dict[str, Dict[str, Any]]:
    """Each application's latest sync: when, by whom and what it brought."""
    from ..domain.models import AuditEntry
    out: Dict[str, Dict[str, Any]] = {}
    for e in sorted(svc.repo.list(AuditEntry, action="SYNC"), key=lambda e: e.seq):
        out[(e.changes or {})["owner"][1]] = {"at": e.timestamp[:19], "by": e.user_id, "details": e.details}
    return out


def _upsert(svc: Any, cls: Any, entity_id: str, fields: Dict[str, Any], counts: Dict[str, int],
            unit_id: Optional[str] = None) -> None:
    """
    Brings RiskMesh's copy up to date; only the fields the other application owns are touched. A new service
    or control is put in unit_id, RiskMesh's own field, which can be changed here afterwards.
    """
    current = svc.repo.get(cls, entity_id)
    if current is None:
        known = set(cls.field_names())
        made = {k: v for k, v in fields.items() if k in known}
        if "business_unit_id" in known and cls in (Service, Control):
            if not unit_id:
                raise ValidationError(f"{cls.__name__} '{fields.get('name')}' is new here: give the unit to put new "
                                      "services and controls in (riskmesh sync --unit); it can be changed later.")
            made["business_unit_id"] = unit_id
        svc._create(cls, id=entity_id, **made)
        counts["created"] += 1
        return
    changes = {k: v for k, v in fields.items() if getattr(current, k, None) != v}
    if changes:
        svc._update(cls, entity_id, changes)
        counts["updated"] += 1


def numbered(key: Optional[str], title: str) -> str:
    """
    A control's name with its number there first, as people refer to it: "DRI-02 Restore test". One that was moved
    from RiskMesh has no number, but a key made of its title (RM-RESTORE-TEST), which would only say it twice.
    """
    key = (key or "").strip()
    made = "RM-" + (re.sub(r"[^A-Z0-9]+", "-", title.upper()).strip("-")[:40] or "X")
    if not key or title.casefold().startswith(key.casefold()) or re.fullmatch(re.escape(made) + r"(-\d+)?", key):
        return title
    return f"{key} {title}"


def _default(cls: Any, name: str) -> Any:
    f = next(f for f in dataclasses.fields(cls) if f.name == name)
    if f.default_factory is not dataclasses.MISSING:
        return f.default_factory()
    return None if f.default is dataclasses.MISSING else f.default


def _as_there(cls: Any, there: Dict[str, Any], names: Iterable[str]) -> Dict[str, Any]:
    """These fields as the other application has them: what is empty there becomes empty here too."""
    return {k: there[k] if there[k] is not None else _default(cls, k) for k in names if k in there}


TERMS = ("service_ids", "contract_value", "notification_hours", "audit_rights", "exit_support", "penalty_per_hour",
         "penalty_grace_hours", "penalty_cap", "penalty_annual_cap")


def customer_terms(agreements: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    A customer's agreements as the one set of terms RiskMesh has per customer. With one agreement it is that
    one; with none, no terms. With more, the terms are put together so that a penalty is never understated:
    the hourly penalties are added, with the shortest grace period, and there is a cap only when every
    agreement with a penalty has one (then their sum).
    """
    if len(agreements) <= 1:
        a = agreements[0] if agreements else {}
        return {k: a[k] if a.get(k) is not None else _default(Customer, k) for k in TERMS}
    fined = [a for a in agreements if a.get("penalty_per_hour")]

    def total(name: str, among: List[Dict[str, Any]]) -> Optional[float]:
        values = [a[name] for a in among if a.get(name) is not None]
        return sum(values) if values else None

    def cap(name: str) -> Optional[float]:
        return total(name, fined) if all(a.get(name) is not None for a in fined) else None
    told = [a["notification_hours"] for a in agreements if a.get("notification_hours") is not None]
    return {"service_ids": list(dict.fromkeys(s for a in agreements for s in a.get("service_ids") or [])),
            "contract_value": total("contract_value", agreements),
            "notification_hours": min(told) if told else None,
            "audit_rights": any(a.get("audit_rights") for a in agreements),
            "exit_support": any(a.get("exit_support") for a in agreements),
            "penalty_per_hour": total("penalty_per_hour", fined),
            "penalty_grace_hours": min((a.get("penalty_grace_hours") or 0.0 for a in fined), default=None),
            "penalty_cap": cap("penalty_cap"), "penalty_annual_cap": cap("penalty_annual_cap")}


def _contract_period(agreements: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The first and last day of the contracts behind a customer's agreements; nothing when ContractMesh has none."""
    dated = [a["contract"] for a in agreements if a.get("contract")]
    starts, ends = ([d[k] for d in dated if d.get(k)] for k in ("start", "end"))
    return {**({"contract_start": min(starts)} if starts else {}),
            **({"contract_end": max(ends)} if ends and len(ends) == len(dated) else {})}


def _supplier_end(s: Dict[str, Any], notes: List[str]) -> Optional[str]:
    """When the agreement with a supplier ends: the date in the contract, if there is one; and it says when the two
    dates in ContractMesh differ."""
    own, agreed = s.get("contract_end"), s.get("contracts_until")
    if own and agreed and own != agreed:
        notes.append(f"{s['name']}: ContractMesh has two end dates, {own} on the supplier and {agreed} in the contract; "
                     "the one in the contract is used")
    return agreed or own


def _ended_contracts(client: Any, agreements: List[Dict[str, Any]]) -> Dict[str, str]:
    """The contracts behind these agreements that are expired or terminated: id -> name."""
    if not any(a.get("contract_id") for a in agreements):
        return {}
    return {c["id"]: c.get("name") or c.get("key") or c["id"]
            for p in _get(client, "/api/v1/projects") for c in _get(client, f"/api/v1/projects/{p['key']}/contracts")
            if c.get("status") in ("EXPIRED", "TERMINATED")}


def _losses(svc: Any) -> Dict[str, Tuple[str, float]]:
    """Each risk's name and expected loss a year after controls, outages included."""
    graph = svc._graph()
    return {r.id: (r.name, svc.risk_scores(r, graph)["residual"]["expected_annual_loss"]) for r in svc.repo.list(Risk)}


def _moved(before: Dict[str, Tuple[str, float]], after: Dict[str, Tuple[str, float]]) -> List[Dict[str, Any]]:
    return [{"risk_id": i, "risk": name, "before": before[i][1], "after": loss}
            for i, (name, loss) in sorted(after.items(), key=lambda x: x[1][0].lower())
            if i in before and abs(loss - before[i][1]) > max(0.01, 1e-6 * before[i][1])]


def _without_removed_backups(svc: Any, service: Dict[str, Any], notes: List[str]) -> Dict[str, Any]:
    """A supplier the service no longer has there cannot back it up here: RiskMesh's own fields that follow."""
    here = svc.repo.get(Service, service["id"])
    if here is None or "supplier_ids" not in service:
        return {}
    left = set(service["supplier_ids"] or [])

    def kept(group: List[str]) -> List[str]:
        stays = [i for i in group if i in left]
        return stays if len(stays) == len(group) or len(stays) > 1 else []   # one alone backs nothing up
    pair, groups = kept(here.redundant_supplier_ids or []), [kept(g) for g in here.redundancy_groups or []]
    changes = {"redundant_supplier_ids": pair, "redundancy_groups": [g for g in groups if g]}
    changes = {k: v for k, v in changes.items() if v != (getattr(here, k) or [])}
    if changes:
        notes.append(f"{service['name']}: a supplier that backed it up is no longer on it there, so the backup is "
                     "taken off here; an outage may now last its whole time")
    return changes


def _missing(svc: Any, there: Dict[Any, Iterable[str]], remove: bool) -> List[Dict[str, Any]]:
    """What is here but no longer in the application that owns it; deleted here when `remove`."""
    delete = {Customer: svc.delete_customer, Service: svc.delete_service, Supplier: svc.delete_supplier,
              Finding: svc.delete_finding, ControlEvent: svc.delete_control_event, Control: svc.delete_control,
              AssuranceReport: svc.delete_assurance_report}
    out = []
    for cls, ids in there.items():
        known = set(ids)
        for x in [x for x in svc.repo.list(cls) if x.id not in known]:
            if svc.repo.get(cls, x.id) is None:
                continue   # gone with what it belonged to
            out.append({"kind": cls.kind, "id": x.id, "removed": remove, "name":
                        getattr(x, "name", None) or getattr(x, "title", None) or f"{x.event_type} {x.date}"})
            if remove:
                delete[cls](x.id)
    return out


def _concluded(status: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """AssuranceMesh's status of a control as RiskMesh keeps it: by dimension, and only what is set."""
    places = [i for i in status.get("implementations") or [] if i.get("state") != "RETIRED"]
    scopes = {i.get("id"): i.get("scope") for i in places}
    out: Dict[str, Dict[str, Any]] = {}
    for name in DIMENSIONS:
        d = (status.get("dimensions") or {}).get(name)
        if not d or not d.get("conclusion"):
            continue
        assessed = d["conclusion"] != "NOT_ASSESSED"
        doubts = [code for code, on in (("FAILED_SINCE", d.get("failed_tests_since")),
                                        ("OLD_VERSION", d.get("on_current_version") is False),
                                        ("REVIEW_OVERDUE", d.get("overdue_review"))) if on]
        kept = {"assessment_id": d.get("assessment_id"), "assessed_on": d.get("assessed_on"), "period_start": d.get("period_start"),
                "period_end": d.get("period_end"), "place": scopes.get(d.get("implementation_id")),
                "not_assessed_in": [p for p in (d.get("not_assessed_in") if assessed else scopes.values()) or [] if p],
                "doubts": doubts + list(d.get("weak_basis") or []),
                **({"frequency": status.get("frequency"), "proven_until": status.get("proven_until")}
                   if name == "OPERATING_EFFECTIVENESS" and assessed else {})}
        out[name] = {"conclusion": str(d["conclusion"]), **{k: v for k, v in kept.items() if v}}
    return out


def _person_id(svc: Any, name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    from ..domain.models import Person
    found = [p for p in svc.repo.list(Person) if p.name.strip().casefold() == name.strip().casefold()]
    return found[0].id if len(found) == 1 else None


def sync_status(svc: Any, contractmesh_url: Optional[str], assurancemesh_url: Optional[str],
                now: Optional[str] = None) -> List[Dict[str, Any]]:
    """For each configured application: when RiskMesh last fetched from it, by whom, and how many days ago
    (None: never). A copy is only as fresh as this, whether or not the sync changed anything."""
    from datetime import datetime, timezone
    last = last_syncs(svc)
    today = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
    out = []
    for name, url in (("ContractMesh", contractmesh_url), ("AssuranceMesh", assurancemesh_url)):
        if not url:
            continue
        seen = last.get(name)
        days = None
        if seen:
            at = datetime.fromisoformat(seen["at"]).replace(tzinfo=timezone.utc)
            days = max(0, (today - at).days)
        out.append({"app": name, "address": url, "at": seen["at"] if seen else None,
                    "by": seen["by"] if seen else None, "details": seen["details"] if seen else None,
                    "days_ago": days})
    return out


def describe_sync(row: Dict[str, Any]) -> str:
    if row["at"] is None:
        return f"{row['app']}: never synced"
    ago = "today" if row["days_ago"] == 0 else "1 day ago" if row["days_ago"] == 1 else f"{row['days_ago']} days ago"
    return f"{row['app']}: synced {row['at'][:16].replace('T', ' ')} UTC ({ago}) by {row['by']}"


class _Previewed(Exception):
    """Raised at the end of a sync that is only tried, so that nothing of it is kept."""


def _as_one(svc: Any, work: Any, preview: bool) -> None:
    def tried() -> None:
        work()
        raise _Previewed
    if not preview:
        svc.as_one_change(work)
        return
    with suppress(_Previewed):
        svc.as_one_change(tried)


def sync(svc: Any, contractmesh_url: Optional[str], assurancemesh_url: Optional[str],
         clients: Optional[Dict[str, Any]] = None, unit_id: Optional[str] = None,
         remove_missing: bool = False, preview: bool = False) -> Dict[str, Any]:
    """
    Pulls what the configured applications own into RiskMesh, in one transaction per application: all of it
    or, if anything is refused, nothing. New services and controls go in unit_id (a name, a number or an id). Per application
    the report has the number created and updated and, when there are any, `moved` (risks whose expected loss
    changed), `missing` (what is here but no longer there: deleted only with remove_missing), `controls` (those whose
    effect counts now and did not, or the other way round, see services/effectiveness.py) and `notes`. preview: the
    same report, and nothing is kept.

    The sync has one correlation id (the request's, or a new one), sent to the other applications and kept in
    the audit entries here, so its calls can be followed in all three logs. The person who syncs is named to
    them in X-On-Behalf-Of.
    """
    saved = svc.correlation_id
    svc.correlation_id = saved or str(uuid.uuid4())
    try:
        return _pull(svc, contractmesh_url, assurancemesh_url, clients or {}, unit_id, remove_missing, preview)
    finally:
        svc.correlation_id = saved


def _identify(client: Any, svc: Any) -> Any:
    """The headers that tell the other application which action this is, and whom RiskMesh acts for."""
    headers = getattr(client, "headers", None)
    if headers is not None:
        headers["X-Correlation-ID"] = svc.correlation_id
        if svc.actor and svc.actor not in ("system", "anonymous"):
            # httpx takes only ASCII text in a header unless told otherwise. The receivers read it as Latin-1
            # (Starlette), which has the letters of Western European names; any other letter becomes "?"
            headers.encoding = "latin-1"
            headers["X-On-Behalf-Of"] = svc.actor[:200].encode("latin-1", "replace").decode("latin-1")
        else:
            headers.pop("X-On-Behalf-Of", None)
    return client


def _pull(svc: Any, contractmesh_url: Optional[str], assurancemesh_url: Optional[str], clients: Dict[str, Any],
          unit_id: Optional[str], remove_missing: bool, preview: bool) -> Dict[str, Any]:
    if unit_id:
        named, unit_id = unit_id, svc.find_unit(unit_id)
        if unit_id not in {u.id for u in svc._open_units()}:
            raise ValidationError(f"The unit {named!r} is closed: give one that is open.")
    report: Dict[str, Any] = {}
    if contractmesh_url:
        c = _identify(clients.get("ContractMesh") or _client(contractmesh_url, "ContractMesh"), svc)
        counts: Dict[str, Any] = {"created": 0, "updated": 0}
        suppliers, services = _get(c, "/api/v1/suppliers"), _get(c, "/api/v1/services")
        customers, agreements = _get(c, "/api/v1/customers"), _get(c, "/api/v1/agreements")
        head_c = _source_head(c)

        ended = _ended_contracts(c, agreements)
        in_force = [a for a in agreements if a.get("contract_id") not in ended]
        names = {cu["id"]: cu["name"] for cu in customers}
        notes = [f"{names.get(a.get('customer_id'), 'A customer')}: the agreement under '{ended[a['contract_id']]}' "
                 "is left out, as the contract has ended" for a in agreements if a.get("contract_id") in ended]
        missing: List[Dict[str, Any]] = []

        def pull_contractmesh() -> None:
            for s in suppliers:
                _upsert(svc, Supplier, s["id"], {
                    "name": s["name"], "company_number": s.get("company_number"), "lei": s.get("lei"),
                    "description": s.get("notes"), "tier": s.get("tier") or "STANDARD", "country": s.get("country"),
                    "parent_company": s.get("parent_company"),
                    "processes_personal_data": bool(s.get("processes_personal_data")),
                    "data_locations": s.get("data_locations") or [], "certifications": s.get("certifications") or [],
                    "subcontractor_ids": s.get("subcontractor_ids") or [], "contract_start": s.get("contract_start"),
                    "contract_end": _supplier_end(s, notes), "next_review": s.get("next_review"),
                    "exit_plan": s.get("exit_plan"), "exit_weeks": s.get("exit_weeks"),
                    "exit_cost": s.get("exit_cost"), "exit_alternative": s.get("exit_alternative"),
                    "exit_tested": s.get("exit_tested")}, counts)
            for s in services:
                _upsert(svc, Service, s["id"], {**_as_there(Service, s, sorted(OWNED[Service.kind][1])),
                                                **_without_removed_backups(svc, s, notes)}, counts, unit_id)
            for cu in customers:
                mine = [a for a in in_force if a.get("customer_id") == cu["id"]]
                if sum(1 for a in mine if a.get("penalty_per_hour")) > 1:
                    notes.append(f"{cu['name']}: has more than one agreement with a penalty. RiskMesh has one set of "
                                 "terms per customer, so they are added up: an upper bound")
                fields = _as_there(Customer, cu, ("name", "notes", "sector", "regulations", "critical_function"))
                _upsert(svc, Customer, cu["id"], {**fields, **customer_terms(mine), **_contract_period(mine)}, counts)
            missing.extend(_missing(svc, {Customer: [x["id"] for x in customers], Service: [x["id"] for x in services],
                                          Supplier: [x["id"] for x in suppliers]}, remove_missing))
            _record(svc, "ContractMesh", c, head_c, counts, len(missing))
            after.update(_losses(svc))
        before = _losses(svc)
        after: Dict[str, Tuple[str, float]] = {}
        with svc.syncing(), svc.context(source="sync:contractmesh", reason=_reason("ContractMesh", head_c)):
            _as_one(svc, pull_contractmesh, preview)
        counts.update({k: v for k, v in (("moved", _moved(before, after)), ("missing", missing),
                                         ("notes", notes)) if v})
        report["ContractMesh"] = counts
    if assurancemesh_url:
        a = _identify(clients.get("AssuranceMesh") or _client(assurancemesh_url, "AssuranceMesh"), svc)
        counts = {"created": 0, "updated": 0}
        gone: List[Dict[str, Any]] = []
        controls = _get(a, "/api/v1/controls")
        findings = _get(a, "/api/v1/findings")
        reports = [r for r in _get(a, "/api/v1/reports")
                   if (r.get("subject") or {}).get("type") == "supplier"]   # RiskMesh's reports are on suppliers
        details = {c["id"]: _get(a, f"/api/v1/controls/{c['id']}") for c in controls}
        # the conclusions on each control; those read before stay when this version does not serve them
        statuses = _get(a, "/api/v1/controls/status", may_lack=True)
        said = {x["control"]["id"]: _concluded(x) for x in statuses or []}
        told = ["This AssuranceMesh does not say what it has concluded on the controls, so nothing here follows whether "
                "they work: upgrade it"] if statuses is None and controls else []
        assured: List[Dict[str, Any]] = []
        head = _source_head(a)

        def pull_assurancemesh() -> None:
            for c in controls:
                d = details[c["id"]]
                versions = d.get("versions") or [{}]
                states = {i.get("state") for i in d.get("implementations") or []}
                status = next((s for s in ("IMPLEMENTED", "IN_PROGRESS", "PLANNED", "RETIRED") if s in states),
                              "PLANNED")
                if status == "IMPLEMENTED" and states - {"IMPLEMENTED", "RETIRED"}:
                    status = "IN_PROGRESS"             # in place in some of its places only
                if c.get("state") == "RETIRED":            # whatever its implementations still say
                    status = "RETIRED"
                refs = list(dict.fromkeys(x for r in c.get("framework_refs") or []
                                          if (x := reference(r.get("framework"), r.get("ref")))))
                description = versions[-1].get("description")
                _upsert(svc, Control, c["id"], {"name": numbered(c.get("key"), c["title"]),
                                                "description": None if description == NO_DESCRIPTION else description,
                                                "iso_refs": refs, "implementation_status": status,
                                                **({"control_type": c["kind"]} if c.get("kind") else {}),
                                                **({"conclusions": said[c["id"]]} if c["id"] in said else {})}, counts,
                        unit_id)
                places = {i["id"]: i for i in d.get("implementations") or [] if i.get("id")}
                for t in d.get("tests") or []:
                    place = places.get(t.get("implementation_id") or "")
                    types = TEST_TYPES.get(t.get("method"), ("REVIEW",))
                    known = svc.repo.get(ControlEvent, t["id"])
                    # a test moved from RiskMesh: AssuranceMesh was not given how it was done and has stand-ins
                    # (a method, a dimension, no sample), so what is recorded here stays
                    how = {} if t.get("performed_by") == RECORDED_HERE else {
                        "tester": t.get("performed_by"),
                        "method": (t.get("method") or "").replace("_", " ").lower() or None,
                        "sample_size": t.get("sample_size"),
                        # none counted without a sample: AssuranceMesh then says 0, which is not a result
                        "exceptions": t.get("exceptions") if t.get("sample_size") is not None else None,
                        "dimension": t.get("dimension"),
                        "evidence": ", ".join(t.get("evidence_ids") or []) or None}
                    _upsert(svc, ControlEvent, t["id"], {
                        "control_id": c["id"], "date": t.get("performed_on"),   # an AUDIT stays an AUDIT
                        "event_type": known.event_type if known and known.event_type in types else types[0],
                        "status": {"PASSED": "PASSED", "FAILED": "FAILED", "PASSED_WITH_EXCEPTIONS": "PARTIAL"}.get(
                            t.get("result"), "IN_PROGRESS"),
                        "description": t.get("description"), "place_id": place["id"] if place else None,
                        "place": place.get("scope") if place else None,
                        "place_retired": bool(place and place.get("state") == "RETIRED"), **how}, counts)
            subjects = {r["id"]: r for r in reports}
            here = {s.id for s in svc.repo.list(Supplier)}
            for f in findings:
                on = subjects.get(f.get("report_id") or "")   # a finding from a report is on the report's supplier
                accepted = (f.get("acceptance") or {}) if f.get("state") == "RISK_ACCEPTED" else {}
                _upsert(svc, Finding, f["id"], {
                    "title": f["title"], "description": f.get("description"), "control_id": f.get("control_id"),
                    "test_id": f.get("test_id"),
                    "supplier_id": on["subject"]["id"] if on and on["subject"]["id"] in here else None,
                    "report_name": on["title"] if on else None,
                    "report_year": int(on["period_end"][:4]) if on and on.get("period_end") else None,
                    "severity": f.get("severity"), "reference": f.get("key"),
                    "status": {"OPEN": "OPEN", "IN_REMEDIATION": "IN_PROGRESS", "REMEDIATED": "IN_PROGRESS",
                               "VERIFIED": "CLOSED", "CLOSED": "CLOSED", "RISK_ACCEPTED": "ACCEPTED"}.get(
                                   f.get("state"), "OPEN"),
                    "source_type": {"EXTERNAL_AUDIT": "AUDIT", "ASSURANCE_REPORT": "ISAE3402",
                                    "PENETRATION_TEST": "PENTEST", "INTERNAL_AUDIT": "INTERNAL"}.get(
                                        f.get("source"), "OTHER"),
                    "found_at": f.get("found_on"), "due_at": f.get("due"), "closed_at": f.get("closed_on"),
                    "owner_id": _person_id(svc, f.get("owner")),
                    "owner_name": None if _person_id(svc, f.get("owner")) else f.get("owner"),
                    "accepted_on": accepted.get("decided_on"), "accepted_by": accepted.get("decided_by"),
                    "accepted_until": accepted.get("until"),
                    "acceptance_reason": accepted.get("justification")}, counts)
            for r in reports:
                if r["subject"]["id"] not in {s.id for s in svc.repo.list(Supplier)}:
                    continue    # a supplier RiskMesh does not have (yet): comes with the next sync of ContractMesh
                known_report = svc.repo.get(AssuranceReport, r["id"])
                kept = known_report.cuecs if known_report else []
                ours = {c["text"]: c.get("control_ids") or [] for c in kept}
                by_id = {c["id"]: c.get("control_ids") or [] for c in kept if c.get("id")}
                # with its id there, a link stays when the text is corrected; an AssuranceMesh from before has none
                asked = r.get("user_entity_refs") or [{"text": t} for t in r.get("user_entity_controls") or []]
                left_out = [x.strip() for x in (r.get("carve_outs") or "").split(";") if x.strip()]
                registered = {x.name.strip().casefold(): x.id for x in svc.repo.list(Supplier)}
                tested = known_report.controls if known_report else []
                excepted: Dict[str, Any] = {}
                if all(c.get("from") == "AssuranceMesh" for c in tested):   # none read from the PDF here
                    # it says which controls had exceptions, not how many: at least one, and no rate is worked out
                    excepted = {"controls": [
                        {"reference": x.get("control"), "control": x.get("control"), "result": x.get("text"),
                         "deviations": 1, "sample": None, "from": "AssuranceMesh"} for x in r.get("exceptions") or []]}
                _upsert(svc, AssuranceReport, r["id"], {
                    "name": r["title"], "supplier_id": r["subject"]["id"],
                    "standard": STANDARDS.get(r.get("kind"), "OTHER"),
                    "report_type": {"TYPE_1": "1", "TYPE_2": "2"}.get(r.get("report_type")),
                    "period_start": r.get("period_start"), "period_end": r.get("period_end"),
                    "issued_on": r.get("issued"), "auditor": r.get("issuer"),
                    "opinion": (r.get("opinion") or "").lower() if r.get("opinion") in
                    ("UNQUALIFIED", "QUALIFIED", "ADVERSE", "DISCLAIMER") else None,
                    "subservice_method": "carve-out" if r.get("carve_outs") else None,
                    "subservice_organisations": [x for x in left_out if x.casefold() not in registered],
                    "subservice_supplier_ids": [registered[x.casefold()] for x in left_out if x.casefold() in registered],
                    "cuecs": [{**({"id": x["id"]} if x.get("id") else {}), "text": x["text"],
                               "control_ids": by_id.get(x.get("id"), ours.get(x["text"], []))} for x in asked],
                    **excepted}, counts)
            gone.extend(_missing(svc, {
                Finding: [x["id"] for x in findings], AssuranceReport: [x["id"] for x in reports],
                ControlEvent: [t["id"] for d in details.values() for t in d.get("tests") or []],
                Control: [x["id"] for x in controls]}, remove_missing))
            if statuses is not None:
                assured.extend(svc.follow_assurance())
            then.update(_losses(svc))
            _record(svc, "AssuranceMesh", a, head, counts, len(gone), assured, _moved(before, then))
        before = _losses(svc)
        then: Dict[str, Tuple[str, float]] = {}
        with svc.syncing(), svc.context(source="sync:assurancemesh", reason=_reason("AssuranceMesh", head)):
            _as_one(svc, pull_assurancemesh, preview)
        # (before its conclusions were read it counted; no longer in place it does not)
        turned = [x for x in assured if (1.0 if x["factor_before"] is None else x["factor_before"]) != (x["factor"] or 0.0)]
        counts.update({k: v for k, v in (("moved", _moved(before, then)), ("missing", gone), ("controls", turned),
                                         ("notes", told)) if v})
        report["AssuranceMesh"] = counts
    return report


def describe(owned: Dict[str, Tuple[str, FrozenSet[str]]]) -> List[str]:
    return [f"{kind}: {owner} ({'all fields' if fields == ALL else ', '.join(sorted(fields))})"
            for kind, (owner, fields) in sorted(owned.items())]
