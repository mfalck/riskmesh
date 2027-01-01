"""
Third-party risk: our suppliers, the services we deliver and the customers
that use them, and how they depend on each other.

    supplier (and its subcontractors) -> service -> customer

The questions this answers are "who is hit if supplier X or service Y fails",
"what does customer Z depend on" (incl. fourth parties, as DORA customers ask)
and "where is the dependency concentrated". Findings flag what a NIS2/DORA
review would ask about: overdue reviews, contracts running out, critical
suppliers without an exit plan, and so on.
"""

import math
from collections import defaultdict
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple, Union

from ..domain import analytic, common_failure, consequences, risk_model
from ..domain.compound import add_up
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import (
    REGULATIONS,
    SERVICE_CRITICALITIES,
    SUPPLIER_TIERS,
    AssuranceReport,
    Control,
    Customer,
    Risk,
    Service,
    Supplier,
)
from .core import ServiceCore

CONTRACT_WARNING_DAYS = 90
# a finding about a service and the customers whose critical function it supports (customer_ids)
CRITICAL_FUNCTION_NOT_RATED = "critical-function-not-rated"


class ThirdParty(ServiceCore):
    """Mixin for RiskService (uses _create/_update/_delete/_require/repo)."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        @staticmethod
        def _apply_driver_levels(d: Dict[str, Any], links: List[Dict[str, Any]]) -> Dict[str, Any]: ...
        def _delete_observations_at(self, field: str, value: str) -> None: ...
        def _revoke_customer_tokens(self, customer_id: str) -> None: ...
        def _driver_links(self, levels: Optional[Dict[str, float]] = None) -> Dict[str, List[Dict[str, Any]]]: ...
        def _failure_links(self, leave_out: FrozenSet[str] = frozenset()) -> Dict[str, Dict[str, Any]]: ...
        def _shared_links(self, leave_out: FrozenSet[str] = frozenset(), degree: Optional[float] = None
                          ) -> Dict[str, Dict[str, Any]]: ...
        def _apply_shared(self, d: Dict[str, Any], risk: Risk, shared: Dict[str, Any]) -> Dict[str, Any]: ...
        @staticmethod
        def _lei(entity) -> None: ...
        def risk_scores(self, risk: Risk, graph: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...


    # -- validation (called from RiskService._validate) --------------------------------

    def _validate_third_party(self, e) -> None:
        if isinstance(e, Supplier):
            self._name(e, "Supplier")
            self._enum(e.tier, SUPPLIER_TIERS, "tier")
            for f in ("contract_start", "contract_end", "next_review", "exit_tested"):
                if getattr(e, f):
                    self._date(getattr(e, f), f)
            self._non_negative(e.exit_weeks, "exit_weeks")
            self._non_negative(e.exit_cost, "exit_cost")
            e.exit_alternative = (str(e.exit_alternative).strip() or None) if e.exit_alternative else None
            if (e.exit_weeks is not None or e.exit_alternative or e.exit_tested) and not e.exit_plan:
                e.exit_plan = True   # its details say there is one
            e.subcontractor_ids = list(dict.fromkeys(e.subcontractor_ids or []))
            if e.id in e.subcontractor_ids:
                raise ValidationError("A supplier cannot be its own subcontractor.")
            e.data_locations = [str(x).strip() for x in e.data_locations or [] if str(x).strip()]
            e.certifications = [str(x).strip() for x in e.certifications or [] if str(x).strip()]
            self._lei(e)
        elif isinstance(e, Service):
            self._name(e, "Service")
            self._enum(e.criticality, SERVICE_CRITICALITIES, "criticality")
            self._non_negative(e.rto_hours, "rto_hours")
            self._non_negative(e.rpo_hours, "rpo_hours")
            self._non_negative(e.outage_cost_per_hour, "outage_cost_per_hour")
            e.asset_ids = list(dict.fromkeys(e.asset_ids or []))
            e.supplier_ids = list(dict.fromkeys(e.supplier_ids or []))
            e.redundant_supplier_ids = list(dict.fromkeys(e.redundant_supplier_ids or []))
            if set(e.redundant_supplier_ids) - set(e.supplier_ids):
                raise ValidationError(f"Service '{e.name}': the suppliers that back each other up must be among "
                                      "its suppliers.")
            if len(e.redundant_supplier_ids) == 1:
                raise ValidationError(f"Service '{e.name}': a supplier can only be backed up by another one; give "
                                      "at least two that back each other up.")
            e.redundancy_groups = [list(dict.fromkeys(g)) for g in (e.redundancy_groups or []) if g]
            seen: Set[str] = set()
            for group in self._redundancy_groups(e):
                if len(group) < 2:
                    raise ValidationError(f"Service '{e.name}': each group of suppliers that back each other up "
                                          "needs at least two.")
                if set(group) - set(e.supplier_ids):
                    raise ValidationError(f"Service '{e.name}': the suppliers that back each other up must be "
                                          "among its suppliers.")
                if seen & set(group):
                    raise ValidationError(f"Service '{e.name}': a supplier can be in only one group of suppliers "
                                          "that back each other up.")
                seen |= set(group)
            self._non_negative(e.failover_hours, "failover_hours")
            if e.failover_failure is not None and (isinstance(e.failover_failure, bool) or not isinstance(
                    e.failover_failure, (int, float)) or not 0 <= float(e.failover_failure) <= 1):
                raise ValidationError(f"Service '{e.name}': failover_failure is a chance from 0 to 1.")
            if e.tolerance_hours is not None and (isinstance(e.tolerance_hours, bool) or not isinstance(
                    e.tolerance_hours, (int, float)) or not 0 < float(e.tolerance_hours) < 1e6):
                raise ValidationError(f"Service '{e.name}': the tolerance is the hours it may be down, above 0.")
            if e.tolerance_probability is not None:
                if isinstance(e.tolerance_probability, bool) or not isinstance(e.tolerance_probability, (int, float)) \
                        or not 0 < float(e.tolerance_probability) < 1:
                    raise ValidationError(f"Service '{e.name}': the accepted chance of an outage beyond the "
                                          "tolerance is between 0 and 1 a year.")
                if e.tolerance_hours is None:
                    raise ValidationError(f"Service '{e.name}': an accepted chance needs the tolerance in hours.")
            e.data_locations = [str(x).strip() for x in e.data_locations or [] if str(x).strip()]
        elif isinstance(e, Customer):
            self._name(e, "Customer")
            e.regulations = list(dict.fromkeys(e.regulations or []))
            for r in e.regulations:
                self._enum(r, REGULATIONS, "regulations")
            for f in ("contract_start", "contract_end"):
                if getattr(e, f):
                    self._date(getattr(e, f), f)
            self._non_negative(e.contract_value, "contract_value")
            self._non_negative(e.notification_hours, "notification_hours")
            for f in ("penalty_per_hour", "penalty_grace_hours", "penalty_cap", "penalty_annual_cap"):
                self._non_negative(getattr(e, f), f)
            e.service_ids = list(dict.fromkeys(e.service_ids or []))

    # -- suppliers --------------------------------------------------------------------------

    def create_supplier(self, name: str, **optional: Any) -> Supplier:
        return self._create(Supplier, name=name, **optional)

    def get_supplier(self, supplier_id: str) -> Supplier:
        return self._require(Supplier, supplier_id, "Supplier")

    def list_suppliers(self, tier: Optional[str] = None) -> List[Supplier]:
        return sorted(self.repo.list(Supplier, **({"tier": tier} if tier else {})), key=lambda s: s.name)

    def update_supplier(self, supplier_id: str, **changes: Any) -> Supplier:
        return self._update(Supplier, supplier_id, changes)

    def delete_supplier(self, supplier_id: str) -> None:
        """Removes it from services, risks and other suppliers' subcontractor lists; its observations go with it."""
        self.get_supplier(supplier_id)
        self._delete_observations_at("supplier_id", supplier_id)
        self._delete(Supplier, supplier_id)

    # -- services ---------------------------------------------------------------------------

    def create_service(self, unit_id: str, name: str, **optional: Any) -> Service:
        return self._create(Service, name=name, business_unit_id=unit_id, **optional)

    def get_service(self, service_id: str) -> Service:
        return self._require(Service, service_id, "Service")

    def list_services(self, unit_id: Optional[str] = None) -> List[Service]:
        filters = {"business_unit_id": unit_id} if unit_id else {}
        return sorted(self.repo.list(Service, **filters), key=lambda s: s.name)

    def update_service(self, service_id: str, **changes: Any) -> Service:
        return self._update(Service, service_id, changes)

    def delete_service(self, service_id: str) -> None:
        self._delete(Service, service_id)

    # -- customers --------------------------------------------------------------------------

    def create_customer(self, name: str, **optional: Any) -> Customer:
        return self._create(Customer, name=name, **optional)

    def get_customer(self, customer_id: str) -> Customer:
        return self._require(Customer, customer_id, "Customer")

    def list_customers(self, regulation: Optional[str] = None) -> List[Customer]:
        customers = self.repo.list(Customer)
        if regulation:
            customers = [c for c in customers if regulation in c.regulations]
        return sorted(customers, key=lambda c: c.name)

    def update_customer(self, customer_id: str, **changes: Any) -> Customer:
        return self._update(Customer, customer_id, changes)

    def delete_customer(self, customer_id: str) -> None:
        self._delete(Customer, customer_id)
        self._revoke_customer_tokens(customer_id)   # what was released to it stays, as a record

    # -- the dependency graph ----------------------------------------------------------------

    def _graph(self) -> Dict[str, Any]:
        suppliers = {s.id: s for s in self.repo.list(Supplier)}
        services = {s.id: s for s in self.repo.list(Service)}
        customers = {c.id: c for c in self.repo.list(Customer)}
        risks = self.repo.list(Risk)
        customers_of: Dict[str, List[str]] = defaultdict(list)
        for c in customers.values():
            for sid in c.service_ids:
                customers_of[sid].append(c.id)
        direct_services: Dict[str, Set[str]] = defaultdict(set)   # supplier -> services that name it
        for svc in services.values():
            for sup in svc.supplier_ids:
                direct_services[sup].add(svc.id)
        contractors_of: Dict[str, Set[str]] = defaultdict(set)    # subcontractor -> suppliers that use it
        for s in suppliers.values():
            for sub in s.subcontractor_ids:
                contractors_of[sub].add(s.id)
        return {"suppliers": suppliers, "services": services, "customers": customers, "risks": risks,
                "customers_of": customers_of, "direct_services": direct_services, "contractors_of": contractors_of,
                "driver_links": self._driver_links(), "shared_links": self._shared_links(),
                "failure_links": self._failure_links()}

    @staticmethod
    def _chain(supplier_ids, suppliers: Dict[str, Supplier]) -> Dict[str, int]:
        """The suppliers and all their subcontractors, with depth (1 = direct, 2 = fourth party, ...)."""
        depth: Dict[str, int] = {}
        frontier = [(s, 1) for s in supplier_ids]
        while frontier:
            sid, d = frontier.pop(0)
            if sid in depth or sid not in suppliers:
                continue
            depth[sid] = d
            frontier.extend((sub, d + 1) for sub in suppliers[sid].subcontractor_ids)
        return depth

    @staticmethod
    def _upstream(supplier_id: str, g: Dict[str, Any]) -> Dict[str, int]:
        """supplier_id and every supplier that (directly or further up) subcontracts to it, with distance."""
        dist, frontier = {}, [(supplier_id, 0)]
        while frontier:
            sid, d = frontier.pop(0)
            if sid in dist:
                continue
            dist[sid] = d
            frontier.extend((up, d + 1) for up in g["contractors_of"].get(sid, ()))
        return dist

    def _failed_with(self, supplier_ids: Iterable[str], g: Dict[str, Any]) -> Dict[str, int]:
        """Every supplier that is down when these fail in the same event, with the shortest distance."""
        failed: Dict[str, int] = {}
        for supplier_id in supplier_ids:
            for sid, d in self._upstream(supplier_id, g).items():
                failed[sid] = min(failed.get(sid, d), d)
        return failed

    def _service_ids_hit_by_supplier(self, supplier_id: str, g: Dict[str, Any]) -> Dict[str, int]:
        """The services that fail if this supplier alone fails (see _service_ids_hit_by)."""
        return self._service_ids_hit_by([supplier_id], g)

    def _service_ids_hit_by(self, supplier_ids: Iterable[str], g: Dict[str, Any]) -> Dict[str, int]:
        """
        Services that fail if these suppliers fail in the same event, with how far down the chain the failure
        sits (1 = direct). A service whose failed suppliers are all backed up by one that still works is not
        hit (see _saved_by); one whose backups all fail too (they are all among these, or share a
        subcontractor that is) is.
        """
        failed = self._failed_with(supplier_ids, g)
        hit: Dict[str, int] = {}
        for sid, d in failed.items():
            for service_id in g["direct_services"].get(sid, ()):
                if self._survives(g["services"][service_id], failed):
                    continue
                hit[service_id] = min(hit.get(service_id, 99), d + 1)
        return hit

    @staticmethod
    def _redundancy_groups(service: Service) -> List[List[str]]:
        """The groups of suppliers that back each other up (redundant_supplier_ids is the first)."""
        first = [list(service.redundant_supplier_ids)] if service.redundant_supplier_ids else []
        return first + [list(g) for g in service.redundancy_groups or []]

    @classmethod
    def _survives(cls, service: Service, failed: Dict[str, int]) -> bool:
        """
        Whether the service keeps running: every failed supplier of it is backed up by one of its own group that
        works. A network provider does not replace a cloud, so two clouds down take the service down even when
        its network providers work.
        """
        down = {s for s in service.supplier_ids if s in failed}
        if not down:
            return False
        groups = cls._redundancy_groups(service)
        for s in down:
            group = next((g for g in groups if s in g), None)
            if group is None or set(group) <= down:
                return False
        return True

    @staticmethod
    def _failover_of(service_ids, g: Dict[str, Any]) -> Dict[str, float]:
        """The services among these that are down while they switch to a backup, with the hours it takes."""
        return {sid: float(g["services"][sid].failover_hours) for sid in service_ids
                if (g["services"][sid].failover_hours or 0) > 0}

    def _saved_by_redundancy(self, supplier_id: str, g: Dict[str, Any]) -> List[str]:
        """The services that depend on the supplier but keep running on a backup when it alone fails."""
        return self._saved_by([supplier_id], g)

    def _saved_by(self, supplier_ids: Iterable[str], g: Dict[str, Any]) -> List[str]:
        """The services that depend on these suppliers, which fail in the same event, but run on a backup."""
        failed = self._failed_with(supplier_ids, g)
        return sorted({service_id for sid in failed for service_id in g["direct_services"].get(sid, ())
                       if self._survives(g["services"][service_id], failed)})

    def _customer_brief(self, c: Customer) -> Dict[str, Any]:
        return {"id": c.id, "name": c.name, "sector": c.sector, "regulations": c.regulations,
                "critical_function": c.critical_function, "contract_value": c.contract_value,
                "notification_hours": c.notification_hours}

    def _impact_summary(self, service_ids, g: Dict[str, Any]) -> Dict[str, Any]:
        customers = {cid for sid in service_ids for cid in g["customers_of"].get(sid, ())}
        cs = [g["customers"][c] for c in customers]
        by_reg: Dict[str, int] = defaultdict(int)
        for c in cs:
            for r in c.regulations:
                by_reg[r] += 1
        deadlines = [c.notification_hours for c in cs if c.notification_hours is not None]
        return {
            "customers": sorted((self._customer_brief(c) for c in cs), key=lambda c: c["name"]),
            "customer_count": len(cs),
            "contract_value": sum(c.contract_value or 0 for c in cs),
            "regulated_customers": sum(1 for c in cs if c.regulations),
            "critical_function_customers": sum(1 for c in cs if c.critical_function),
            "by_regulation": dict(sorted(by_reg.items())),
            "shortest_notification_hours": min(deadlines) if deadlines else None,
        }

    def _risk_briefs(self, risks: List[Risk], g: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        out = []
        for r in sorted(risks, key=lambda r: r.name):
            sc = self.risk_scores(r, g)
            out.append({"id": r.id, "name": r.name, "category": r.category,
                        "expected_annual_loss": sc["residual"]["expected_annual_loss"],
                        "level": sc["residual"]["level"], "likelihood": sc["residual"]["likelihood"],
                        "annual_probability": sc["residual"]["annual_probability"]})
        return out

    def supplier_exposure(self, supplier_id: str) -> Dict[str, Any]:
        """Everything that is hit if this supplier fails, also through the suppliers that subcontract to it."""
        supplier = self.get_supplier(supplier_id)
        g = self._graph()
        hit = self._service_ids_hit_by_supplier(supplier_id, g)
        upstream = self._upstream(supplier_id, g)
        risks = [r for r in g["risks"] if supplier_id in r.supplier_ids]
        return {
            "supplier": supplier.to_dict(),
            "via_suppliers": sorted(({"id": s, "name": g["suppliers"][s].name, "distance": d}
                                     for s, d in upstream.items() if d > 0), key=lambda x: (x["distance"], x["name"])),
            "services": sorted(({"id": s, "name": g["services"][s].name, "criticality": g["services"][s].criticality,
                                 "depth": d} for s, d in hit.items()), key=lambda x: x["name"]),
            "subcontractors": self._chain_list(supplier.subcontractor_ids, g),
            "risks": self._risk_briefs(risks, g),             # risks that originate at this supplier
            **self._impact_summary(hit, g),
        }

    def service_exposure(self, service_id: str) -> Dict[str, Any]:
        """The customers of a service and everything the service depends on."""
        service = self.get_service(service_id)
        g = self._graph()
        risks = [r for r in g["risks"] if service_id in r.service_ids
                 or set(r.supplier_ids) & set(self._chain(service.supplier_ids, g["suppliers"]))]
        return {
            "service": service.to_dict(),
            "suppliers": self._chain_list(service.supplier_ids, g),
            "risks": self._risk_briefs(risks, g),
            **self._impact_summary([service_id], g),
        }

    def _chain_list(self, supplier_ids, g) -> List[Dict[str, Any]]:
        chain = self._chain(supplier_ids, g["suppliers"])
        return sorted(({"id": s, "name": g["suppliers"][s].name, "tier": g["suppliers"][s].tier, "depth": d,
                        "country": g["suppliers"][s].country, "data_locations": g["suppliers"][s].data_locations,
                        "certifications": g["suppliers"][s].certifications}
                       for s, d in chain.items()), key=lambda x: (x["depth"], x["name"]))

    def customer_profile(self, customer_id: str) -> Dict[str, Any]:
        """
        What a customer depends on: our services, the suppliers behind them
        (incl. fourth parties), the risks that can disrupt them and the
        controls on those risks. The basis of a customer assurance report.
        """
        customer = self.get_customer(customer_id)
        g = self._graph()
        services = [g["services"][s] for s in customer.service_ids if s in g["services"]]
        supplier_ids = [sup for svc in services for sup in svc.supplier_ids]
        chain = self._chain(supplier_ids, g["suppliers"])
        service_set = {s.id for s in services}
        risks = [r for r in g["risks"] if set(r.service_ids) & service_set or set(r.supplier_ids) & set(chain)]
        risk_ids = {r.id for r in risks}
        controls = [c for c in self.repo.list(Control) if set(c.risk_ids) & risk_ids]
        return {
            "customer": customer.to_dict(),
            "services": [{"id": s.id, "name": s.name, "criticality": s.criticality, "rto_hours": s.rto_hours,
                          "rpo_hours": s.rpo_hours, "supplier_ids": s.supplier_ids} for s in services],
            "suppliers": self._chain_list(supplier_ids, g),
            "risks": self._risk_briefs(risks, g),
            "controls": sorted(({"id": c.id, "name": c.name, "control_type": c.control_type,
                                 "implementation_status": c.implementation_status,
                                 "effectiveness_rating": c.effectiveness_rating,
                                 "risk_ids": [r for r in c.risk_ids if r in risk_ids]} for c in controls),
                               key=lambda c: c["name"]),
            "findings": [f for f in self.third_party_findings() if f["entity_id"] in chain
                         or f["entity_id"] in service_set or f["entity_id"] == customer.id],
        }

    def third_party_overview(self) -> Dict[str, Any]:
        """Concentration: suppliers and services ranked by how much depends on them."""
        g = self._graph()
        suppliers = []
        for s in g["suppliers"].values():
            hit = self._service_ids_hit_by_supplier(s.id, g)
            summary = self._impact_summary(hit, g)
            suppliers.append({
                "id": s.id, "name": s.name, "tier": s.tier, "country": s.country,
                "service_count": len(hit), "direct": any(d == 1 for d in hit.values()),
                "subcontractor_count": len(self._chain(s.subcontractor_ids, g["suppliers"])),
                **{k: summary[k] for k in ("customer_count", "contract_value", "regulated_customers",
                                           "critical_function_customers", "by_regulation")},
            })
        services = []
        for svc in g["services"].values():
            summary = self._impact_summary([svc.id], g)
            services.append({
                "id": svc.id, "name": svc.name, "criticality": svc.criticality,
                "supplier_count": len(self._chain(svc.supplier_ids, g["suppliers"])),
                **{k: summary[k] for k in ("customer_count", "contract_value", "regulated_customers",
                                           "critical_function_customers", "by_regulation",
                                           "shortest_notification_hours")},
            })
        key = lambda x: (-x["contract_value"], -x["customer_count"], x["name"])
        customers = list(g["customers"].values())
        return {
            "suppliers": sorted(suppliers, key=key),
            "services": sorted(services, key=key),
            "totals": {
                "suppliers": len(suppliers), "services": len(services), "customers": len(customers),
                "contract_value": sum(c.contract_value or 0 for c in customers),
                "regulated_customers": sum(1 for c in customers if c.regulations),
                "critical_function_customers": sum(1 for c in customers if c.critical_function),
            },
            "findings": self.third_party_findings(g),
        }

    def third_party_findings(self, g: Optional[Dict[str, Any]] = None,
                             today: Optional[date] = None) -> List[Dict[str, Any]]:
        """What a NIS2/DORA review would ask about. severity: high | medium | low."""
        g = g or self._graph()
        today = today or date.today()
        soon = today + timedelta(days=CONTRACT_WARNING_DAYS)
        out: List[Dict[str, Any]] = []

        def add(severity, entity, kind, text, **more):
            out.append({"severity": severity, "entity_type": kind, "entity_id": entity.id,
                        "name": entity.name, "finding": text, **more})

        def d(v):
            return date.fromisoformat(v[:10]) if v else None

        reported = {r.supplier_id for r in self.repo.list(AssuranceReport)}
        for s in g["suppliers"].values():
            important = s.tier in ("CRITICAL", "IMPORTANT")
            if d(s.next_review) and d(s.next_review) < today:
                add("high" if important else "medium", s, "supplier", f"Review overdue since {s.next_review}")
            elif important and not s.next_review:
                add("medium", s, "supplier", "No review date set")
            if d(s.contract_end) and d(s.contract_end) < today:
                add("high", s, "supplier", f"Contract ended {s.contract_end}")
            elif d(s.contract_end) and d(s.contract_end) <= soon:
                add("medium", s, "supplier", f"Contract ends {s.contract_end}")
            if s.tier == "CRITICAL" and not s.exit_plan:
                add("high", s, "supplier", "Critical supplier without an exit plan")
            if important and s.exit_plan:
                if not s.exit_tested:
                    add("medium", s, "supplier", "The exit plan has never been tested")
                elif d(s.exit_tested) < today - timedelta(days=EXIT_TEST_DAYS):
                    add("medium", s, "supplier", f"The exit plan was last tested {s.exit_tested}")
                if s.exit_weeks is None:
                    add("low", s, "supplier", "The exit plan does not say how long leaving takes")
                elif d(s.contract_end) and d(s.contract_end) >= today and \
                        d(s.contract_end) < today + timedelta(weeks=s.exit_weeks):
                    add("high", s, "supplier", f"The contract ends {s.contract_end}, before an exit taking "
                                               f"{s.exit_weeks:g} weeks could be completed")
                if not s.exit_alternative:
                    add("low", s, "supplier", "The exit plan names no alternative")
            if s.processes_personal_data and not s.data_locations:
                add("medium", s, "supplier", "Processes personal data but the data location is unknown")
            if important and not s.certifications and s.id not in reported:
                add("low", s, "supplier", "No certification or assurance report registered")
            hit = self._service_ids_hit_by_supplier(s.id, g)
            if not hit and not any(g["direct_services"].get(x) for x in self._failed_with([s.id], g)):
                add("low", s, "supplier", "Not linked to any service")
            elif s.tier == "CRITICAL" and not any(s.id in r.supplier_ids for r in g["risks"]):
                add("medium", s, "supplier", "Critical supplier without a risk: what its failure costs, and how "
                                             "often, is not in the figures")
        for r in g["risks"]:
            if self._services_disrupted(r, g) and not r.outage_hours and not r.residual_outage_hours:
                add("medium", r, "risk", "Hits services but has no outage hours: the outage costs nothing in the "
                                         "figures")
        for svc in g["services"].values():
            if self._redundancy_groups(svc):
                gaps = [text for value, text in ((svc.failover_hours, "how long the failover takes"),
                                                 (svc.failover_failure, "how often it fails")) if value is None]
                if gaps:
                    add("medium", svc, "service", f"Backed up, but not {' or '.join(gaps)}: the figures take the "
                                                  "failover as immediate and faultless where it is not given")
            if svc.criticality in ("CRITICAL", "HIGH") and svc.rto_hours is None:
                add("medium", svc, "service", "Critical service without a recovery time objective (RTO)")
            if not g["customers_of"].get(svc.id):
                add("low", svc, "service", "No customers linked")
            critical_customers = [g["customers"][c] for c in g["customers_of"].get(svc.id, ())
                                  if g["customers"][c].critical_function]
            if critical_customers and svc.criticality not in ("CRITICAL", "HIGH"):
                add("medium", svc, "service", f"Supports a critical function for {len(critical_customers)} "
                                              "customer(s) but is not rated critical or high",
                    code=CRITICAL_FUNCTION_NOT_RATED, customer_ids=sorted(c.id for c in critical_customers))
        for c in g["customers"].values():
            if "DORA" in c.regulations:
                missing = [label for flag, label in ((c.audit_rights, "audit rights"),
                                                     (c.exit_support, "exit support"),
                                                     (c.notification_hours is not None, "incident notification deadline"))
                           if not flag]
                if missing:
                    add("high" if c.critical_function else "medium", c, "customer",
                        "DORA customer, contract lacks: " + ", ".join(missing))
            if d(c.contract_end) and today <= d(c.contract_end) <= soon:
                add("low", c, "customer", f"Contract ends {c.contract_end}")
            if not c.service_ids:
                add("low", c, "customer", "Uses no registered service")
        rank = {"high": 0, "medium": 1, "low": 2}
        return sorted(out, key=lambda f: (rank[f["severity"]], f["entity_type"], f["name"]))


    # -- common shock: what an outage costs us and our customers ---------------------------------

    def _services_disrupted(self, risk: Risk, g: Dict[str, Any]) -> Set[str]:
        """
        Services every event of a risk takes down: the ones named, and those behind the chains of the named
        suppliers. All the named suppliers fail in the same event, so a risk on both of two suppliers that
        back each other up takes the service down.
        """
        return {s for s in risk.service_ids if s in g["services"]} | set(self._service_ids_hit_by(risk.supplier_ids, g))

    def _outage_outcomes(self, risk: Risk, g: Dict[str, Any]) -> List[Tuple[float, float, Set[str], Dict[str, float]]]:
        """
        What an event of the risk takes down, by its draw U in [0, 1) (domain/consequences.py): (from, to,
        the services down for the whole outage, those down while they switch to a backup with the hours). A
        failover fails when U is below the service's failover_failure. One outcome when none can fail.
        """
        hit = self._services_disrupted(risk, g)
        fails = {sid: float(g["services"][sid].failover_failure or 0.0)
                 for sid in self._saved_by(risk.supplier_ids, g) if sid not in hit}
        cuts = sorted({0.0, 1.0} | set(fails.values()))
        out = []
        for lo, hi in zip(cuts, cuts[1:]):
            down = {sid for sid, q in fails.items() if q >= hi}
            out.append((lo, hi, hit | down, self._failover_of(set(fails) - down, g)))
        return out

    def _terms_for_services(self, service_ids, g: Dict[str, Any],
                            failover: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
        """
        Consequence terms of an outage of these services: their own hourly cost, and each affected
        customer's penalty once (a customer using two of them is still down once), at most the lower of its
        caps: one event cannot cost more than the cap for the year. `failover`: services
        that switch to a backup, with the hours that takes; they are down at most that long, so their
        terms are capped at what those hours cost.
        """
        failover = {k: v for k, v in (failover or {}).items() if k not in set(service_ids)}
        terms = []

        def capped(cap: Optional[float], limit: Optional[float]) -> Optional[float]:
            return limit if cap is None else (cap if limit is None else min(cap, limit))
        for sid in sorted(set(service_ids) | set(failover), key=lambda s: g["services"][s].name):
            s = g["services"][sid]
            if s.outage_cost_per_hour:
                limit = s.outage_cost_per_hour * failover[sid] if sid in failover else None
                terms.append({"key": f"service:{sid}", "kind": "service", "id": sid, "name": s.name,
                              "per_hour": s.outage_cost_per_hour, "grace": 0.0, "cap": limit})
        down = {cid for sid in service_ids for cid in g["customers_of"].get(sid, ())}
        briefly: Dict[str, float] = {}
        for sid, hours in failover.items():
            for cid in g["customers_of"].get(sid, ()):
                if cid not in down:
                    briefly[cid] = max(briefly.get(cid, 0.0), hours)
        for cid in sorted(down | set(briefly), key=lambda c: g["customers"][c].name):
            c = g["customers"][cid]
            if c.penalty_per_hour:
                grace = c.penalty_grace_hours or 0.0
                limit = c.penalty_per_hour * max(0.0, briefly[cid] - grace) if cid in briefly else None
                if limit == 0.0:
                    continue
                terms.append({"key": f"customer:{cid}", "kind": "customer", "id": cid, "name": c.name,
                              "per_hour": c.penalty_per_hour, "grace": grace,
                              "cap": capped(capped(c.penalty_cap, c.penalty_annual_cap), limit),
                              **({"annual_cap": c.penalty_annual_cap} if c.penalty_annual_cap is not None else {})})
        return terms

    def consequence_terms(self, risk: Risk, g: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """
        What one event of the risk costs per hour of outage, per service and customer (empty without
        outage_hours). A term with `when` [from, to] holds only in that share of the events: a service that
        fails over has one for when the failover works and one for when it fails.
        """
        if not (risk.outage_hours or risk.residual_outage_hours):
            return []
        g = g or self._graph()
        return self._terms_by_outcome([(lo, hi, self._terms_for_services(hit, g, failover))
                                       for lo, hi, hit, failover in self._outage_outcomes(risk, g)])

    def _own_loss_terms(self, risk: Risk, customer: Customer, g: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The customer's own loss per hour in one event: the whole outage, or at most a failover's hours."""
        used = set(customer.service_ids)
        outcomes = []
        for lo, hi, hit, failover in self._outage_outcomes(risk, g):
            brief = max((h for sid, h in failover.items() if sid in used), default=0.0)
            if not hit & used and not brief:
                continue
            per_hour = float(customer.own_loss_per_outage_hour or 0.0)
            outcomes.append((lo, hi, [{
                "key": f"customer-own:{customer.id}", "kind": "customer", "id": customer.id,
                "name": f"{customer.name} (own loss)", "per_hour": customer.own_loss_per_outage_hour, "grace": 0.0,
                "cap": None if hit & used else per_hour * brief}]))
        return self._terms_by_outcome(outcomes)

    @staticmethod
    def _terms_by_outcome(outcomes: Iterable[Tuple[float, float, List[Dict[str, Any]]]]) -> List[Dict[str, Any]]:
        """The terms of every outcome (from, to, terms), with `when` on those that do not hold in all of them."""
        out: List[Dict[str, Any]] = []
        for lo, hi, terms in outcomes:
            for term in terms:
                # the same term in the outcome before: it holds for both
                same = next((t for t in out if t["when"][1] == lo and {**t, "when": None} == {**term, "when": None}),
                            None)
                if same:
                    same["when"][1] = hi
                else:
                    out.append({**term, "when": [lo, hi]})
        for term in out:
            if term["when"] == [0.0, 1.0]:   # always: no condition
                del term["when"]
        return out

    @staticmethod
    def _check_usable(risk: Risk) -> None:
        """
        Estimates are checked when they are stored, but earlier versions accepted more. Leaving such a
        risk out would make the totals too low, so the calculation stops and says which risk it is.
        """
        try:
            risk_model.validate_frequency(risk.frequency)
            if risk.residual_frequency:
                risk_model.validate_frequency(risk.residual_frequency)
            risk_model.check_impact(risk.impact)
            for spec in (risk.residual_impact, risk.outage_hours, risk.residual_outage_hours):
                if spec:
                    risk_model.check_impact(spec)
        except (ValueError, TypeError, AttributeError) as e:
            raise ConflictError(f"The estimates of the risk '{risk.name}' (id {risk.id}) cannot be used: {e}. "
                                "Correct or delete this risk; nothing can be calculated until then.") from e

    def engine_risk(self, risk: Risk, g: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The risk as the calculation engines see it: its fields plus resolved consequences."""
        self._check_usable(risk)
        d = risk.to_dict()
        if risk.outage_hours or risk.residual_outage_hours:
            terms = self.consequence_terms(risk, g if g and "services" in g else None)
            if terms:
                d["consequences"] = {"terms": terms}
        links = (g["driver_links"] if g and "driver_links" in g else self._driver_links()).get(risk.id)
        if links:
            d = self._apply_driver_levels(d, links)
        shared = (g["shared_links"] if g and "shared_links" in g else self._shared_links()).get(risk.id)
        if shared:
            d = self._apply_shared(d, risk, shared)
        failures = (g["failure_links"] if g and "failure_links" in g else self._failure_links()).get(risk.id)
        return common_failure.attach(d, **failures) if failures else d

    def engine_risks(self, risks: List[Risk]) -> Dict[str, Dict[str, Any]]:
        g = self._graph() if any(r.outage_hours or r.residual_outage_hours for r in risks) else {
            "driver_links": self._driver_links(), "shared_links": self._shared_links(),
            "failure_links": self._failure_links()}
        return {r.id: self.engine_risk(r, g) for r in risks}

    def risk_severity(self, risk: Risk, residual: bool, g: Optional[Dict[str, Any]] = None):
        """The loss of one event incl. consequences (a spec, or a Severity when there are consequences)."""
        sev = consequences.Severity.from_risk(self.engine_risk(risk, g), residual)
        return sev if sev.has_consequences else sev.impact

    def impact_tolerance(self, residual: bool = True, service_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Per service with a tolerance in hours: the risks that take it down, and how likely an outage beyond
        the tolerance (and beyond its RTO) is in a year (domain/tolerance.py). The drivers' levels are in the
        figures; risks are independent here (correlations and the drivers' variation are not in), so it is a
        first view. A risk that takes the service down but has no outage hours cannot be counted: it is listed,
        and the service is then never said to be within its tolerance.
        """
        from ..domain import tolerance as tol
        g = self._graph()
        services = [s for s in g["services"].values() if s.tolerance_hours and (not service_id or s.id == service_id)]
        if service_id and not services:
            raise ValidationError("The service has no tolerance in hours.")
        rows = []
        engine = self.engine_risks(g["risks"])   # with the drivers' levels, as every other calculation
        for s in sorted(services, key=lambda x: x.name):
            risks = []
            unassessed = []
            for r in g["risks"]:
                spec = (residual and engine[r.id].get("residual_outage_hours")) or engine[r.id].get("outage_hours")
                freq = (residual and engine[r.id].get("residual_frequency")) or engine[r.id]["frequency"]
                cap, fails = None, 0.0
                if s.id not in self._services_disrupted(r, g):
                    fails = float(s.failover_failure or 0.0)
                    if s.id not in self._saved_by(r.supplier_ids, g) or not (s.failover_hours or fails):
                        continue
                    cap = float(s.failover_hours or 0.0)
                if not spec:
                    unassessed.append(r.name)
                    continue
                share = r.outage_share if r.outage_share is not None else 1.0

                def mixed(measure: Callable[..., float], hours: float, spec: Dict[str, Any] = spec,
                          cap: Optional[float] = cap, fails: float = fails) -> float:
                    """Per outage: at most the failover's hours, or the full outage when the failover fails."""
                    full = measure(spec, hours)
                    return full if cap is None else (1.0 - fails) * measure(spec, hours, cap) + fails * full
                q = share * mixed(tol.exceed, s.tolerance_hours)
                q_rto = share * mixed(tol.exceed, s.rto_hours) if s.rto_hours else None
                n = tol.events_a_year(freq)
                risks.append({"id": r.id, "name": r.name, "events_a_year": n, "failover_hours": cap,
                              "failover_failure": fails if cap is not None else None,
                              "share_beyond": q, "breaches_a_year": n * q,
                              "no_breach": tol.no_breach(freq, q),
                              "share_beyond_rto": q_rto,
                              "no_breach_rto": tol.no_breach(freq, q_rto) if q_rto is not None else None,
                              "excess_hours_a_year": n * share * mixed(tol.excess_hours, s.tolerance_hours)})
            risks.sort(key=lambda x: -x["breaches_a_year"])
            p = 1.0 - math.prod(x["no_breach"] for x in risks)
            rto = (1.0 - math.prod(x["no_breach_rto"] for x in risks)) if s.rto_hours else None
            breaches = sum(x["breaches_a_year"] for x in risks)
            accepted = s.tolerance_probability
            rows.append({"id": s.id, "name": s.name, "criticality": s.criticality,
                         "tolerance_hours": s.tolerance_hours, "rto_hours": s.rto_hours,
                         "accepted": accepted, "probability": p, "breaches_a_year": breaches,
                         "once_in_years": 1 / breaches if breaches > 0 else None,
                         "excess_hours_a_year": sum(x["excess_hours_a_year"] for x in risks),
                         "probability_beyond_rto": rto,
                         "status": (None if accepted is None else "breached" if p > accepted else
                                    "not_assessed" if unassessed else "within"),
                         "not_assessable": sorted(unassessed),
                         "customers": len(g["customers_of"].get(s.id, ())), "risks": risks})
        return {"residual": residual, "services": rows,
                "without_tolerance": sorted(x.name for x in g["services"].values() if not x.tolerance_hours),
                "note": "Risks are taken as independent; the drivers' levels are included, their variation from "
                        "year to year and the correlations are not. A risk without outage hours cannot be counted, "
                        "so its services are not said to be within the tolerance."}

    def stress_test(self, hours: float, supplier_id: Optional[str] = None,
                    service_id: Optional[str] = None) -> Dict[str, Any]:
        """
        What an outage of exactly `hours` costs if a supplier (with everything behind it) or a
        service goes down: our own cost per service and the penalty per customer.
        """
        if hours is None or hours < 0:
            raise ValidationError("hours must be 0 or more.")
        if bool(supplier_id) == bool(service_id):
            raise ValidationError("Give either a supplier or a service.")
        g = self._graph()
        source: Union[Supplier, Service]
        backed: Dict[str, float] = {}
        saved: List[str] = []
        if supplier_id:
            source = self.get_supplier(supplier_id)
            services = set(self._service_ids_hit_by_supplier(supplier_id, g))
            saved = self._saved_by_redundancy(supplier_id, g)
            backed = self._failover_of(saved, g)
        else:
            assert service_id is not None
            source = self.get_service(service_id)
            services = {service_id}
        rows = consequences.stress(self._terms_for_services(services, g, backed), hours)
        affected = {cid for sid in services for cid in g["customers_of"].get(sid, ())}
        no_terms = sorted(g["customers"][c].name for c in affected
                          if not g["customers"][c].penalty_per_hour)
        return {
            "source": {"id": source.id, "name": source.name, "kind": "supplier" if supplier_id else "service"},
            "hours": hours,
            "services": [{"id": s, "name": g["services"][s].name} for s in sorted(services)],
            "failing_over": [{"id": s, "name": g["services"][s].name, "failover_hours": h}
                             for s, h in sorted(backed.items())],
            "costs": rows,
            "own_cost": sum(r["loss"] for r in rows if r["kind"] == "service"),
            "penalties": sum(r["loss"] for r in rows if r["kind"] == "customer"),
            "total": sum(r["loss"] for r in rows),
            # the same outage when no failover works (None: nothing fails over)
            "total_if_failover_fails": self._stress_total(services | set(saved), g, hours) if saved else None,
            "customers_without_penalty_terms": no_terms,
            # who must be told, and how soon: the deadline runs from when we find out, not from how long it lasts
            "notify_within": sorted(({"customer": g["customers"][c].name, "hours": g["customers"][c].notification_hours}
                                     for c in affected if g["customers"][c].notification_hours is not None),
                                    key=lambda x: (x["hours"], x["customer"])),
        }


    def _stress_total(self, service_ids: Iterable[str], g: Dict[str, Any], hours: float) -> float:
        return float(sum(r["loss"] for r in consequences.stress(self._terms_for_services(set(service_ids), g), hours)))

    def supplier_concentration(self, hours: float = 24.0) -> Dict[str, Any]:
        """
        What each supplier (fourth parties included) puts at stake: the services its failure takes down,
        with the redundancy that saves others and the subcontractors that defeat it; the customers and
        contract value behind them; the expected loss of the risks that start at it and of the risks to
        the services it can take down; and what an outage of `hours` would cost. Then the concentration:
        the share of all contract value and critical services hanging on one supplier, and the single
        points of failure. Only reads.
        """
        if hours is None or isinstance(hours, bool) or not 0 <= hours <= 24 * 365:
            raise ValidationError("hours must be from 0 to 8,760.")
        g = self._graph()
        total_value = sum(c.contract_value or 0 for c in g["customers"].values())
        critical = {sid for sid, svc in g["services"].items() if svc.criticality == "CRITICAL"}
        eal: Dict[str, float] = {}

        def eal_of(risk: Risk) -> float:
            if risk.id not in eal:
                eal[risk.id] = float(self.risk_scores(risk, g)["residual"]["expected_annual_loss"] or 0)
            return eal[risk.id]
        annual: Dict[str, Any] = {}

        def p99_of(risks: List[Risk]) -> Optional[float]:
            """The P99 a year of these risks together, after controls, added up as independent."""
            if not risks:
                return None
            try:
                for r in risks:
                    if r.id not in annual:
                        specs = self.engine_risks([r])
                        annual[r.id] = analytic.annual_loss(analytic._specs(specs[r.id], True)) if r.id in specs else None
                parts = [annual[r.id] for r in risks if annual[r.id] is not None]
                return float(add_up(parts).quantile(0.99)) if parts else None
            except (analytic.AccuracyError, ValueError):
                return None

        def supports_of(sup: Supplier) -> Set[str]:
            """What it carries when nothing backs it up for that long: a failover is for an outage, not an exit."""
            return set(self._service_ids_hit_by_supplier(sup.id, g))
        rows = []
        for sup in g["suppliers"].values():
            hit = self._service_ids_hit_by_supplier(sup.id, g)
            saved = self._saved_by_redundancy(sup.id, g)
            summary = self._impact_summary(hit, g)
            own = [r for r in g["risks"] if sup.id in r.supplier_ids]
            at_stake = [r for r in g["risks"] if self._services_disrupted(r, g) & set(hit)]
            touching = list({r.id: r for r in own + at_stake}.values())
            backed = self._failover_of(saved, g)
            stress = consequences.stress(self._terms_for_services(set(hit), g, backed), hours) if hit or backed \
                else []
            # what it supports with the redundancy taken away: the tier is about what it carries, not what saves it
            supports = set(hit) | set(saved)
            gross = self._impact_summary(supports, g)
            rows.append({
                "id": sup.id, "name": sup.name, "tier": sup.tier, "country": sup.country,
                "direct": any(sup.id in svc.supplier_ids for svc in g["services"].values()),
                "services_hit": sorted(g["services"][x].name for x in hit),
                "critical_services_hit": sorted(g["services"][x].name for x in hit if x in critical),
                "saved_by_redundancy": [g["services"][x].name for x in saved],
                "customer_count": summary["customer_count"], "contract_value": summary["contract_value"],
                "share_of_contract_value": summary["contract_value"] / total_value if total_value else None,
                "critical_function_customers": summary["critical_function_customers"],
                "own_expected_loss": sum(eal_of(r) for r in own),
                "expected_loss_of_services_hit": sum(eal_of(r) for r in at_stake),
                "p99_of_its_risks": p99_of(touching), "risks": sorted(r.name for r in touching),
                "outage_cost": sum(r["loss"] for r in stress),
                # leaving it for good (bankruptcy, sanctions): everything it supports down for the whole exit
                "exit_scenario": {"hours": sup.exit_weeks * 168.0, "exit_cost": sup.exit_cost,
                                  "outage_cost": self._stress_total(supports_of(sup), g, sup.exit_weeks * 168.0),
                                  "total": self._stress_total(supports_of(sup), g, sup.exit_weeks * 168.0)
                                  + (sup.exit_cost or 0.0)} if sup.exit_weeks else None,
                "of_which_failover": sum(r["loss"] for r in stress if r["kind"] == "service" and r["id"] in backed),
                "outage_cost_if_failover_fails": self._stress_total(supports, g, hours) if saved else None,
                "_supports": {"critical": any(x in critical for x in supports), "any": bool(supports),
                              "share": gross["contract_value"] / total_value if total_value else None,
                              "critical_function": gross["critical_function_customers"]},
            })
        rank = {"STANDARD": 0, "IMPORTANT": 1, "CRITICAL": 2}
        for r in rows:
            # the tier its exposure calls for, before redundancy (a redundant supplier of a critical service is
            # still critical to it): critical when it supports a critical service, a large share of the contract
            # value or customers' critical functions; important when it supports anything
            s = r.pop("_supports")
            if s["critical"] or (s["share"] or 0) >= SINGLE_POINT_SHARE or s["critical_function"]:
                suggested = "CRITICAL"
            elif s["any"] or r["own_expected_loss"] > 0:
                suggested = "IMPORTANT"
            else:
                suggested = "STANDARD"
            r["suggested_tier"] = suggested
            r["tier_note"] = None
            if rank[suggested] > rank.get(r["tier"], 0):
                r["tier_note"] = (f"tiered {r['tier'].lower()}, but its exposure calls for {suggested.lower()}: the "
                                  "reviews, exit plan and assurance it gets may be too light")
            elif rank[suggested] < rank.get(r["tier"], 0):
                r["tier_note"] = f"tiered {r['tier'].lower()}, though its exposure would only call for {suggested.lower()}"
            sup = g["suppliers"][r["id"]]
            r["exit"] = {"plan": sup.exit_plan, "weeks": sup.exit_weeks, "cost": sup.exit_cost,
                         "alternative": sup.exit_alternative, "tested": sup.exit_tested}
        rows.sort(key=lambda r: (-r["outage_cost"], -r["contract_value"], r["name"]))
        single = [{"id": r["id"], "name": r["name"], "direct": r["direct"],
                   "why": ([f"takes down the critical service(s) {', '.join(r['critical_services_hit'])}"]
                           if r["critical_services_hit"] else [])
                          + ([f"takes down critical functions of {r['critical_function_customers']} customer(s)"]
                             if r["critical_function_customers"] else [])
                          + ([f"{r['share_of_contract_value']:.0%} of the contract value depends on it"]
                             if (r["share_of_contract_value"] or 0) >= SINGLE_POINT_SHARE else [])}
                  for r in rows if r["critical_services_hit"] or r["critical_function_customers"] or (r["share_of_contract_value"] or 0) >= SINGLE_POINT_SHARE]
        shared, same_group = [], []
        for svc in g["services"].values():
            for group in self._redundancy_groups(svc):
                backups = [b for b in group if b in g["suppliers"]]
                if len(backups) < 2:
                    continue
                parents: Dict[str, List[str]] = defaultdict(list)
                for b in backups:
                    parent = (g["suppliers"][b].parent_company or "").strip()
                    if parent:
                        parents[parent.casefold()].append(b)
                same_group += [{"service": svc.name, "parent_company": g["suppliers"][ids[0]].parent_company,
                                "backups": sorted(g["suppliers"][b].name for b in ids)}
                               for ids in parents.values() if len(ids) > 1]
                # each with itself: a backup that runs on the other one is no backup
                behind = [set(self._chain([b], g["suppliers"])) | {b} for b in backups]
                common = set.intersection(*behind)
                for sub in sorted(common, key=lambda x: g["suppliers"][x].name):
                    shared.append({"service": svc.name, "subcontractor": g["suppliers"][sub].name,
                                   "backups": sorted(g["suppliers"][b].name for b in backups)})
        largest = max((r["share_of_contract_value"] or 0 for r in rows), default=0)
        notes = []
        if shared:
            notes.append(f"{len(shared)} backup arrangement(s) share a subcontractor: its failure takes down the "
                         "service with all its backups, so the redundancy does not hold.")
        if same_group:
            notes.append(f"{len(same_group)} backup arrangement(s) are with companies of one group, which can fail "
                         "together: " + "; ".join(f"{x['service']} ({x['parent_company']})" for x in same_group) + ".")
        no_time = sorted(s.name for s in g["services"].values()
                         if self._redundancy_groups(s) and s.failover_hours is None)
        if no_time:
            notes.append("The failover is taken to be immediate for " + ", ".join(no_time) + ": give the hours it takes "
                         "(failover_hours on the service).")

        def grouped(field: str) -> List[Dict[str, Any]]:
            """Suppliers with one parent company or country, and what they carry together."""
            groups: Dict[str, List[Supplier]] = defaultdict(list)
            for s in g["suppliers"].values():
                value = (getattr(s, field) or "").strip()
                if value:
                    groups[value.casefold()].append(s)
            out = []
            for members in groups.values():
                if len(members) < 2:
                    continue
                services = set(self._service_ids_hit_by([m.id for m in members], g))
                value = self._impact_summary(services, g)["contract_value"]
                out.append({field: getattr(members[0], field), "suppliers": sorted(m.name for m in members),
                            "services_hit": sorted(g["services"][x].name for x in services), "contract_value": value,
                            "share_of_contract_value": value / total_value if total_value else None})
            return sorted(out, key=lambda x: (-x["contract_value"], str(x[field])))
        unjudged = sorted(s.name for s in g["services"].values()
                          if self._redundancy_groups(s) and s.failover_failure is None)
        if unjudged:
            notes.append("The failover is taken to always work for " + ", ".join(unjudged) + ": give the chance that "
                         "it fails (failover_failure on the service).")
        if not total_value:
            notes.append("No customer has a contract value, so the shares of contract value cannot be shown.")
        notes.append("The expected losses of the services hit are of risks that can also happen for other reasons; "
                     "they overlap between suppliers and cannot be added up.")
        mismatches = [{"id": r["id"], "name": r["name"], "tier": r["tier"], "suggested_tier": r["suggested_tier"],
                       "note": r["tier_note"]} for r in rows
                      if rank[r["suggested_tier"]] > rank.get(r["tier"], 0)]
        return {"hours": hours, "suppliers": rows, "single_points_of_failure": single, "tier_mismatches": mismatches,
                "shared_subcontractors": shared, "same_group_backups": same_group,
                "by_parent_company": grouped("parent_company"), "by_country": grouped("country"), "largest_share_of_contract_value": largest if total_value else None,
                "contract_value": total_value, "notes": notes}


SINGLE_POINT_SHARE = 0.25   # a supplier carrying this share of the contract value is a single point of failure
EXIT_TEST_DAYS = 365        # an exit plan of an important supplier is tested at least this often

THIRD_PARTY_WRITE_METHODS = (
    "create_supplier", "update_supplier", "delete_supplier", "create_service", "update_service",
    "delete_service", "create_customer", "update_customer", "delete_customer",
)
