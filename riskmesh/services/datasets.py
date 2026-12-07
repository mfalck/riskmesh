"""
Two complete, synthetic example organisations for trying RiskMesh out, besides the small demo
(`riskmesh demo --dataset NAME`, or File > Load example data in the desktop app):

* `wayland-yatani`: Wayland-Yatani Corporation, a space conglomerate with a traditional structure
  of a parent company, group functions and subsidiaries with their departments.
* `omin`: Omin Consumer Products, a matrix organisation: legal entities across business areas,
  geographies, functions and programmes (business areas and programmes place accountability). Its
  software development is outsourced, its health plans run in its own data centre with a cloud
  provider and a messaging company as sub-processors of personal data (GDPR).

Every name, person, figure and identifier is invented (the companies are a nod to science
fiction films, nothing more); the LEIs have valid check digits but belong to no one, and the
e-mail addresses use the reserved .example domain.
"""
import functools
import json
import re
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .risk_service import RiskService

# -- shorthand for estimates --------------------------------------------------------------------------


def P(rate: float) -> Dict[str, Any]:  # events a year (Poisson)
    return {"type": "poisson", "rate": rate}


def B(p: float) -> Dict[str, Any]:  # chance a year, at most once
    return {"type": "bernoulli", "p": p}


def LN(p10: float, p90: float) -> Dict[str, Any]:  # lognormal by its 10th and 90th percentile
    return {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}


def SH(low: float, median: float, p90: float) -> Dict[str, Any]:  # lognormal from a minimum
    return {"dist": "lognorm_min_p50_p90", "min": low, "p50": median, "p90": p90}


def PE(low: float, mode: float, high: float) -> Dict[str, Any]:  # PERT
    return {"dist": "pert", "min": low, "mode": mode, "max": high}


def FX(value: float) -> Dict[str, Any]:  # a fixed amount
    return {"dist": "fixed", "value": value}


def lei(prefix: str) -> str:
    """A fictitious LEI: 18 characters and two valid ISO 7064 check digits."""
    prefix = (prefix.upper() + "0" * 18)[:18]
    n = int("".join(str(int(ch, 36)) for ch in prefix + "00")) % 97
    return f"{prefix}{98 - n:02d}"


