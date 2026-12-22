"""
RiskMesh next to ContractMesh and AssuranceMesh.

When [integration] names ContractMesh, it owns the suppliers, services and customers; when it names
AssuranceMesh, that owns the controls' definitions, their tests (RiskMesh's control events), the findings and
the assurance reports. RiskMesh then keeps a copy, brought up to date by `riskmesh sync`, and refuses to change
what the other application owns. What RiskMesh needs for its models stays its own and can be changed as before:
a service's redundancy, failover and outage cost, a control's effects, cost and lifetime, the risks it is on.

Without [integration] nothing here has any effect.
"""

import os
from contextlib import contextmanager
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Tuple

from ..domain.errors import ConflictError, ValidationError
from ..domain.models import AssuranceReport, Control, ControlEvent, Customer, Finding, Service, Supplier

ALL = frozenset({"*"})

# kind -> (owner, the fields it owns; ALL: every field)
OWNED: Dict[str, Tuple[str, FrozenSet[str]]] = {
    Supplier.kind: ("ContractMesh", ALL),
    Service.kind: ("ContractMesh", frozenset({"name", "description", "criticality", "supplier_ids", "rto_hours",
                                              "rpo_hours", "ict_service_type", "data_locations"})),
    Customer.kind: ("ContractMesh", frozenset({"name", "notes", "sector", "regulations", "critical_function",
                                               "service_ids", "contract_value", "notification_hours", "audit_rights",
                                               "exit_support", "penalty_per_hour", "penalty_grace_hours",
                                               "penalty_cap", "penalty_annual_cap"})),
    Control.kind: ("AssuranceMesh", frozenset({"name", "description", "iso_refs", "implementation_status"})),
    ControlEvent.kind: ("AssuranceMesh", ALL),
    Finding.kind: ("AssuranceMesh", ALL),
    # what RiskMesh adds to a report for its own analysis stays its own: SOC 2 criteria, the subservice suppliers
    # it knows, the bridge letter, the tested controls read from the PDF
    AssuranceReport.kind: ("AssuranceMesh", frozenset({"name", "supplier_id", "standard", "report_type",
                                                        "period_start", "period_end", "issued_on", "auditor",
                                                        "opinion", "subservice_method", "subservice_organisations",
                                                        "cuecs"})),
}
NO_DESCRIPTION = "(no description in RiskMesh)"   # what AssuranceMesh's import writes for a control without one
TEST_TYPES = {"REPERFORMANCE": ("TEST",), "AUTOMATED": ("TEST",), "INSPECTION": ("REVIEW", "AUDIT"),
              "OBSERVATION": ("REVIEW", "AUDIT"), "INQUIRY": ("REVIEW", "AUDIT")}
STANDARDS = {"ISAE_3402": "ISAE 3402", "ISAE_3000": "ISAE 3000", "SOC_1": "SOC 1", "SOC_2": "SOC 2", "SOC_3": "SOC 3"}
TOKEN_VARIABLES = {"ContractMesh": "RISKMESH_CONTRACTMESH_TOKEN", "AssuranceMesh": "RISKMESH_ASSURANCEMESH_TOKEN"}


def owned_elsewhere(contractmesh_url: Optional[str], assurancemesh_url: Optional[str]
                    ) -> Dict[str, Tuple[str, FrozenSet[str]]]:
    """What is owned by the applications that are configured."""
    on = {"ContractMesh": bool(contractmesh_url), "AssuranceMesh": bool(assurancemesh_url)}
    return {kind: owner for kind, owner in OWNED.items() if on[owner[0]]}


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
            raise ConflictError(f"{', '.join(changed)} of {type(entity).__name__} '{name}' are kept in {owner}: "
                                "change them there; `riskmesh sync` brings them here.")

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
    return httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0, follow_redirects=False,
                        headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                 "User-Agent": "RiskMesh"})


def _get(client: Any, path: str) -> Any:
    import httpx
    try:
        r = client.get(path)
    except httpx.HTTPError as e:
        raise ValidationError(f"{client.base_url} could not be reached ({type(e).__name__}). Is it running?") from None
    if r.status_code != 200:
        raise ValidationError(f"{client.base_url}{path} answered {r.status_code}.")
    try:
        return r.json()
    except ValueError:
        raise ValidationError(f"{client.base_url}{path} did not answer with JSON.") from None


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