def _ago(hours: float) -> str:
    return (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


class _Builder:
    """Creates an organisation through the service and remembers everything by short keys."""

    def __init__(self, svc: RiskService, domain: str):
        self.svc, self.domain = svc, domain
        self.people: Dict[str, str] = {}
        self.units: Dict[str, str] = {}
        self.suppliers: Dict[str, str] = {}
        self.services: Dict[str, str] = {}
        self.risks: Dict[str, str] = {}
        self.controls: Dict[str, str] = {}
        self.nodes: Dict[str, str] = {}
        self.dims: Dict[str, str] = {}
        self.drivers: Dict[str, str] = {}
        self.scales: Dict[str, str] = {}
        self.objectives: Dict[str, str] = {}

    def person(self, key: str, name: str, title: str) -> None:
        local = re.sub(r"[^a-z.]", "", re.sub(r"^(dr|gen|capt)\.? ", "", name.lower()).replace(" ", "."))
        self.people[key] = self.svc.create_person(name, title, f"{local}@{self.domain}").id

    def unit(self, code: str, name: str, parent: Optional[str], description: str, owner: Optional[str] = None,
             kind: str = "DEPARTMENT", nodes: Sequence[str] = (), **optional: Any) -> None:
        u = self.svc.create_business_unit(name, description, self.units[parent] if parent else None, code=code,
                                          organization_type=kind, **optional)
        self.units[code] = u.id
        if owner:
            self.svc.assign_risk_owner(u.id, self.people[owner])
        if nodes:
            self.svc.update_business_unit(u.id, dimension_node_ids=[self.nodes[n] for n in nodes])

    def supplier(self, key: str, name: str, subcontractors: Sequence[str] = (), owner: Optional[str] = None,
                 **optional: Any) -> None:
        self.suppliers[key] = self.svc.create_supplier(
            name, subcontractor_ids=[self.suppliers[s] for s in subcontractors],
            owner_id=self.people[owner] if owner else None, **optional).id

    def service(self, key: str, unit: str, name: str, suppliers: Sequence[str] = (), owner: Optional[str] = None,
                **optional: Any) -> None:
        self.services[key] = self.svc.create_service(
            self.units[unit], name, supplier_ids=[self.suppliers[s] for s in suppliers],
            owner_id=self.people[owner] if owner else None, **optional).id

    def risk(self, key: str, unit: str, name: str, category: str, frequency: Optional[Dict[str, Any]] = None,
             impact: Optional[Dict[str, Any]] = None, owner: Optional[str] = None,
             safety: Optional[Tuple[int, float]] = None, reputation: Optional[Tuple[int, float]] = None,
             suppliers: Sequence[str] = (), services: Sequence[str] = (), nodes: Sequence[str] = (),
             owners: Optional[Dict[str, str]] = None, **optional: Any) -> None:
        """safety/reputation: (level, share of the events) on those scales; owners: {dimension: person}."""
        non_monetary = [{"scale_id": self.scales[s], "level": v[0], "probability": v[1]}
                        for s, v in (("safety", safety), ("reputation", reputation)) if v]
        r = self.svc.create_risk(self.units[unit], name, frequency, impact, category=category,
                                 owner_id=self.people[owner] if owner else None,
                                 supplier_ids=[self.suppliers[s] for s in suppliers],
                                 service_ids=[self.services[s] for s in services],
                                 dimension_node_ids=[self.nodes[n] for n in nodes], non_monetary=non_monetary,
                                 **optional)
        self.risks[key] = r.id
        for dim, person in (owners or {}).items():
            self.svc.set_structure_owner(r.id, self.dims[dim], self.people[person])

    def event_id(self, risk: str, name: str) -> str:
        return next(e["id"] for e in self.svc.get_risk(self.risks[risk]).events if e["name"] == name)

    def control(self, key: str, unit: str, name: str, risks: Sequence[str] = (), owner: Optional[str] = None,
                events: Iterable[Tuple[str, str]] = (), **optional: Any) -> None:
        self.controls[key] = self.svc.create_control(
            self.units[unit], name, risk_ids=[self.risks[r] for r in risks],
            owner_id=self.people[owner] if owner else None,
            event_ids=[self.event_id(r, e) for r, e in events], **optional).id

    def dimension(self, key: str, name: str, description: str, accountable: bool,
                  nodes: Sequence[Tuple[str, str, Optional[str], Optional[str]]]) -> None:
        """nodes: (key, name, parent key, owner key)."""
        self.dims[key] = self.svc.create_org_dimension(name, description, accountable=accountable).id
        for nkey, nname, parent, owner in nodes:
            self.nodes[nkey] = self.svc.create_org_node(
                self.dims[key], nname, parent_id=self.nodes[parent] if parent else None,
                owner_id=self.people[owner] if owner else None).id

    def driver(self, key: str, name: str, owner: str, effects: Dict[str, Tuple[float, float]], **optional: Any) -> None:
        """effects: {risk: (frequency sensitivity, impact sensitivity)}."""
        d = self.svc.create_driver(name, owner_id=self.people[owner], **optional)
        self.drivers[key] = d.id
        for risk, (fs, im) in effects.items():
            self.svc.create_driver_effect(d.id, self.risks[risk], frequency_sensitivity=fs, impact_sensitivity=im)

    def scale_set(self, safety_base: float, reputation_base: float) -> None:
        self.scales["safety"] = self.svc.create_consequence_scale(
            "Safety", ["First aid", "Lost-time injury", "Permanent disability", "Single fatality",
                       "Multiple fatalities"], safety_base, 5.0,
            "People hurt by an event, from first aid to several deaths").id
        self.scales["reputation"] = self.svc.create_consequence_scale(
            "Reputation", ["Local news", "National coverage", "Global coverage", "Public inquiry",
                           "Loss of licence to operate"], reputation_base, 4.0,
            "How far the story travels and what it does to our standing").id


# =====================================================================================================
# Wayland-Yatani: a traditional group of subsidiaries
# =====================================================================================================

def seed_wayland_yatani(svc: RiskService) -> None:
    """Replaces all data with Wayland-Yatani Corporation (parent company, group functions, subsidiaries)."""
    from .demo import start_example
    start_example(svc, "wayland-yatani", "Wayland-Yatani Corporation", None,
                  "An invented group: parent company, group functions and subsidiaries")
    b = _Builder(svc, "wayland-yatani.example")
    for key, name, title in (
            ("ceo", "Margaret Okonkwo-Hale", "Chief Executive Officer"), ("cfo", "Daniel Achterberg", "Group CFO"),
            ("cro", "Priya Raman", "Chief Risk Officer"), ("cio", "Tomasz Wierzbicki", "Group CIO"),
            ("ciso", "Leah Brandt", "Chief Information Security Officer"), ("hr", "Samuel Osei", "Group HR Director"),
            ("gc", "Helena Marsh", "General Counsel"), ("dpo", "Jonas Lindqvist", "Data Protection Officer"),
            ("ia", "Fiona Gallagher", "Head of Internal Audit"),
            ("logistics", "Carter Vance", "Managing Director, Space Logistics"),
            ("fleet", "Ana Ruiz", "Fleet Maintenance Manager"), ("crew", "Ivan Petrov", "Crew Manager"),
            ("colonial", "Grace Holloway", "President, Colonial Development"),
            ("terra", "Kenji Mori", "Director, Terraforming Operations"),
            ("outpost", "Nadia Farouk", "Administrator, Hadleigh Outpost"),
            ("atmo", "Pieter de Wit", "Chief Engineer, Atmosphere Processing"),
            ("synth", "Ashwin Kapoor", "CEO, Synthetics"), ("prod", "Lucy Tran", "Production Director"),
            ("ai", "Dr. Elif Sahin", "Head of AI Research"),
            ("bio", "Dr. Victor Lennox", "Director, Special Projects"),
            ("lab", "Dr. Mei Chen", "Containment Laboratory Lead"),
            ("defense", "Gen. Robert Kline", "President, Defense Systems"),
            ("contracts", "Olivia Brooks", "Government Contracts Manager")):
        b.person(key, name, title)
    b.scale_set(safety_base=100_000, reputation_base=250_000)

    # The group: parent company, group functions and five subsidiaries with their departments
    b.unit("WYC", "Wayland-Yatani Corporation", None, "Parent company: building better worlds", "cro", "COMPANY",
           lei=lei("WYCORP0000GROUP0"), country="GB", effective_date="2019-01-01")
    for code, name, parent, desc, owner in (
            ("GFI", "Group Finance", "WYC", "Treasury, accounting, tax and insurance", "cfo"),
            ("GLC", "Group Legal & Compliance", "WYC", "Legal, compliance, data protection and ethics", "gc"),
            ("GIT", "Group IT", "WYC", "ERP, infrastructure and the colonist registry", "cio"),
            ("GSEC", "Cyber Security", "GIT", "Security operations and identity", "ciso"),
            ("GHR", "Group HR", "WYC", "People, crews and payroll", "hr"),
            ("GIA", "Internal Audit", "WYC", "Independent assurance to the board", "ia")):
        b.unit(code, name, parent, desc, owner)
    for code, name, desc, owner, country, prefix in (
            ("WSL", "WY Space Logistics Ltd", "Commercial towing and freight between the colonies", "logistics", "GB",
             "WYSPACELOGISTICS"),
            ("WCD", "WY Colonial Development Inc", "Terraforming and running of colonies", "colonial", "US",
             "WYCOLONIALDEVINC"),
            ("WSY", "WY Synthetics Corp", "Design and production of synthetic persons", "synth", "JP", "WYSYNTHETICSCORP"),
            ("WSP", "WY Special Projects Inc", "Bio-research and specimen recovery", "bio", "US", "WYSPECIALPROJECT"),
            ("WDS", "WY Defense Systems Inc", "Weapons and equipment for colonial forces", "defense", "US",
             "WYDEFENSESYSTEMS")):
        b.unit(code, name, "WYC", desc, owner, "SUBSIDIARY", lei=lei(prefix), country=country,
               effective_date="2019-01-01")
    for code, name, parent, desc, owner in (
            ("TOW", "Commercial Towing", "WSL", "Refinery and ore towing contracts", "logistics"),
            ("FLT", "Fleet Maintenance", "WSL", "Drydock, hull integrity and refits", "fleet"),
            ("CRW", "Crew Management", "WSL", "Crews, hypersleep and medical", "crew"),
            ("TER", "Terraforming Operations", "WCD", "Shaping atmospheres on new worlds", "terra"),
            ("HAD", "Hadleigh Outpost", "WCD", "The colony on Acheron Minor", "outpost"),
            ("ATM", "Atmosphere Processing", "HAD", "The fusion-driven atmosphere processor", "atmo"),
            ("COL", "Colony Administration", "WCD", "Colonist registry, health and supplies", "colonial"),
            ("SPR", "Synthetic Production", "WSY", "Assembly and end-of-line testing", "prod"),
            ("AIR", "AI Research", "WSY", "Behavioural software of synthetics", "ai"),
            ("CLB", "Containment Laboratories", "WSP", "Level 4 containment of specimens", "lab"),
            ("SRT", "Specimen Recovery Teams", "WSP", "Retrieval of samples from the frontier", "bio"),
            ("GOV", "Government Contracts", "WDS", "Contracts with colonial forces", "contracts"),
            ("ARM", "Armaments Production", "WDS", "Pulse rifles and smart guns", "defense")):
        b.unit(code, name, parent, desc, owner)
    svc.add_delegate(b.units["GIT"], b.people["ciso"])
    svc.add_delegate(b.units["GLC"], b.people["dpo"])
    svc.add_delegate(b.units["WSP"], b.people["lab"])

    erp = svc.create_asset(b.units["GIT"], "Group ERP", "virtual", "Finance, procurement and payroll", "high",
                           value=3_000_000).id
    registry = svc.create_asset(b.units["COL"], "Colonist registry", "information",
                                "Identity, health and family data of 18,000 colonists", "critical", value=1_500_000).id
    processor = svc.create_asset(b.units["ATM"], "Atmosphere processor", "physical",
                                 "Fusion-driven terraforming plant", "critical", value=900_000_000).id
    tug = svc.create_asset(b.units["TOW"], "Commercial towing vehicles (fleet of 12)", "physical",
                           "Long-haul tugs with refinery tows", "critical", value=480_000_000).id
    vault = svc.create_asset(b.units["CLB"], "Specimen vault", "physical", "Level 4 containment", "critical",
                             value=60_000_000).id

    # Third parties: shipyard, hypersleep pods, cloud (with its data centre), payroll bureau, medical, fuel
    b.supplier("ceres", "Ceres Datacentre Ltd", tier="IMPORTANT", country="IE", data_locations=["IE"],
               certifications=["ISO 27001"], description="Data centre behind Nimbus Orbital Cloud's EU region",
               lei=lei("CERESDATACENTRE0"))
    b.supplier("nimbus", "Nimbus Orbital Cloud Inc", ["ceres"], "cio", tier="CRITICAL", country="US",
               description="Cloud hosting of the group ERP and the colonist registry (processor of personal data)",
               processes_personal_data=True, data_locations=["US", "IE"],
               certifications=["ISO 27001", "SOC 2 type 2"], contract_start="2023-04-01", contract_end="2028-03-31",
               next_review="2027-02-28", lei=lei("NIMBUSORBITALCLD"))
    b.supplier("payline", "Payline Bureau Ltd", ["nimbus"], "hr", tier="IMPORTANT", country="GB",
               description="Payroll for 41,000 employees and crews (processor; uses Nimbus as a sub-processor)",
               processes_personal_data=True, data_locations=["GB", "IE"], exit_plan=True,
               certifications=["ISO 27001", "ISAE 3402 type 2"], company_number="GB04412093")
    b.supplier("medical", "Frontier Medical Services LLC", owner="colonial", tier="IMPORTANT", country="US",
               description="Medical care of colonists and crews (processes health data)", processes_personal_data=True,
               data_locations=["US"], certifications=["HITRUST"])
    b.supplier("drydock", "Orbital Drydock Consortium", owner="fleet", tier="CRITICAL", country="GB",
               description="The only drydock that takes our tugs", contract_end="2029-12-31")
    b.supplier("cryo", "CryoRest Systems GmbH", owner="crew", tier="IMPORTANT", country="DE",
               description="Hypersleep pods and their maintenance", certifications=["ISO 13485"])
    b.supplier("fuel", "Helios Fuel Depot Co", owner="logistics", tier="STANDARD", country="US",
               description="Fusion fuel along the main routes")

    b.service("towing", "TOW", "Commercial towing contracts", ["drydock", "cryo", "fuel"], "logistics",
              criticality="CRITICAL", asset_ids=[tug], rto_hours=72, outage_cost_per_hour=25_000)
    b.service("registry", "COL", "Colonist registry and life-support monitoring", ["nimbus", "medical"], "colonial",
              criticality="CRITICAL", asset_ids=[registry], rto_hours=4, rpo_hours=1, outage_cost_per_hour=12_000,
              ict_service_type="Data management and hosting", data_locations=["US", "IE"])
    b.service("atmosphere", "ATM", "Atmosphere processor operations", [], "atmo", criticality="CRITICAL",
              asset_ids=[processor], rto_hours=2, outage_cost_per_hour=60_000)
    b.service("aftersales", "SPR", "Synthetic unit after-sales support", ["nimbus"], "prod", criticality="HIGH",
              rto_hours=24, outage_cost_per_hour=4_000)
    b.service("erp", "GIT", "Group ERP and payroll", ["nimbus", "payline"], "cio", criticality="HIGH", asset_ids=[erp],
              rto_hours=24, rpo_hours=4, outage_cost_per_hour=8_000, ict_service_type="Software as a service (SaaS)",
              data_locations=["US", "IE", "GB"])

    svc.create_customer("Interplanetary Colonial Administration", sector="government", regulations=["CER", "GDPR"],
                        service_ids=[b.services["registry"], b.services["atmosphere"]], contract_value=95_000_000,
                        notification_hours=24, audit_rights=True, account_owner_id=b.people["colonial"],
                        penalty_per_hour=20_000, penalty_grace_hours=12, penalty_cap=5_000_000,
                        contract_end="2031-12-31")
    svc.create_customer("United Colonial Marine Corps", sector="defence", regulations=["OTHER"],
                        service_ids=[b.services["aftersales"]], contract_value=140_000_000, critical_function=True,
                        notification_hours=4, audit_rights=True, account_owner_id=b.people["contracts"],
                        penalty_per_hour=15_000, penalty_grace_hours=8, penalty_cap=3_000_000)
    svc.create_customer("Outer Rim Mining Consortium", sector="mining", service_ids=[b.services["towing"]],
                        contract_value=60_000_000, account_owner_id=b.people["logistics"], penalty_per_hour=5_000,
                        penalty_grace_hours=48, penalty_cap=2_000_000, own_loss_per_outage_hour=30_000)
    svc.create_customer("Gateway Station Authority", sector="transport", regulations=["NIS2_ESSENTIAL"],
                        service_ids=[b.services["towing"]], contract_value=22_000_000,
                        account_owner_id=b.people["logistics"], notification_hours=24)

    # Risks
    R = b.risk
    R("ransom", "GIT", "Ransomware on group IT", "cyber", P(0.12), LN(500_000, 12_000_000), "cio",
      residual_frequency=P(0.05), services=["erp", "registry"], evidence_categories=["ransomware"],
      reputation=(2, 0.5))
    R("erp", "GIT", "Group ERP outage", "operational", P(1.5), PE(20_000, 80_000, 600_000), "cio", suppliers=["nimbus"],
      services=["erp"], outage_hours=LN(2, 36), residual_outage_hours=LN(1, 12), evidence_categories=["cloud outage"])
    R("cloud", "GIT", "Cloud provider outage", "operational", P(1.0), LN(20_000, 800_000), "cio", suppliers=["nimbus"],
      services=["erp", "registry"], outage_hours=LN(1, 24))
    R("phish", "GSEC", "Compromised access", "cyber", owner="ciso", events=[
        {"name": "Phishing", "frequency": P(4), "impact": LN(2_000, 50_000)},
        {"name": "Stolen device", "frequency": P(1.2), "impact": LN(1_000, 15_000)},
        {"name": "Insider misuse", "frequency": P(0.1),
         "consequences": [{"name": "Forensics", "impact": FX(80_000)},
                          {"name": "Legal and notification", "impact": LN(50_000, 1_000_000)}]}],
      evidence_categories=["phishing"])
    R("insider", "GSEC", "Insider leaks Special Projects data", "cyber", B(0.05), LN(1_000_000, 80_000_000), "ciso",
      reputation=(4, 0.6))
    R("databreach", "GLC", "Breach of colonist personal data", "compliance", B(0.06), LN(400_000, 15_000_000), "dpo",
      suppliers=["nimbus", "payline"], reputation=(3, 0.5), evidence_categories=["data breach"])
    R("whistle", "GLC", "Whistleblower exposes undisclosed directives", "reputation", B(0.05),
      LN(5_000_000, 200_000_000), "gc", reputation=(5, 0.3))
    R("sanctions", "GLC", "Sanctions on colony trade", "compliance", B(0.05), LN(1_000_000, 30_000_000), "gc")
    R("fx", "GFI", "Currency exposure (credits against yen)", "financial", P(1.0), LN(200_000, 4_000_000), "cfo")
    R("payfraud", "GFI", "Payment and payroll fraud", "financial", P(0.6), LN(15_000, 500_000), "cfo",
      suppliers=["payline"], evidence_categories=["payment fraud"])
    R("tax", "GFI", "Interplanetary tax dispute", "compliance", B(0.15), PE(500_000, 2_000_000, 12_000_000), "cfo")
    R("insurance", "GFI", "Insurers refuse deep-space claims", "financial", B(0.1), LN(2_000_000, 40_000_000), "cfo")
    R("keyppl", "GHR", "Loss of key scientists", "operational", owner="hr", method="iso27005",
      method_inputs={"likelihood": 3, "consequence": 3,
                     "rationale": "Six of 40 senior scientists left Special Projects in two years"})
    R("strike", "GHR", "Crew and miners' strike", "operational", B(0.1), LN(1_000_000, 20_000_000), "hr")
    R("audit", "GIA", "Material control failure not found by audit", "compliance", owner="ia", method="iso27005",
      method_inputs={"likelihood": 2, "consequence": 4, "rationale": "Audit covers 60% of the universe in 3 years"})
    R("hull", "TOW", "Hull breach in deep space", "hazard", B(0.02), LN(20_000_000, 300_000_000), "logistics",
      services=["towing"], safety=(5, 0.4), reputation=(3, 0.8))
    R("navai", "TOW", "Ship AI navigation fault", "operational", owner="logistics", events=[
        {"name": "Course deviation", "frequency": P(0.35), "impact": LN(100_000, 3_000_000)},
        {"name": "Crew woken early", "frequency": P(0.05),
         "consequences": [{"name": "Extra fuel", "impact": FX(400_000)},
                          {"name": "Late delivery penalty", "impact": LN(200_000, 4_000_000)}]}],
      services=["towing"])
    R("cargo", "TOW", "Unauthorised or contaminated cargo brought home", "compliance", B(0.05),
      LN(2_000_000, 80_000_000), "logistics", safety=(5, 0.5), reputation=(4, 0.8))
    R("fuel", "TOW", "Fuel price spike", "financial", P(0.8), LN(300_000, 6_000_000), "logistics", suppliers=["fuel"])
    R("drydock", "FLT", "Drydock unavailable", "operational", P(0.5), PE(50_000, 250_000, 1_500_000), "fleet",
      suppliers=["drydock"], services=["towing"], outage_hours=LN(24, 720))
    R("hyper", "CRW", "Hypersleep pod failure", "operational", P(0.3), SH(50_000, 300_000, 2_000_000), "crew",
      suppliers=["cryo"], safety=(4, 0.2), evidence_categories=["pod failure"])
    R("crewshort", "CRW", "Crew shortage", "operational", P(1.0), LN(50_000, 900_000), "crew")
    R("atmo", "ATM", "Atmosphere processor overload", "hazard", B(0.003), LN(200_000_000, 2_000_000_000), "atmo",
      asset_ids=[processor], services=["atmosphere"], safety=(5, 0.9), reputation=(5, 1.0))
    R("contact", "HAD", "Loss of contact with the outpost", "operational", P(0.2), LN(1_000_000, 40_000_000),
      "outpost", services=["registry"], safety=(4, 0.3))
    R("terra", "TER", "Terraforming schedule overrun", "strategic", P(0.7), SH(1_000_000, 5_000_000, 25_000_000),
      "terra")
    R("dust", "TER", "Equipment failure in dust storms", "hazard", P(2.0), PE(30_000, 120_000, 900_000), "terra")
    R("colinj", "COL", "Colonist injury liability", "compliance", P(3.0), LN(20_000, 600_000), "colonial",
      safety=(2, 0.3))
    R("medic", "COL", "Medical supplier failure", "operational", B(0.1), LN(300_000, 5_000_000), "colonial",
      suppliers=["medical"], services=["registry"])
    R("healthdata", "COL", "Colonist health records exposed", "compliance", B(0.04), LN(300_000, 8_000_000), "dpo",
      suppliers=["medical", "nimbus"], asset_ids=[registry], reputation=(3, 0.6))
    R("malf", "SPR", "Synthetic behavioural malfunction", "operational", owner="prod", events=[
        {"name": "Minor protocol deviation", "frequency": P(1.5), "impact": LN(10_000, 200_000)},
        {"name": "Harm to humans", "frequency": P(0.02),
         "consequences": [{"name": "Liability", "impact": LN(5_000_000, 150_000_000)},
                          {"name": "Recall of the series", "impact": LN(2_000_000, 30_000_000)}]}],
      services=["aftersales"], safety=(4, 0.1), reputation=(4, 0.3))
    R("recall", "SPR", "Product recall of a synthetic line", "operational", B(0.05), LN(10_000_000, 120_000_000),
      "prod")
    R("positron", "SPR", "Positronic processor shortage", "operational", P(0.4), LN(500_000, 10_000_000), "prod")
    R("iptheft", "AIR", "Theft of AI research", "cyber", B(0.08), LN(2_000_000, 60_000_000), "ai")
    R("aiethics", "AIR", "AI ethics sanction", "compliance", B(0.03), LN(1_000_000, 25_000_000), "ai",
      reputation=(3, 0.7))
    R("contain", "CLB", "Specimen containment breach", "hazard", owner="lab", asset_ids=[vault],
      estimates_after_controls=True, safety=(5, 0.5), reputation=(5, 0.3), events=[
          {"name": "Laboratory escape", "frequency": P(0.03),
           "consequences": [{"name": "Decontamination", "impact": LN(1_000_000, 20_000_000)},
                            {"name": "Liability", "impact": LN(5_000_000, 300_000_000)},
                            {"name": "Fine", "impact": LN(1_000_000, 50_000_000)}]},
          {"name": "Transport incident", "frequency": P(0.02), "impact": LN(10_000_000, 500_000_000)},
          {"name": "Staff infected", "frequency": P(0.05), "impact": LN(500_000, 10_000_000)}])
    R("retrieval", "SRT", "Specimen recovery team lost", "hazard", P(0.1), LN(2_000_000, 50_000_000), "bio",
      safety=(5, 0.7))
    R("inquiry", "CLB", "Commission inquiry into bio-research", "compliance", B(0.08), LN(3_000_000, 100_000_000),
      "bio", reputation=(4, 0.9))
    R("concealment", "GLC", "Known hazard concealed from crews", "compliance", B(0.03), LN(20_000_000, 500_000_000),
      "gc", reputation=(5, 0.9), safety=(5, 0.3))
    R("penalties", "GOV", "Late delivery penalties on government contracts", "financial", P(0.6),
      PE(100_000, 800_000, 5_000_000), "contracts")
    R("export", "GOV", "Export control breach", "compliance", B(0.04), LN(2_000_000, 40_000_000), "contracts")
    R("tender", "GOV", "Loss of a major defence tender", "strategic", B(0.25), PE(5_000_000, 20_000_000, 60_000_000),
      "defense")
    R("rifle", "ARM", "Pulse rifle defect", "operational", P(0.3), LN(200_000, 6_000_000), "defense",
      safety=(3, 0.2))

    # Controls (implemented, in progress with a share in place, and candidates)
    C = b.control
    C("edr", "GSEC", "EDR on all endpoints and ship systems", ["ransom"], "ciso", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.6,
      implementation_cost=900_000, annual_cost=450_000, iso_refs=["A.8.7"])
    C("backup", "GIT", "Immutable off-site backups", ["ransom", "cloud"], "cio", control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, impact_reduction=0.5, implementation_cost=300_000,
      annual_cost=120_000, iso_refs=["A.8.13"])
    C("mfa", "GSEC", "Phishing-resistant MFA", ["phish", "ransom"], "ciso", events=[("phish", "Phishing")],
      control_type="PREVENTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=4,
      frequency_reduction=0.5, implementation_cost=250_000, annual_cost=90_000, iso_refs=["A.8.5"])
    C("awareness", "GHR", "Security awareness for crews and staff", ["phish"], "hr", control_type="DIRECTIVE",
      implementation_status="IN_PROGRESS", in_place=0.5, frequency_reduction=0.2, annual_cost=150_000)
    C("dlp", "GSEC", "Data loss prevention on research networks", ["insider", "iptheft"], "ciso",
      control_type="DETECTIVE", frequency_reduction=0.35, implementation_cost=600_000, annual_cost=200_000)
    C("multiregion", "GIT", "Multi-region cloud set-up", ["cloud", "erp"], "cio", control_type="CORRECTIVE",
      impact_reduction=0.5, implementation_cost=1_200_000, annual_cost=400_000)
    C("vendor", "GLC", "Processor audits and data processing agreements", ["databreach", "healthdata"], "dpo",
      control_type="PREVENTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=3,
      frequency_reduction=0.2, annual_cost=80_000, iso_refs=["A.5.19", "A.5.20"])
    C("foureyes", "GFI", "Four-eyes approval of payments", ["payfraud"], "cfo", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.5, annual_cost=60_000)
    C("hedge", "GFI", "Currency hedging programme", ["fx"], "cfo", control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, impact_reduction=0.6, annual_cost=250_000)
    C("fuelhedge", "GFI", "Fuel price hedging", ["fuel"], "cfo", control_type="CORRECTIVE", impact_reduction=0.5,
      annual_cost=180_000)
    C("hullinsp", "FLT", "Hull integrity inspections", ["hull"], "fleet", control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.5, annual_cost=1_500_000)
    C("lifesupport", "FLT", "Redundant life support on all tugs", ["hull"], "fleet", control_type="CORRECTIVE",
      impact_reduction=0.3, implementation_cost=18_000_000, annual_cost=900_000, lifetime_years=10)
    C("podmaint", "CRW", "Hypersleep pod maintenance programme", ["hyper"], "crew", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.5, annual_cost=400_000)
    C("dualnav", "TOW", "Human sign-off on AI course changes", ["navai"], "logistics",
      events=[("navai", "Course deviation")], control_type="PREVENTIVE", implementation_status="IN_PROGRESS",
      in_place=0.3, frequency_reduction=0.4, implementation_cost=500_000, annual_cost=200_000)
    C("quarantine", "TOW", "Cargo quarantine protocol", ["cargo"], "logistics", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=2, frequency_reduction=0.6, failure_rate=0.25,
      annual_cost=300_000, description="Can be overridden by the ship's AI under special order")
    C("cooling", "ATM", "Redundant cooling of the atmosphere processor", ["atmo"], "atmo", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.7, annual_cost=2_000_000)
    C("evac", "COL", "Evacuation drills and shelters", ["atmo", "colinj"], "colonial", control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, impact_reduction=0.3, annual_cost=500_000)
    C("relay", "HAD", "Backup subspace relay", ["contact"], "outpost", control_type="CORRECTIVE",
      frequency_reduction=0.5, implementation_cost=4_000_000, annual_cost=250_000)
    C("inhibitor", "AIR", "Behavioural inhibitor version 2", ["malf"], "ai", events=[("malf", "Harm to humans")],
      control_type="PREVENTIVE", implementation_status="IN_PROGRESS", in_place=0.5, frequency_reduction=0.6,
      implementation_cost=3_000_000, annual_cost=500_000)
    C("eol", "SPR", "End-of-line behavioural testing", ["malf", "recall"], "prod", control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.3, annual_cost=1_000_000)
    C("dualsource", "SPR", "Second source of positronic processors", ["positron"], "prod", control_type="PREVENTIVE",
      frequency_reduction=0.5, implementation_cost=5_000_000, annual_cost=800_000)
    C("vaultaccess", "AIR", "Research vault access control", ["iptheft"], "ai", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.5, annual_cost=150_000)
    C("level4", "CLB", "Level 4 containment protocol", ["contain"], "lab", events=[("contain", "Laboratory escape")],
      control_type="PREVENTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=4,
      frequency_reduction=0.7, annual_cost=6_000_000)
    C("canisters", "SRT", "Sealed transport canisters", ["contain"], "bio", events=[("contain", "Transport incident")],
      control_type="PREVENTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=3,
      frequency_reduction=0.5, annual_cost=900_000)
    C("screening", "CLB", "Medical screening of laboratory staff", ["contain"], "lab",
      events=[("contain", "Staff infected")], control_type="DETECTIVE", implementation_status="IMPLEMENTED",
      effectiveness_rating=3, frequency_reduction=0.6, annual_cost=300_000)
    C("ethics", "GLC", "Independent ethics board", ["inquiry", "concealment", "whistle"], "gc",
      control_type="DIRECTIVE", frequency_reduction=0.4, annual_cost=600_000)
    C("hotline", "GLC", "Whistleblower hotline", ["concealment"], "gc", control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=2, frequency_reduction=0.3, annual_cost=50_000)
    C("exportscreen", "GOV", "Export control screening", ["export"], "contracts", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.6, annual_cost=120_000)
    C("buffer", "ARM", "Buffer stock for contract deliveries", ["penalties"], "defense", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.3, annual_cost=700_000)

    # Common causes
    b.driver("culture", "Security culture", "ciso",
             {"phish": (1.0, 0.0), "ransom": (1.2, 0.0), "insider": (1.0, 0.0), "iptheft": (0.8, 0.0)},
             uncertainty=1.3, indicator="Phishing simulation click rate")
    b.driver("economy", "Interstellar economy", "cfo",
             {"fuel": (0.5, 1.0), "fx": (0.5, 1.0), "tender": (1.0, 0.0), "terra": (0.0, 0.5)},
             uncertainty=1.5, indicator="Ore price index; colony funding")
    b.driver("secrecy", "Pressure to deliver Special Projects", "bio",
             {"cargo": (1.5, 0.0), "concealment": (1.5, 0.0), "whistle": (1.0, 0.0), "inquiry": (1.0, 0.0)},
             uncertainty=1.6, indicator="Number of special orders issued to ship AIs")
    C("culturepgm", "GHR", "Security culture programme", [], "hr", control_type="DIRECTIVE",
      driver_id=b.drivers["culture"], driver_reduction=0.3, implementation_cost=400_000, annual_cost=150_000)

    for a, z, rho, why in (
            ("contain", "retrieval", 0.5, "Same specimens and the same teams"),
            ("contain", "inquiry", 0.6, "A breach brings the Commission"),
            ("cargo", "hull", 0.3, "Unauthorised cargo is often taken on long, risky routes"),
            ("ransom", "databreach", 0.4, "Ransomware gangs exfiltrate before they encrypt"),
            ("atmo", "contact", 0.5, "An overload cuts the outpost off"),
            ("malf", "recall", 0.6, "A harmful malfunction forces a recall")):
        svc.create_correlation(b.risks[a], b.risks[z], rho, rationale=why)
    svc.create_appetite("Group risk appetite", owner_id=b.people["ceo"],
                        points=[{"loss": 25_000_000, "probability": 0.1}, {"loss": 100_000_000, "probability": 0.02},
                                {"loss": 1_000_000_000, "probability": 0.002}],
                        statement="A bad year above 100m at most once in 50 years; above 1bn once in 500.")
    svc.create_appetite("Special Projects tolerance", business_unit_id=b.units["WSP"], owner_id=b.people["bio"],
                        points=[{"loss": 10_000_000, "probability": 0.05}, {"loss": 100_000_000, "probability": 0.01}],
                        statement="Research may be risky; a lost laboratory is not.")
    svc.create_scenario("A specimen reaches a populated world", likelihood="once in 100 years",
                        risk_factors={b.risks["contain"]: {"frequency": 5.0}, b.risks["cargo"]: {"frequency": 4.0}},
                        driver_levels={b.drivers["secrecy"]: 1.5})
    svc.create_scenario("Nimbus cloud down for a week", likelihood="once in 30 years",
                        outage_supplier_id=b.suppliers["nimbus"], outage_hours=168)
    svc.create_scenario("Hadleigh Outpost lost", likelihood="once in 50 years",
                        outage_service_id=b.services["registry"], outage_hours=720,
                        risk_factors={b.risks["contact"]: {"frequency": 5.0, "impact": 2.0}})

    for key, name, crit, svcs, owner, kpi, tol in (
            ("air", "Breathable atmosphere at Hadleigh by 2029", "MISSION_CRITICAL", ["atmosphere"], "terra",
             "Oxygen partial pressure at target", (50_000_000, 0.02)),
            ("tows", "Towing contracts delivered on time", "IMPORTANT", ["towing"], "logistics",
             "95% of tows delivered within the contract window", (10_000_000, 0.1)),
            ("care", "Colonists cared for and registered", "MISSION_CRITICAL", ["registry"], "colonial",
             "Registry available 99.9%", (5_000_000, 0.05)),
            ("synth", "Next synthetic generation launched safely", "IMPORTANT", ["aftersales"], "synth",
             "No harm incident in the first year", None)):
        o = svc.create_objective(name, criticality=crit, service_ids=[b.services[s] for s in svcs],
                                 owner_id=b.people[owner], kpi=kpi, target_date="2029-12-31",
                                 **({"tolerance_loss": tol[0], "tolerance_probability": tol[1]} if tol else {}))
        b.objectives[key] = o.id
    svc.update_risk(b.risks["malf"], objective_ids=[b.objectives["synth"]])
    svc.update_risk(b.risks["terra"], objective_ids=[b.objectives["air"]])

    # What happened: incidents, loss events, tests, evidence, findings and indicators
    svc.create_incident("Nimbus EU region outage, ERP and registry down 9 hours", "2026-09-14T03:10",
                        status="CLOSED", supplier_ids=[b.suppliers["nimbus"]], resolved_at="2026-09-14T12:20",
                        owner_id=b.people["cio"], root_cause="Cooling failure at Ceres Datacentre",
                        financial_impact=210_000)
    svc.create_incident("Lost contact with Hadleigh Outpost", _ago(3), status="OPEN",
                        service_ids=[b.services["registry"]], owner_id=b.people["outpost"],
                        description="No signal from the colony since the last scheduled transmission")
    for d, cat, n, loss in (("2025-03-02", "cloud outage", 1, 60_000), ("2025-11-19", "cloud outage", 2, 140_000),
                            ("2026-09-14", "cloud outage", 1, 210_000), ("2025-06-30", "pod failure", 1, 380_000),
                            ("2026-02-11", "pod failure", 1, 95_000), ("2025-08-08", "phishing", 6, 72_000),
                            ("2026-05-20", "phishing", 4, 31_000), ("2026-07-03", "payment fraud", 1, 44_000)):
        svc.create_observation(d, cat, count=n, loss=loss, source="Group incident log")
    svc.create_benchmark("Illustrative: ransomware against large groups", "ransomware",
                         source="Example figure - replace with a real source", year=2025, events_per_year=0.08,
                         loss_p10=1_000_000, loss_p90=20_000_000, weight=2)
    for ctl, d, kind, status, text in (
            ("edr", "2026-09-30", "TEST", "PASSED", "Coverage 98.9% incl. 11 of 12 tugs"),
            ("backup", "2026-10-15", "TEST", "PARTIAL", "Restore of the registry took 30 hours (target 24)"),
            ("level4", "2026-08-01", "AUDIT", "PASSED", "Annual biosafety audit"),
            ("quarantine", "2026-06-12", "REVIEW", "FAILED", "Two special orders bypassed quarantine without record"),
            ("hullinsp", "2026-10-02", "TEST", "PASSED", "All hulls within tolerance"),
            ("foureyes", "2026-07-20", "REVIEW", "PARTIAL", "2 of 50 payments approved by one person")):
        svc.create_control_event(b.controls[ctl], d, event_type=kind, status=status, description=text)
    svc.create_risk_event(b.risks["hyper"], "Pod 4 failed on the Antares run", "2026-02-11", event_type="INCIDENT",
                          status="CLOSED", financial_impact=95_000, description="Crew member revived with injuries")
    svc.create_risk_event(b.risks["cargo"], "Unlogged sample container found in tug hold", "2026-06-10",
                          event_type="NEAR_MISS", status="INVESTIGATING", financial_impact=0)
    svc.create_risk_event(b.risks["contain"], "Containment alarm in laboratory 3", "2026-10-28",
                          event_type="NEAR_MISS", status="CLOSED", financial_impact=120_000)
    for title, found, sev, status, due, closed, src, ref, unit in (
            ("Special orders to ship AIs are not logged", "2026-06-12", "CRITICAL", "OPEN", "2026-09-30", None,
             "AUDIT", "IA-2026-07", "TOW"),
            ("Restore of the colonist registry exceeds its target", "2026-10-15", "HIGH", "IN_PROGRESS", "2027-01-31",
             None, "INTERNAL", "IT-2026-12", "GIT"),
            ("Processor agreement with Frontier Medical lacks sub-processor terms", "2026-04-02", "MEDIUM", "CLOSED",
             "2026-07-01", "2026-06-15", "AUDIT", "IA-2026-03", "GLC"),
            ("Shared administrator account on the ERP", "2026-03-18", "HIGH", "OPEN", "2026-06-30", None, "PENTEST",
             "PT-2026-02", "GIT")):
        svc.create_finding(title, found, severity=sev, status=status, due_at=due, closed_at=closed, source_type=src,
                           reference=ref, business_unit_id=b.units[unit])
    svc.create_kri("Findings past their due date", "overdue_findings", green=0, red=3, owner_id=b.people["ia"])
    pods = svc.create_kri("Hypersleep pod faults per 1,000 pod-months", unit="faults", green=1, red=3,
                          owner_id=b.people["crew"])
    clicks = svc.create_kri("Phishing simulation click rate", unit="%", green=3, red=8, driver_id=b.drivers["culture"],
                            driver_at_green=0.8, driver_at_red=1.3, owner_id=b.people["ciso"])
    for month, pod, click in (("2026-06-30", 2.4, 9.1), ("2026-07-31", 2.1, 8.2), ("2026-08-31", 1.8, 7.5),
                              ("2026-09-30", 1.6, 6.3), ("2026-10-31", 1.2, 5.8)):
        svc.create_kri_reading(pods.id, month, pod)
        svc.create_kri_reading(clicks.id, month, click)


# =====================================================================================================
# Omin Consumer Products: a matrix organisation with outsourced development and a GDPR chain
# =====================================================================================================

def seed_omin(svc: RiskService) -> None:
    """
    Replaces all data with Omin Consumer Products: legal entities across business areas, geographies,
    functions and programmes, outsourced software development and sub-processors of personal data.
    """
    from .demo import start_example
    start_example(svc, "omin", "Omin Consumer Products", None,
                  "An invented matrix organisation with outsourced development and a GDPR chain")
    b = _Builder(svc, "omin-cp.example")
    for key, name, title in (
            ("chair", "Richard Vale", "Chairman"), ("svp", "Desmond Kray", "Senior Vice President, Security Concepts"),
            ("cyb", "Brandon Mortimer", "Vice President, Cyborg Officer Programme"),
            ("cfo", "Alicia Fontaine", "Chief Financial Officer"), ("cio", "Raj Mehta", "Chief Information Officer"),
            ("ciso", "Yvonne Castellanos", "Chief Information Security Officer"),
            ("dpo", "Sven Aaltonen", "Group Data Protection Officer"), ("gc", "Laura Whitcombe", "General Counsel"),
            ("hr", "Marcus Bell", "Chief People Officer"), ("urban", "Teresa Novak", "President, Urban Development"),
            ("health", "Dr. Omar Haddad", "President, Healthcare"),
            ("consumer", "Chloe Dupont", "President, Consumer Products"),
            ("eu", "Hendrik Visser", "Managing Director, OCP Europe"),
            ("apac", "Lim Wei Ling", "Managing Director, OCP Asia-Pacific"),
            ("police", "Capt. Joanne Reyes", "Head of Contract Police Operations"),
            ("robotics", "Dr. Sofia Marquez", "Head of Robotics Engineering"),
            ("vendor", "Kevin O'Brien", "Head of Vendor Management"),
            ("risk", "Nkechi Adeyemi", "Chief Risk Officer")):
        b.person(key, name, title)
    b.scale_set(safety_base=150_000, reputation_base=500_000)

    # The matrix: four structures across the legal entities (business areas and programmes own risks)
    b.dimension("area", "Business area", "What we sell, across the legal entities", True, [
        ("sec", "Security & Robotics", None, "svp"), ("urb", "Urban Development", None, "urban"),
        ("hlt", "Healthcare", None, "health"), ("cons", "Consumer Products", None, "consumer")])
    b.dimension("geo", "Geography", "Where we operate", False, [
        ("na", "North America", None, None), ("det", "Old Detroit", "na", "police"),
        ("eur", "Europe", None, "eu"), ("ap", "Asia-Pacific", None, "apac")])
    b.dimension("fn", "Function", "Group functions that work for every business area", False, [
        ("it", "IT", None, "cio"), ("secfn", "Information security", None, "ciso"), ("fin", "Finance", None, "cfo"),
        ("legal", "Legal & Privacy", None, "gc"), ("people", "HR", None, "hr"),
        ("vm", "Vendor management", None, "vendor")])
    b.dimension("pgm", "Programme", "Programmes with their own budget and owner", True, [
        ("ed", "Enforcement Droid ED-290", None, "robotics"), ("co", "Cyborg Officer CO-1", None, "cyb"),
        ("delta", "Delta Township", None, "urban"), ("plans", "Omin Health Plans", None, "health")])

    b.unit("OCP", "Omin Consumer Products Inc", None, "Parent company", "risk", "COMPANY",
           lei=lei("OMINCONSUMERPRODS"), country="US", effective_date="2020-01-01", nodes=["na"])
    for code, name, desc, owner, country, prefix, nodes in (
            ("SEC", "OCP Security Concepts LLC", "Policing, robotics and cyborg programmes", "svp", "US",
             "OCPSECURITYCONCPT", ["sec", "det"]),
            ("URB", "OCP Urban Development LLC", "Redevelopment of Old Detroit", "urban", "US", "OCPURBANDEVELOPMT",
             ["urb", "det"]),
            ("HLT", "OCP Healthcare Inc", "Health plans and hospitals", "health", "US", "OCPHEALTHCAREINC0",
             ["hlt", "na"]),
            ("CGD", "OCP Consumer Goods LLC", "Household products and e-commerce", "consumer", "US",
             "OCPCONSUMERGOODS0", ["cons", "na"]),
            ("EUR", "OCP Europe B.V.", "Health plans and sales in the EU", "eu", "NL", "OCPEUROPEBV000000", ["eur"]),
            ("APC", "OCP Asia-Pacific Pte Ltd", "Manufacturing for Consumer Products", "apac", "SG",
             "OCPASIAPACIFICPTE", ["cons", "ap"]),
            ("SHS", "OCP Shared Services LLC", "IT, security, finance, legal, HR and vendor management", "cfo", "US",
             "OCPSHAREDSERVICES", ["na"])):
        b.unit(code, name, "OCP", desc, owner, "SUBSIDIARY", lei=lei(prefix), country=country,
               effective_date="2020-01-01", nodes=nodes)
    for code, name, parent, desc, owner, nodes in (
            ("ROB", "Robotics Engineering", "SEC", "Design of enforcement droids", "robotics", ["sec", "det", "ed"]),
            ("CYB", "Cyborg Programme Office", "SEC", "The CO-1 cyborg officer", "cyb", ["sec", "det", "co"]),
            ("POL", "Contract Police Operations", "SEC", "Policing of Old Detroit under contract", "police",
             ["sec", "det", "ed", "co"]),
            ("DEL", "Delta Township Project Office", "URB", "Planning and permits", "urban", ["urb", "det", "delta"]),
            ("CNS", "Construction Management", "URB", "Building sites and contractors", "urban", ["urb", "det", "delta"]),
            ("HPL", "Health Plans Administration", "HLT", "Members, claims and providers", "health",
             ["hlt", "na", "plans"]),
            ("HOS", "Hospital Network Detroit", "HLT", "Three hospitals", "health", ["hlt", "det"]),
            ("RET", "Retail & E-commerce", "CGD", "Web shop and stores", "consumer", ["cons", "na"]),
            ("MFG", "Manufacturing North America", "CGD", "Two factories", "consumer", ["cons", "na"]),
            ("EUH", "Health Plans Europe", "EUR", "Health plans sold through EU insurers", "eu",
             ["hlt", "eur", "plans"]),
            ("EUS", "Sales Europe", "EUR", "Consumer products in the EU", "eu", ["cons", "eur"]),
            ("APM", "Manufacturing Asia", "APC", "Contract and own production", "apac", ["cons", "ap"]),
            ("SIT", "Corporate IT", "SHS", "Infrastructure and applications", "cio", ["it"]),
            ("SSC", "Information Security", "SHS", "Security operations and identity", "ciso", ["secfn"]),
            ("SFI", "Finance", "SHS", "Treasury and accounting", "cfo", ["fin"]),
            ("SLG", "Legal & Privacy", "SHS", "Legal, compliance and data protection", "gc", ["legal"]),
            ("SHR", "Human Resources", "SHS", "People and payroll", "hr", ["people"]),
            ("SVM", "Vendor Management", "SHS", "Outsourcing, contracts and supplier oversight", "vendor", ["vm"])):
        b.unit(code, name, parent, desc, owner, nodes=nodes)
    svc.add_delegate(b.units["SLG"], b.people["dpo"])
    svc.add_delegate(b.units["SIT"], b.people["ciso"])

    source = svc.create_asset(b.units["ROB"], "ED-290 and CO-1 source code", "information",
                              "Firmware and control software, partly written by Bangalore Code Works", "critical",
                              value=40_000_000).id
    members = svc.create_asset(b.units["HPL"], "Health plan member database", "information",
                               "2.1 million members (US and EU) incl. health data", "critical", value=5_000_000).id
    dc = svc.create_asset(b.units["SIT"], "Motor City data centre hall B", "physical",
                          "Our racks in the hosting provider's own data centre", "high", value=12_000_000).id

    # Third parties: the GDPR chain behind the health plans and the outsourced development
    b.supplier("stratus", "Stratus Cloud Inc", owner="cio", tier="CRITICAL", country="US",
               description="Public cloud: development and test for the vendor, EU member portal, off-site backups "
                           "(sub-processor of personal data)", processes_personal_data=True,
               data_locations=["US", "NL", "IN"], certifications=["ISO 27001", "ISO 27701", "SOC 2 type 2"],
               lei=lei("STRATUSCLOUDINC00"))
    b.supplier("notify", "NotifyNow Messaging B.V.", owner="dpo", tier="IMPORTANT", country="NL",
               description="SMS and e-mail to health plan members (GDPR sub-processor of Motor City Hosting)",
               processes_personal_data=True, data_locations=["NL"], certifications=["ISO 27001"],
               company_number="NL81234567")
    b.supplier("devpipe", "DevPipe SaaS Inc", owner="vendor", tier="STANDARD", country="US",
               description="Source code hosting and build pipelines used by the development vendor",
               data_locations=["US"], certifications=["SOC 2 type 2"])
    b.supplier("bangalore", "Bangalore Code Works Pvt Ltd", ["stratus", "devpipe"], "vendor", tier="CRITICAL",
               country="IN", description="Outsourced development of ED-290 firmware, CO-1 software and the health "
                                         "plan portals; test data may contain personal data",
               processes_personal_data=True, data_locations=["IN", "US"], certifications=["ISO 27001", "CMMI 3"],
               contract_start="2024-07-01", contract_end="2027-06-30", next_review="2027-01-15", exit_plan=False,
               lei=lei("BANGALORECODEWRKS"))
    b.supplier("motorcity", "Motor City Hosting LLC", ["stratus", "notify"], "cio", tier="CRITICAL", country="US",
               description="Runs its own data centre in Detroit: police dispatch and health plan administration "
                           "(processor of personal data)", processes_personal_data=True, data_locations=["US"],
               certifications=["ISO 27001", "ISAE 3402 type 2", "HITRUST"], contract_start="2022-01-01",
               contract_end="2028-12-31", next_review="2027-03-31", exit_plan=True, lei=lei("MOTORCITYHOSTING0"))
    b.supplier("medclaims", "MedClaims Processing Ltd", ["stratus"], "eu", tier="IMPORTANT", country="IE",
               description="Claims handling for the EU health plans (processor; uses Stratus as sub-processor)",
               processes_personal_data=True, data_locations=["IE", "NL"], certifications=["ISO 27001", "ISO 27701"])
    b.supplier("servo", "Precision Servo Components Ltd", owner="robotics", tier="IMPORTANT", country="CN",
               description="Actuators for the ED-290", certifications=["ISO 9001"])
    b.supplier("steel", "Detroit Steel & Concrete Inc", owner="urban", tier="IMPORTANT", country="US",
               description="Main contractor for Delta Township phase 1")

    b.service("dispatch", "POL", "Police dispatch and patrol support", ["motorcity"], "police", criticality="CRITICAL",
              rto_hours=1, rpo_hours=0.1, outage_cost_per_hour=40_000, ict_service_type="Data management and hosting",
              data_locations=["US"])
    b.service("edfleet", "ROB", "ED-290 fleet operations", ["bangalore", "servo"], "robotics", criticality="CRITICAL",
              asset_ids=[source], rto_hours=8, outage_cost_per_hour=20_000)
    b.service("plans", "HPL", "Health plan administration", ["motorcity", "notify"], "health", criticality="CRITICAL",
              asset_ids=[members, dc], rto_hours=4, rpo_hours=1, outage_cost_per_hour=15_000,
              ict_service_type="Software as a service (SaaS)", data_locations=["US", "NL"])
    b.service("euportal", "EUH", "EU member portal", ["stratus", "medclaims", "notify", "bangalore"], "eu",
              criticality="HIGH", rto_hours=8, rpo_hours=1, outage_cost_per_hour=6_000,
              ict_service_type="Software as a service (SaaS)", data_locations=["NL", "IE"])
    b.service("shop", "RET", "Consumer web shop", ["stratus"], "consumer", criticality="HIGH", rto_hours=2,
              outage_cost_per_hour=18_000)
    b.service("build", "CNS", "Delta Township construction", ["steel"], "urban", criticality="MEDIUM",
              outage_cost_per_hour=2_000)

    svc.create_customer("City of Old Detroit (police services contract)", sector="municipal",
                        regulations=["NIS2_ESSENTIAL"], service_ids=[b.services["dispatch"], b.services["edfleet"]],
                        contract_value=120_000_000, critical_function=True, notification_hours=2, audit_rights=True,
                        account_owner_id=b.people["svp"], penalty_per_hour=25_000, penalty_grace_hours=1,
                        penalty_cap=2_000_000, contract_end="2030-12-31")
    svc.create_customer("Delta Township Development Authority", sector="public", service_ids=[b.services["build"]],
                        contract_value=300_000_000, account_owner_id=b.people["urban"], penalty_per_hour=1_000,
                        penalty_grace_hours=72, penalty_cap=10_000_000)
    svc.create_customer("EuroCare Mutual Insurance", sector="finance", regulations=["DORA", "GDPR"],
                        service_ids=[b.services["euportal"]], contract_value=18_000_000, critical_function=True,
                        notification_hours=4, audit_rights=True, exit_support=True, account_owner_id=b.people["eu"],
                        penalty_per_hour=5_000, penalty_grace_hours=4, penalty_cap=750_000)
    svc.create_customer("Great Lakes Employers' Health Alliance", sector="healthcare", regulations=["OTHER"],
                        service_ids=[b.services["plans"]], contract_value=45_000_000, notification_hours=24,
                        account_owner_id=b.people["health"], penalty_per_hour=3_000, penalty_grace_hours=8,
                        penalty_cap=1_000_000)

    # Risks, placed in the matrix; business areas and programmes name their owner of each risk
    R = b.risk
    R("ed290", "ROB", "ED-290 lethal malfunction", "operational", owner="robotics", events=[
        {"name": "Target misidentification", "frequency": P(0.15),
         "consequences": [{"name": "Liability", "impact": LN(2_000_000, 60_000_000)},
                          {"name": "Programme delay", "impact": LN(1_000_000, 15_000_000)}]},
        {"name": "Firmware crash in the field", "frequency": P(1.2), "impact": LN(50_000, 1_000_000)}],
      services=["edfleet"], suppliers=["bangalore"], asset_ids=[source], nodes=["sec", "det", "ed"],
      owners={"area": "svp", "pgm": "robotics"}, safety=(5, 0.03), reputation=(4, 0.1))
    R("directive", "CYB", "Cyborg officer acts on an undisclosed directive", "compliance", B(0.08),
      LN(5_000_000, 150_000_000), "cyb", nodes=["sec", "co", "legal"], owners={"area": "svp", "pgm": "cyb"},
      reputation=(5, 0.6))
    R("cyborgmed", "CYB", "Cyborg officer biological failure", "operational", P(0.3), LN(500_000, 8_000_000), "cyb",
      nodes=["sec", "co"], owners={"area": "svp", "pgm": "cyb"}, safety=(4, 0.3))
    R("firmware", "ROB", "Defect in outsourced firmware", "operational", P(2.0), SH(10_000, 150_000, 1_500_000),
      "robotics", suppliers=["bangalore"], services=["edfleet"], nodes=["sec", "ed", "vm"],
      owners={"area": "svp", "pgm": "robotics"}, evidence_categories=["vendor defect"])
    R("backdoor", "SSC", "Backdoor in outsourced code", "cyber", B(0.04), LN(2_000_000, 80_000_000), "ciso",
      suppliers=["bangalore", "devpipe"], asset_ids=[source], nodes=["secfn", "ed"],
      owners={"area": "svp", "pgm": "robotics"})
    R("codeleak", "SVM", "Source code leak at the development vendor", "cyber", B(0.07), LN(1_000_000, 30_000_000),
      "vendor", suppliers=["bangalore", "devpipe"], asset_ids=[source], nodes=["vm", "ed"],
      owners={"area": "svp", "pgm": "robotics"})
    R("vendorexit", "SVM", "Development vendor fails or walks away", "operational", B(0.05),
      PE(2_000_000, 6_000_000, 25_000_000), "vendor", suppliers=["bangalore"], nodes=["vm", "ed"],
      owners={"area": "svp", "pgm": "robotics"})
    R("servo", "ROB", "Actuator supply disruption", "operational", P(0.4), LN(300_000, 6_000_000), "robotics",
      suppliers=["servo"], nodes=["sec", "ed"], owners={"area": "svp", "pgm": "robotics"})
    R("sla", "POL", "Police contract SLA penalties", "financial", P(4.0), PE(10_000, 60_000, 400_000), "police",
      services=["dispatch"], nodes=["sec", "det"], owners={"area": "svp"})
    R("dispatch", "POL", "Dispatch system outage", "operational", P(1.5), LN(20_000, 400_000), "police",
      suppliers=["motorcity"], services=["dispatch"], outage_hours=LN(0.5, 12), nodes=["sec", "det", "it"],
      owners={"area": "svp"}, evidence_categories=["hosting outage"])
    R("strike", "POL", "Police officers' strike", "operational", B(0.15), LN(2_000_000, 30_000_000), "police",
      nodes=["sec", "det", "people"], owners={"area": "svp", "pgm": "cyb"}, reputation=(3, 0.8))
    R("overrun", "DEL", "Delta Township cost overrun", "strategic", P(0.6), SH(2_000_000, 10_000_000, 60_000_000),
      "urban", nodes=["urb", "det", "delta"], owners={"area": "urban", "pgm": "urban"})
    R("unrest", "DEL", "Community resistance in Old Detroit", "reputation", B(0.2), LN(1_000_000, 40_000_000), "urban",
      nodes=["urb", "det", "delta"], owners={"area": "urban", "pgm": "urban"}, reputation=(3, 0.6))
    R("sitefatal", "CNS", "Construction site fatality", "hazard", P(0.1), LN(500_000, 10_000_000), "urban",
      nodes=["urb", "delta"], owners={"area": "urban", "pgm": "urban"}, safety=(4, 0.5))
    R("permits", "DEL", "Permits withdrawn by the city council", "compliance", B(0.08), LN(5_000_000, 80_000_000),
      "urban", nodes=["urb", "delta", "legal"], owners={"area": "urban", "pgm": "urban"})
    R("steel", "CNS", "Steel and concrete price spike", "financial", P(0.5), LN(1_000_000, 15_000_000), "urban",
      suppliers=["steel"], nodes=["urb", "delta"], owners={"area": "urban", "pgm": "urban"})
    R("memberbreach", "HPL", "Health plan member data breach", "compliance", owner="dpo", events=[
        {"name": "Breach at the in-house data centre", "frequency": P(0.05), "impact": LN(500_000, 20_000_000)},
        {"name": "Breach at the cloud backup", "frequency": P(0.02), "impact": LN(1_000_000, 40_000_000)},
        {"name": "Misuse at the SMS sub-processor", "frequency": P(0.04), "impact": LN(100_000, 5_000_000)}],
      suppliers=["motorcity", "stratus", "notify"], asset_ids=[members], services=["plans"],
      nodes=["hlt", "plans", "legal"], owners={"area": "health", "pgm": "health"}, reputation=(4, 0.5),
      evidence_categories=["data breach"])
    R("plansdown", "HPL", "Health plan administration outage", "operational", P(1.0), LN(30_000, 800_000), "health",
      suppliers=["motorcity"], services=["plans"], outage_hours=LN(1, 36), nodes=["hlt", "plans", "it"],
      owners={"area": "health", "pgm": "health"}, evidence_categories=["hosting outage"])
    R("claims", "HPL", "Claims fraud", "financial", P(5.0), LN(5_000, 120_000), "health", nodes=["hlt", "plans"],
      owners={"area": "health", "pgm": "health"})
    R("malpractice", "HOS", "Medical malpractice", "compliance", P(2.0), LN(100_000, 5_000_000), "health",
      nodes=["hlt", "det"], owners={"area": "health"}, safety=(3, 0.3))
    R("healthreg", "HLT", "Health regulator sanction", "compliance", B(0.06), LN(1_000_000, 25_000_000), "health",
      nodes=["hlt", "legal"], owners={"area": "health"})
    R("transfer", "EUH", "Unlawful transfer of EU personal data to India and the US", "compliance", B(0.1),
      LN(500_000, 40_000_000), "dpo", suppliers=["bangalore", "stratus"], nodes=["eur", "legal", "hlt", "plans"],
      owners={"area": "health", "pgm": "health"}, reputation=(3, 0.5))
    R("eubreach", "EUH", "EU member portal breach (GDPR Art. 33)", "compliance", B(0.05), LN(300_000, 15_000_000),
      "eu", suppliers=["medclaims", "stratus"], services=["euportal"], nodes=["eur", "hlt", "plans"],
      owners={"area": "health", "pgm": "health"}, reputation=(3, 0.6))
    R("dora", "EUH", "DORA obligations towards EuroCare not met", "compliance", B(0.1),
      PE(200_000, 1_000_000, 6_000_000), "eu", nodes=["eur", "hlt", "vm"], owners={"area": "health"})
    R("subproc", "SLG", "Sub-processor added without the customer's approval", "compliance", P(0.3),
      LN(50_000, 2_000_000), "dpo", suppliers=["notify", "medclaims", "stratus"], nodes=["legal", "eur"],
      owners={"area": "health", "pgm": "health"})
    R("dpia", "SLG", "New processing without a DPIA", "compliance", P(0.5), LN(20_000, 500_000), "dpo",
      nodes=["legal"])
    R("eusales", "EUS", "EU market entry fails", "strategic", B(0.3), PE(1_000_000, 4_000_000, 15_000_000), "eu",
      nodes=["cons", "eur"], owners={"area": "consumer"})
    R("recall", "MFG", "Consumer product recall", "operational", B(0.1), LN(2_000_000, 30_000_000), "consumer",
      nodes=["cons", "na"], owners={"area": "consumer"}, safety=(2, 0.2))
    R("shopdown", "RET", "Web shop outage on peak days", "operational", P(1.0), LN(50_000, 2_000_000), "consumer",
      suppliers=["stratus"], services=["shop"], outage_hours=LN(1, 12), nodes=["cons", "it"],
      owners={"area": "consumer"}, evidence_categories=["cloud outage"])
    R("cardfraud", "RET", "Card fraud and chargebacks", "financial", P(12.0), LN(1_000, 20_000), "consumer",
      nodes=["cons", "fin"], owners={"area": "consumer"})
    R("factory", "APM", "Factory disruption in Asia-Pacific", "operational", P(0.3), LN(1_000_000, 20_000_000), "apac",
      nodes=["cons", "ap"], owners={"area": "consumer"})
    R("ransom", "SIT", "Ransomware across OCP", "cyber", P(0.15), LN(1_000_000, 40_000_000), "ciso",
      residual_frequency=P(0.06), services=["dispatch", "plans", "shop"], nodes=["it"],
      evidence_categories=["ransomware"], reputation=(3, 0.6))
    R("dcfire", "SIT", "Fire at the Motor City data centre", "hazard", B(0.01), LN(5_000_000, 100_000_000), "cio",
      suppliers=["motorcity"], asset_ids=[dc], outage_hours=LN(48, 720), nodes=["it", "det"])
    R("region", "SIT", "Cloud region outage", "operational", P(0.5), LN(50_000, 2_000_000), "cio",
      suppliers=["stratus"], outage_hours=LN(1, 24), nodes=["it"], evidence_categories=["cloud outage"])
    R("concentration", "SVM", "Dependence on one hosting provider", "strategic", B(0.05), LN(5_000_000, 60_000_000),
      "vendor", suppliers=["motorcity"], nodes=["vm"])
    R("takeover", "SSC", "Account takeover via phishing", "cyber", P(3.0), LN(3_000, 80_000), "ciso",
      nodes=["secfn"], evidence_categories=["phishing"])
    R("misconduct", "SLG", "Executive misconduct and power struggle", "compliance", B(0.1),
      LN(5_000_000, 200_000_000), "gc", nodes=["legal"], reputation=(5, 0.4))
    R("insidertrading", "SLG", "Insider trading on contract news", "compliance", B(0.05), LN(1_000_000, 20_000_000),
      "gc", nodes=["legal"])
    R("bribery", "SLG", "Corruption in public contracts", "compliance", B(0.04), LN(5_000_000, 100_000_000), "gc",
      nodes=["legal", "det"], reputation=(4, 0.8))
    R("payfraud", "SFI", "Payment fraud", "financial", P(0.6), LN(20_000, 600_000), "cfo", nodes=["fin"],
      evidence_categories=["payment fraud"])
    R("fx", "SFI", "Currency exposure (EUR and SGD)", "financial", P(1.0), LN(200_000, 5_000_000), "cfo",
      nodes=["fin"])
    R("engineers", "SHR", "Loss of key robotics engineers", "operational", owner="hr", method="iso27005",
      method_inputs={"likelihood": 4, "consequence": 3,
                     "rationale": "Competitors hire from the ED-290 team; replacement takes 9 months"},
      nodes=["people", "ed"])

    C = b.control
    C("sdlc", "SVM", "Secure development requirements in the vendor contract", ["firmware", "backdoor"], "vendor",
      control_type="DIRECTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=3,
      frequency_reduction=0.3, annual_cost=60_000, iso_refs=["A.8.30"])
    C("codereview", "SSC", "Independent review of vendor deliveries", ["backdoor", "firmware"], "ciso",
      control_type="DETECTIVE", implementation_status="IN_PROGRESS", in_place=0.4, frequency_reduction=0.5,
      implementation_cost=250_000, annual_cost=400_000, iso_refs=["A.8.29"])
    C("escrow", "SVM", "Source code escrow and exit plan", ["vendorexit"], "vendor", control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, impact_reduction=0.5, annual_cost=40_000)
    C("vdi", "SSC", "Vendor access only through virtual desktops", ["codeleak"], "ciso", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.6, annual_cost=180_000)
    C("synthetic", "SLG", "Synthetic test data for the vendor", ["transfer"], "dpo", control_type="PREVENTIVE",
      frequency_reduction=0.7, implementation_cost=300_000, annual_cost=50_000,
      description="No personal data leaves the EU for development and test")
    C("scc", "SLG", "Standard contractual clauses and transfer impact assessments", ["transfer"], "dpo",
      control_type="DIRECTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=2, impact_reduction=0.4,
      annual_cost=30_000)
    C("register", "SLG", "Sub-processor register and approval workflow", ["subproc"], "dpo", control_type="PREVENTIVE",
      implementation_status="IN_PROGRESS", in_place=0.5, frequency_reduction=0.7, implementation_cost=80_000,
      annual_cost=25_000)
    C("cmk", "SSC", "Encryption with keys we hold", ["memberbreach", "eubreach"], "ciso",
      events=[("memberbreach", "Breach at the cloud backup")], control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, impact_reduction=0.6, annual_cost=90_000)
    C("smsdlp", "SSC", "Minimised data to the SMS sub-processor", ["memberbreach"], "dpo",
      events=[("memberbreach", "Misuse at the SMS sub-processor")], control_type="PREVENTIVE",
      frequency_reduction=0.5, implementation_cost=40_000, annual_cost=10_000)
    C("dcaudit", "SVM", "Annual audit of Motor City Hosting", ["memberbreach", "plansdown", "dispatch"], "vendor",
      events=[("memberbreach", "Breach at the in-house data centre")], control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.2, annual_cost=70_000)
    C("suppression", "SIT", "Gas fire suppression in hall B", ["dcfire"], "cio", control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, impact_reduction=0.6, annual_cost=50_000)
    C("failover", "SIT", "Fail-over to the cloud for dispatch and health plans", ["dcfire", "plansdown", "dispatch",
                                                                                     "concentration"], "cio",
      control_type="CORRECTIVE", impact_reduction=0.5, implementation_cost=3_500_000, annual_cost=900_000)
    C("edr", "SSC", "EDR on all endpoints", ["ransom"], "ciso", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.6, annual_cost=600_000)
    C("backups", "SIT", "Offline backups", ["ransom"], "cio", control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, impact_reduction=0.5, annual_cost=200_000)
    C("mfa", "SSC", "Phishing-resistant MFA", ["takeover", "ransom"], "ciso", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.6, annual_cost=150_000)
    C("fieldtest", "ROB", "ED-290 field test protocol", ["ed290"], "robotics",
      events=[("ed290", "Target misidentification")], control_type="PREVENTIVE",
      implementation_status="IN_PROGRESS", in_place=0.3, frequency_reduction=0.5, implementation_cost=2_000_000,
      annual_cost=500_000)
    C("killswitch", "ROB", "Remote kill switch on every ED-290", ["ed290"], "robotics",
      events=[("ed290", "Target misidentification")], control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, impact_reduction=0.6, failure_rate=0.1,
      annual_cost=100_000)
    C("directiveaudit", "SLG", "Audit of all cyborg directives", ["directive"], "gc", control_type="DETECTIVE",
      frequency_reduction=0.6, implementation_cost=400_000, annual_cost=150_000)
    C("cybmed", "CYB", "Medical monitoring of cyborg officers", ["cyborgmed"], "cyb", control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.5, annual_cost=800_000)
    C("servo2", "ROB", "Second actuator supplier", ["servo"], "robotics", control_type="PREVENTIVE",
      frequency_reduction=0.4, implementation_cost=1_500_000, annual_cost=200_000)
    C("slamon", "POL", "Dispatch SLA monitoring", ["sla"], "police", control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, impact_reduction=0.3, annual_cost=60_000)
    C("liaison", "DEL", "Community liaison programme", ["unrest"], "urban", control_type="DIRECTIVE",
      implementation_status="IN_PROGRESS", in_place=0.4, frequency_reduction=0.3, annual_cost=1_200_000)
    C("fixedprice", "CNS", "Fixed-price construction contracts", ["overrun", "steel"], "urban",
      control_type="CORRECTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=3, impact_reduction=0.3,
      annual_cost=0)
    C("sitesafety", "CNS", "Site safety management", ["sitefatal"], "urban", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.5, annual_cost=900_000)
    C("claimsai", "HPL", "Claims fraud analytics", ["claims"], "health", control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.4, annual_cost=300_000)
    C("clinical", "HOS", "Clinical governance", ["malpractice"], "health", control_type="DIRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.3, annual_cost=400_000)
    C("doraregister", "EUH", "DORA register of information and exit plans", ["dora"], "eu",
      control_type="DIRECTIVE", implementation_status="IN_PROGRESS", in_place=0.6, frequency_reduction=0.5,
      implementation_cost=150_000, annual_cost=40_000)
    C("producttest", "MFG", "Product safety testing", ["recall"], "consumer", control_type="DETECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.4, annual_cost=500_000)
    C("3ds", "RET", "3-D Secure on card payments", ["cardfraud"], "consumer", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, frequency_reduction=0.6, annual_cost=30_000)
    C("multiregion", "RET", "Multi-region web shop", ["shopdown", "region"], "consumer", control_type="CORRECTIVE",
      impact_reduction=0.6, implementation_cost=600_000, annual_cost=200_000)
    C("foureyes", "SFI", "Four-eyes approval of payments", ["payfraud"], "cfo", control_type="PREVENTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=3, frequency_reduction=0.5, annual_cost=50_000)
    C("hedge", "SFI", "Currency hedging", ["fx"], "cfo", control_type="CORRECTIVE",
      implementation_status="IMPLEMENTED", effectiveness_rating=4, impact_reduction=0.6, annual_cost=120_000)
    C("insiderlist", "SLG", "Insider lists and closed trading windows", ["insidertrading"], "gc",
      control_type="PREVENTIVE", implementation_status="IMPLEMENTED", effectiveness_rating=3,
      frequency_reduction=0.6, annual_cost=20_000)
    C("ethics", "SLG", "Board ethics committee", ["misconduct", "bribery"], "gc", control_type="DIRECTIVE",
      frequency_reduction=0.4, annual_cost=250_000)

    b.driver("oversight", "Vendor oversight maturity", "vendor",
             {"firmware": (1.0, 0.0), "backdoor": (1.2, 0.0), "codeleak": (1.0, 0.0), "transfer": (1.0, 0.0),
              "subproc": (1.2, 0.0)}, uncertainty=1.4, indicator="Share of vendor deliveries passing review")
    b.driver("crime", "Crime level in Old Detroit", "police",
             {"sla": (1.5, 0.0), "unrest": (1.0, 0.0), "strike": (0.8, 0.0), "ed290": (0.5, 0.0)},
             uncertainty=1.5, indicator="Violent crimes per 1,000 residents")
    b.driver("governance", "Corporate governance culture", "chair",
             {"misconduct": (1.5, 0.0), "insidertrading": (1.0, 0.0), "bribery": (1.2, 0.0), "directive": (1.0, 0.0)},
             uncertainty=1.6, indicator="Board evaluation score")
    C("oversightpgm", "SVM", "Vendor oversight programme", [], "vendor", control_type="DIRECTIVE",
      driver_id=b.drivers["oversight"], driver_reduction=0.3, implementation_cost=300_000, annual_cost=250_000)

    for a, z, rho, why in (
            ("ed290", "directive", 0.3, "Both follow from the same rushed programme culture"),
            ("backdoor", "codeleak", 0.5, "Both happen through the vendor's development environment"),
            ("memberbreach", "eubreach", 0.4, "Shared code base and the same attackers"),
            ("dcfire", "plansdown", 0.6, "The same data centre"),
            ("unrest", "strike", 0.5, "Both rise with crime and cuts"),
            ("misconduct", "bribery", 0.5, "Same executives, same culture")):
        svc.create_correlation(b.risks[a], b.risks[z], rho, rationale=why)
    svc.create_appetite("Group risk appetite", owner_id=b.people["chair"],
                        points=[{"loss": 50_000_000, "probability": 0.05},
                                {"loss": 250_000_000, "probability": 0.005}],
                        statement="Shareholders accept a bad year; not one that costs a quarter of a billion.")
    svc.create_appetite("Security Concepts tolerance", business_unit_id=b.units["SEC"], owner_id=b.people["svp"],
                        points=[{"loss": 20_000_000, "probability": 0.05}])
    svc.create_appetite("Healthcare tolerance", business_unit_id=b.units["HLT"], owner_id=b.people["health"],
                        points=[{"loss": 10_000_000, "probability": 0.05}, {"loss": 40_000_000, "probability": 0.01}])
    svc.create_scenario("Development vendor offline for a month", likelihood="once in 20 years",
                        outage_supplier_id=b.suppliers["bangalore"], outage_hours=720)
    svc.create_scenario("Motor City data centre down for 72 hours", likelihood="once in 25 years",
                        outage_supplier_id=b.suppliers["motorcity"], outage_hours=72)
    svc.create_scenario("Crime wave in Old Detroit", likelihood="plausible within 3 years",
                        driver_levels={b.drivers["crime"]: 1.6})
    svc.create_scenario("EU-US data transfers ruled unlawful again", likelihood="plausible within 5 years",
                        risk_factors={b.risks["transfer"]: {"frequency": 4.0}, b.risks["subproc"]: {"frequency": 2.0}})

    for key, name, crit, svcs, owner, unit, kpi, tol in (
            ("police", "Old Detroit police contract delivered within SLA", "MISSION_CRITICAL", ["dispatch"], "svp",
             None, "Dispatch available 99.95%", (5_000_000, 0.05)),
            ("ed", "ED-290 certified for city deployment by 2027", "IMPORTANT", ["edfleet"], "robotics", "ROB",
             "Certification by the city", None),
            ("delta", "Delta Township phase 1 completed", "IMPORTANT", ["build"], "urban", "URB",
             "Phase 1 handed over", (60_000_000, 0.1)),
            ("gdpr", "EU health plans compliant with GDPR and DORA", "MISSION_CRITICAL", ["euportal"], "eu", "EUR",
             "No reportable breach; register complete", (5_000_000, 0.05))):
        o = svc.create_objective(name, criticality=crit, service_ids=[b.services[s] for s in svcs],
                                 owner_id=b.people[owner], business_unit_id=b.units[unit] if unit else None, kpi=kpi,
                                 target_date="2027-12-31",
                                 **({"tolerance_loss": tol[0], "tolerance_probability": tol[1]} if tol else {}))
        b.objectives[key] = o.id
    svc.update_risk(b.risks["firmware"], objective_ids=[b.objectives["ed"]])
    svc.update_risk(b.risks["overrun"], objective_ids=[b.objectives["delta"]])
    svc.update_risk(b.risks["transfer"], objective_ids=[b.objectives["gdpr"]])

    svc.create_incident("Power failure at Motor City Hosting, dispatch down 3 hours", "2026-08-22T21:05",
                        status="CLOSED", supplier_ids=[b.suppliers["motorcity"]], resolved_at="2026-08-23T00:10",
                        owner_id=b.people["cio"], root_cause="UPS battery failure during a grid outage",
                        financial_impact=135_000, nis2_significant=True,
                        notifications={"nis2:early_warning": "2026-08-22T23:00"})
    svc.create_incident("Developer credentials leaked at Bangalore Code Works", _ago(6), status="CONTAINED",
                        supplier_ids=[b.suppliers["bangalore"]], owner_id=b.people["ciso"],
                        description="Tokens for the build pipeline found in a public repository; "
                                    "test data with member records may have been exposed")
    for d, cat, n, loss in (("2025-04-11", "hosting outage", 1, 45_000), ("2026-08-22", "hosting outage", 1, 135_000),
                            ("2025-10-03", "cloud outage", 1, 80_000), ("2026-03-29", "cloud outage", 2, 150_000),
                            ("2025-07-15", "vendor defect", 5, 210_000), ("2026-06-01", "vendor defect", 3, 95_000),
                            ("2026-01-20", "phishing", 9, 60_000), ("2025-12-02", "payment fraud", 1, 75_000)):
        svc.create_observation(d, cat, count=n, loss=loss, source="Incident log")
    svc.create_benchmark("Illustrative: health data breaches", "data breach",
                         source="Example figure - replace with a real source", year=2025, events_per_year=0.1,
                         loss_p10=500_000, loss_p90=25_000_000, weight=2)
    for ctl, d, kind, status, text in (
            ("codereview", "2026-09-30", "TEST", "PARTIAL", "22 of 30 deliveries reviewed; 4 with critical issues"),
            ("killswitch", "2026-07-14", "TEST", "PASSED", "Kill switch stopped all 12 test units within 2 seconds"),
            ("dcaudit", "2026-05-10", "AUDIT", "PASSED", "ISAE 3402 type 2 without qualifications"),
            ("register", "2026-10-01", "REVIEW", "FAILED", "Two sub-processors in use but not in the register"),
            ("edr", "2026-10-20", "TEST", "PASSED", "Coverage 99.2%")):
        svc.create_control_event(b.controls[ctl], d, event_type=kind, status=status, description=text)
    svc.create_risk_event(b.risks["ed290"], "ED-290 fired on a compliant test subject", "2026-03-02",
                          event_type="INCIDENT", status="CLOSED", financial_impact=8_500_000,
                          description="Board-room demonstration; the unit ignored a dropped weapon")
    svc.create_risk_event(b.risks["subproc"], "MedClaims moved backups to a new cloud region", "2026-09-12",
                          event_type="AUDIT_FINDING", status="OPEN", financial_impact=0)
    svc.create_risk_event(b.risks["firmware"], "Patrol route update bricked 40 units", "2026-06-01",
                          event_type="INCIDENT", status="CLOSED", financial_impact=95_000)
    for title, found, sev, status, due, closed, src, ref, sup in (
            ("Personal data in the vendor's test environment", "2026-09-30", "HIGH", "OPEN", "2026-12-31", None,
             "SUPPLIER", "BCW-2026-04", "bangalore"),
            ("No exit plan for the development vendor", "2026-05-02", "HIGH", "IN_PROGRESS", "2027-03-31", None,
             "AUDIT", "IA-2026-05", "bangalore"),
            ("Sub-processor changes not notified to customers", "2026-10-01", "MEDIUM", "OPEN", "2026-12-15", None,
             "INTERNAL", "PRIV-2026-09", "medclaims"),
            ("UPS maintenance overdue at the data centre", "2026-05-10", "MEDIUM", "CLOSED", "2026-08-31",
             "2026-08-28", "ISAE3402", "MCH-2026-01", "motorcity")):
        svc.create_finding(title, found, severity=sev, status=status, due_at=due, closed_at=closed, source_type=src,
                           reference=ref, supplier_id=b.suppliers[sup])
    svc.create_kri("Findings past their due date", "overdue_findings", green=0, red=3, owner_id=b.people["risk"])
    passing = svc.create_kri("Vendor deliveries passing review", unit="%", green=90, red=70,
                             driver_id=b.drivers["oversight"], driver_at_green=0.8, driver_at_red=1.4,
                             owner_id=b.people["vendor"])
    pending = svc.create_kri("Sub-processor changes awaiting approval", unit="changes", green=0, red=3,
                             owner_id=b.people["dpo"])
    for month, pct, n in (("2026-06-30", 68.0, 4), ("2026-07-31", 72.0, 3), ("2026-08-31", 75.0, 3),
                          ("2026-09-30", 73.0, 2), ("2026-10-31", 81.0, 2)):
        svc.create_kri_reading(passing.id, month, pct)
        svc.create_kri_reading(pending.id, month, n)
    _omin_scenarios(svc, b)


def _omin_scenarios(svc: RiskService, b: _Builder) -> None:
    """The risks' scenarios, and invented reference data saying which may describe the same loss: a cloud region
    outage also takes the dispatch system down (the same scenario), and phishing is how ransomware gets in."""
    scenarios = {
        "OM-HOST-1": ("Loss of a cloud region or hosting site", ["region", "dispatch"]),
        "OM-HOST-2": ("The hosting provider fails", ["concentration"]),
        "OM-HOST-3": ("A data centre is destroyed", ["dcfire"]),
        "OM-CYB-1": ("Account takeover", ["takeover"]),
        "OM-CYB-2": ("Ransomware", ["ransom"]),
        "OM-SUP-1": ("Malicious code from a supplier", ["backdoor"]),
        "OM-SUP-2": ("Defective code from a supplier", ["firmware"]),
        "OM-GDPR-1": ("Personal data transferred unlawfully", ["transfer"]),
        "OM-GDPR-2": ("Processing without the required assessment", ["dpia"]),
    }
    for sid, (_, risks) in scenarios.items():
        for key in risks:
            svc.update_risk(b.risks[key], scenario_ids=[*svc.get_risk(b.risks[key]).scenario_ids, sid])
    svc.update_risk(b.risks["bribery"], scenario_ids=["OM-LEG-1"])  # not in the reference data: a typing error?
    catalogue = {"domain": "OM", "scenarios": [{"id": sid, "title": title} for sid, (title, _) in scenarios.items()]}
    overlap = {"types": {"OM-HOST-1": "Loss", "OM-HOST-2": "Cause", "OM-HOST-3": "Loss", "OM-CYB-1": "Cause",
                         "OM-CYB-2": "Loss", "OM-SUP-1": "Cause", "OM-SUP-2": "Cause", "OM-GDPR-1": "Loss",
                         "OM-GDPR-2": "Cause"},
               "groups": [{"id": "HOST", "label": "Hosting is lost", "members": ["OM-HOST-1", "OM-HOST-2", "OM-HOST-3"],
                           "keep": "OM-HOST-1"},
                          {"id": "INTRUSION", "label": "Phishing is how ransomware gets in",
                           "members": ["OM-CYB-1", "OM-CYB-2"]}]}
    for name, data in (("Omin scenarios", catalogue), ("Omin scenario overlap", overlap)):
        svc.import_reference_data(json.dumps(data).encode(), f"{name}.json", name=name, source="Omin risk office")


DATASETS: Dict[str, Any] = {}  # filled below: name -> (seed function, description)
RELATIVE = ("demo", "demo-history", "demo-large")  # dates relative to the day they are loaded


def _register() -> None:
    from .demo import seed_demo
    from .demo_history import seed_demo_history, seed_demo_large
    DATASETS.update({
        "demo": (seed_demo, "The small demo company as it is today (quick; used by the tests)"),
        "demo-history": (seed_demo_history, "The demo company over 2-3 years, with closed periods (takes minutes)"),
        "demo-large": (seed_demo_large, "A large demo group with about 500 risks, for measuring performance"),
        "wayland-yatani": (seed_wayland_yatani, "Wayland-Yatani Corporation: parent, group functions, subsidiaries"),
        "omin": (seed_omin, "Omin Consumer Products: a matrix with outsourced development and a GDPR chain"),
    })


_register()


def seed(svc: RiskService, name: str, today: Optional[date] = None,
         progress: Optional[Callable[[str], None]] = None) -> None:
    """
    Replaces all data with the named example organisation, marked as demo data. Refused in a workspace
    that holds real data. `today`: the day the dates are relative to (default: today).
    """
    if name not in DATASETS:
        raise ValueError(f"Unknown dataset '{name}'. Choose one of: {', '.join(DATASETS)}")
    svc.check_can_load_example()  # before anything is calculated
    fn = DATASETS[name][0]
    args = (svc, today) if name == "demo" else (svc, today, progress) if name in RELATIVE else (svc,)
    svc.as_one_change(functools.partial(fn, *args))  # one write to disk, and all or nothing


def dataset_names() -> List[str]:
    return list(DATASETS)