def _person_id(svc: Any, name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    from ..domain.models import Person
    found = [p for p in svc.repo.list(Person) if p.name == name]
    return found[0].id if found else None


def sync(svc: Any, contractmesh_url: Optional[str], assurancemesh_url: Optional[str],
         clients: Optional[Dict[str, Any]] = None, unit_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Pulls what the configured applications own into RiskMesh, in one transaction per application: all of it
    or, if anything is refused, nothing. New services and controls go in unit_id.
    """
    if unit_id:
        from ..domain.models import BusinessUnit
        if svc.repo.get(BusinessUnit, unit_id) is None:
            raise ValidationError(f"There is no unit {unit_id!r} (riskmesh unit list).")
    clients = clients or {}
    report: Dict[str, Any] = {}
    if contractmesh_url:
        c = clients.get("ContractMesh") or _client(contractmesh_url, "ContractMesh")
        counts = {"created": 0, "updated": 0}
        suppliers, services = _get(c, "/api/v1/suppliers"), _get(c, "/api/v1/services")
        customers, agreements = _get(c, "/api/v1/customers"), _get(c, "/api/v1/agreements")

        def pull_contractmesh() -> None:
            for s in suppliers:
                _upsert(svc, Supplier, s["id"], {
                    "name": s["name"], "company_number": s.get("company_number"), "lei": s.get("lei"),
                    "description": s.get("notes"), "tier": s.get("tier") or "STANDARD", "country": s.get("country"),
                    "parent_company": s.get("parent_company"),
                    "processes_personal_data": bool(s.get("processes_personal_data")),
                    "data_locations": s.get("data_locations") or [], "certifications": s.get("certifications") or [],
                    "subcontractor_ids": s.get("subcontractor_ids") or [], "contract_start": s.get("contract_start"),
                    "contract_end": s.get("contract_end"), "next_review": s.get("next_review"),
                    "exit_plan": s.get("exit_plan"), "exit_weeks": s.get("exit_weeks"),
                    "exit_cost": s.get("exit_cost"), "exit_alternative": s.get("exit_alternative"),
                    "exit_tested": s.get("exit_tested")}, counts)
            for s in services:
                _upsert(svc, Service, s["id"], {k: s.get(k) for k in OWNED[Service.kind][1]
                                                if k in s and s.get(k) is not None}, counts, unit_id)
            by_customer = {a["customer_id"]: a for a in agreements if a.get("customer_id")}
            for cu in customers:
                a = by_customer.get(cu["id"], {})
                fields = {k: cu.get(k) for k in ("name", "notes", "sector", "regulations", "critical_function")
                          if cu.get(k) is not None}
                fields.update({k: a[k] for k in ("service_ids", "contract_value", "notification_hours", "audit_rights",
                                                 "exit_support", "penalty_per_hour", "penalty_grace_hours",
                                                 "penalty_cap", "penalty_annual_cap") if a.get(k) is not None})
                _upsert(svc, Customer, cu["id"], fields, counts)
        with svc.syncing(), svc.context(source="sync:contractmesh", reason="From ContractMesh"):
            svc.as_one_change(pull_contractmesh)
        report["ContractMesh"] = counts
    if assurancemesh_url:
        a = clients.get("AssuranceMesh") or _client(assurancemesh_url, "AssuranceMesh")
        counts = {"created": 0, "updated": 0}
        controls = _get(a, "/api/v1/controls")
        findings = _get(a, "/api/v1/findings")
        reports = [r for r in _get(a, "/api/v1/reports")
                   if (r.get("subject") or {}).get("type") == "supplier"]   # RiskMesh's reports are on suppliers
        details = {c["id"]: _get(a, f"/api/v1/controls/{c['id']}") for c in controls}

        def pull_assurancemesh() -> None:
            for c in controls:
                d = details[c["id"]]
                versions = d.get("versions") or [{}]
                states = {i.get("state") for i in d.get("implementations") or []}
                status = next((s for s in ("IMPLEMENTED", "IN_PROGRESS", "PLANNED", "RETIRED") if s in states),
                              "PLANNED")
                if c.get("state") == "RETIRED":            # whatever its implementations still say
                    status = "RETIRED"
                refs = [r["ref"] for r in c.get("framework_refs") or [] if r.get("framework") == "ISO/IEC 27001"]
                description = versions[-1].get("description")
                _upsert(svc, Control, c["id"], {"name": c["title"],
                                                "description": None if description == NO_DESCRIPTION else description,
                                                "iso_refs": refs, "implementation_status": status}, counts,
                        unit_id)
                for t in d.get("tests") or []:
                    types = TEST_TYPES.get(t.get("method"), ("REVIEW",))
                    known = svc.repo.get(ControlEvent, t["id"])
                    _upsert(svc, ControlEvent, t["id"], {
                        "control_id": c["id"], "date": t.get("performed_on"),   # an AUDIT stays an AUDIT
                        "event_type": known.event_type if known and known.event_type in types else types[0],
                        "status": {"PASSED": "PASSED", "FAILED": "FAILED", "PASSED_WITH_EXCEPTIONS": "PARTIAL"}.get(
                            t.get("result"), "IN_PROGRESS"),
                        "description": t.get("description")}, counts)
            for f in findings:
                _upsert(svc, Finding, f["id"], {
                    "title": f["title"], "description": f.get("description"), "control_id": f.get("control_id"),
                    "severity": f.get("severity"), "reference": f.get("key"),
                    "status": {"OPEN": "OPEN", "IN_REMEDIATION": "IN_PROGRESS", "REMEDIATED": "IN_PROGRESS",
                               "VERIFIED": "CLOSED", "CLOSED": "CLOSED", "RISK_ACCEPTED": "ACCEPTED"}.get(
                                   f.get("state"), "OPEN"),
                    "source_type": {"EXTERNAL_AUDIT": "AUDIT", "ASSURANCE_REPORT": "ISAE3402",
                                    "PENETRATION_TEST": "PENTEST", "INTERNAL_AUDIT": "INTERNAL"}.get(
                                        f.get("source"), "OTHER"),
                    "found_at": f.get("found_on"), "due_at": f.get("due"), "closed_at": f.get("closed_on"),
                    "owner_id": _person_id(svc, f.get("owner"))}, counts)
            for r in reports:
                if r["subject"]["id"] not in {s.id for s in svc.repo.list(Supplier)}:
                    continue    # a supplier RiskMesh does not have (yet): comes with the next sync of ContractMesh
                _upsert(svc, AssuranceReport, r["id"], {
                    "name": r["title"], "supplier_id": r["subject"]["id"],
                    "standard": STANDARDS.get(r.get("kind"), "OTHER"),
                    "report_type": {"TYPE_1": "1", "TYPE_2": "2"}.get(r.get("report_type")),
                    "period_start": r.get("period_start"), "period_end": r.get("period_end"),
                    "issued_on": r.get("issued"), "auditor": r.get("issuer"),
                    "opinion": (r.get("opinion") or "").lower() if r.get("opinion") in
                    ("UNQUALIFIED", "QUALIFIED", "ADVERSE", "DISCLAIMER") else None,
                    "subservice_method": "carve-out" if r.get("carve_outs") else None,
                    "subservice_organisations": [x.strip() for x in (r.get("carve_outs") or "").split(";")
                                                 if x.strip()],
                    "cuecs": [{"text": t, "control_ids": []} for t in r.get("user_entity_controls") or []]}, counts)
        with svc.syncing(), svc.context(source="sync:assurancemesh", reason="From AssuranceMesh"):
            svc.as_one_change(pull_assurancemesh)
        report["AssuranceMesh"] = counts
    return report


def describe(owned: Dict[str, Tuple[str, FrozenSet[str]]]) -> List[str]:
    return [f"{kind}: {owner} ({'all fields' if fields == ALL else ', '.join(sorted(fields))})"
            for kind, (owner, fields) in sorted(owned.items())]
