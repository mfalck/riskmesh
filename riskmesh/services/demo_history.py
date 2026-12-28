"""
The demo company over 2-3 years (`riskmesh demo --dataset demo-history`), and a large set of about
500 risks for measuring performance (`--dataset demo-large`). Everything is invented: the company,
its people, suppliers and customers, the hosts and the vulnerabilities in its scans.

The history starts on 1 January two years before the year it is loaded in, and ends on the day it is
loaded. It is built in the order things happened, and the periods are closed with the released
closing method as their ends are passed, so each period has the figures of the data as it was then:
the last two whole years and the last four whole quarters.

What there is to find (the guided tour, services/tour.py, shows where):
* "Sales and Marketing" was split in two, and IT and Software Development were merged into Technology.
* The IT risk tolerance is exceeded.
* A pentest finding is long past its due date.
* Nordic Cloud hosts every service we deliver, and itself depends on one data centre.
* An incident is running now, with NIS2 deadlines counting from the moment the data was loaded.
* Patching got faster year by year (the KRI), and phishing clicks fell after training.
"""

import calendar
import random
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .demo import Dates, start_example
from .risk_service import RiskService

Progress = Callable[[str], None]
ACCEPT_REASON = "Demo data: the uncertain figures were accepted when the demo was loaded"

# -- shorthand for estimates --------------------------------------------------------------------------


def P(rate: float) -> Dict[str, Any]:
    return {"type": "poisson", "rate": rate}


def B(p: float) -> Dict[str, Any]:
    return {"type": "bernoulli", "p": p}


def LN(p10: float, p90: float) -> Dict[str, Any]:
    return {"dist": "lognorm_p10_p90", "p10": p10, "p90": p90}


def PE(low: float, mode: float, high: float) -> Dict[str, Any]:
    return {"dist": "pert", "min": low, "mode": mode, "max": high}


def R3(low: float, mode: float, high: float) -> Dict[str, float]:
    return {"min": low, "mode": mode, "max": high}


# -- the calendar of the story -------------------------------------------------------------------------


def _quarter_end(d: date) -> date:
    """The last day of the last quarter that has ended on or before d."""
    month = (d.month - 1) // 3 * 3 + 3
    end = date(d.year, month, calendar.monthrange(d.year, month)[1])
    if end <= d:
        return end
    return date(d.year, month - 3, calendar.monthrange(d.year, month - 3)[1]) if month > 3 else date(d.year - 1, 12, 31)


def closing_plan(today: date) -> List[Tuple[date, List[str]]]:
    """The periods to close, by their last day: the last two whole years and the last four whole quarters."""
    ends: Dict[date, List[str]] = {}
    for y in (today.year - 2, today.year - 1):
        ends.setdefault(date(y, 12, 31), []).append(str(y))
    end = _quarter_end(today)
    for _ in range(4):
        q = (end.month - 1) // 3 + 1
        ends.setdefault(end, []).append(f"{end.year}-Q{q}")
        start = date(end.year, end.month - 2, 1)
        end = start - timedelta(days=1)
    return sorted((d, sorted(keys)) for d, keys in ends.items())


class _Story:
    """Builds the history in date order, closing each period once its last day has passed."""

    def __init__(self, svc: RiskService, today: date, progress: Optional[Progress]):
        self.svc = svc
        self.today = today
        self.start = date(today.year - 2, 1, 1)
        self.plan = closing_plan(today)
        self.progress = progress or (lambda _text: None)
        self.ids: Dict[str, str] = {}
        self.actions: List[Tuple[date, int, Callable[[str], None]]] = []
        last_quarter = self.plan[-1][0]
        self.training = last_quarter - timedelta(days=45)  # phishing training, in the last closed quarter

    def month(self, months: int, day: int = 1) -> date:
        """A day `months` months after the start (1 January two years ago)."""
        y, m = divmod(self.start.month - 1 + months, 12)
        return date(self.start.year + y, m + 1, min(day, calendar.monthrange(self.start.year + y, m + 1)[1]))

    def days_ago(self, days: int) -> date:
        return self.today - timedelta(days=days)

    def at(self, day: date) -> Callable[[Callable[[str], None]], Callable[[str], None]]:
        """Registers a change that happened on `day`; run() makes them in date order."""
        def register(change: Callable[[str], None]) -> Callable[[str], None]:
            self.actions.append((day, len(self.actions), change))
            return change
        return register

    def run(self) -> None:
        for day, _, change in sorted(self.actions, key=lambda a: (a[0], a[1])):
            change(self.on(day))
        self.actions = []

    def on(self, day: date) -> str:
        """Before something that changes the figures on `day`: close the periods that ended before it."""
        while self.plan and self.plan[0][0] < day:
            self.close(*self.plan.pop(0))
        return day.isoformat()

    def close(self, end: date, keys: List[str]) -> None:
        svc = self.svc
        self.progress(f"Closing {', '.join(keys)} (the figures as they were on {end.isoformat()})")
        run = svc.prepare_closing()
        figures = [u["id"] for u in run.report["closing"]["uncertain"]]
        for key in keys:
            required, svc.require_anchor = svc.require_anchor, False   # invented figures: nobody relies on them
            try:
                svc.close_period(key, note="Demo data", prepare=False,
                                 accept={"run_id": run.id, "figures": figures, "reason": ACCEPT_REASON}
                                 if figures else None)
            finally:
                svc.require_anchor = required

    def finish(self) -> None:
        self.on(self.today + timedelta(days=1))


def seed_demo_history(svc: RiskService, today: Optional[date] = None, progress: Optional[Progress] = None) -> None:
    """Replaces all data with the demo company and its history (only where no real data would be lost)."""
    today = today or date.today()
    start_example(svc, "demo-history", "Demo Company (history)", today,
                  "The invented demo company over 2-3 years: reorganisations, incidents, scans, findings, "
                  "KRI trends and closed periods")
    s = _Story(svc, today, progress)
    s.progress("Building the organisation")
    _founding(s)
    _first_year(s)
    _second_year(s)
    _recent(s)
    s.run()
    _records(s)
    s.finish()


# -- the story ------------------------------------------------------------------------------------------

def _founding(s: _Story) -> None:
    svc, ids = s.svc, s.ids
    day = s.on(s.start)
    hq = svc.create_business_unit("Headquarters", "The main office", code="HQ", organization_type="COMPANY",
                                  lei="DEMO00RISKMESH000138", country="DK", effective_date=day)
    ids["hq"] = hq.id
    for key, name, desc, parent, code in (
            ("fin", "Finance", "Accounting and financial planning", "hq", "FIN"),
            ("hr", "Human Resources", "Employee management", "hq", "HR"),
            ("sm", "Sales and Marketing", "Sales, marketing and customer relations", "hq", "S&M"),
            ("it", "IT", "Information Technology", "hq", "IT"),
            ("dev", "Software Development", "Our own software products", "it", "DEV")):
        ids[key] = svc.create_business_unit(name, desc, ids[parent], code=code, effective_date=day).id

    for key, name, title in (("john", "John Smith", "CFO"), ("jane", "Jane Doe", "CIO"),
                             ("mike", "Mike Johnson", "HR Manager"), ("robert", "Robert Williams", "Sales Manager"),
                             ("david", "David Lee", "Software Architect"), ("eva", "Eva Nielsen", "Risk Manager"),
                             ("ali", "Ali Hassan", "Security Officer"), ("sara", "Sara Berg", "Marketing Lead")):
        ids[key] = svc.create_person(name, title, f"{name.lower().replace(' ', '.')}@example.com").id
    svc.assign_risk_owner(ids["fin"], ids["john"])
    svc.assign_risk_owner(ids["it"], ids["jane"])
    svc.assign_risk_owner(ids["sm"], ids["robert"])
    svc.assign_risk_owner(ids["hq"], ids["eva"])
    svc.add_delegate(ids["it"], ids["david"])
    svc.add_delegate(ids["it"], ids["ali"])
    svc.add_delegate(ids["hr"], ids["mike"])

    ids["db"] = svc.create_asset(ids["it"], "Production Database", "virtual", "Primary database server", "critical",
                                 value=400_000).id
    ids["webapp"] = svc.create_asset(ids["dev"], "Web Application", "virtual", "Customer facing web app", "medium",
                                     value=250_000).id
    ids["records"] = svc.create_asset(ids["fin"], "Financial Records", "information", "Balance sheets and P&L",
                                      "high", value=50_000).id
    ids["office"] = svc.create_asset(ids["hq"], "Office Space", "physical", "Main Headquarters Building", "medium",
                                     value=12_000_000).id

    D = Dates(s.today)
    ids["dc"] = svc.create_supplier("Hyperscale DC GmbH", tier="IMPORTANT", country="DE",
                                    description="Data centre used by our hosting provider", data_locations=["DE"],
                                    certifications=["ISO 27001"], lei="DEMO00HYPERSCALEDC02",
                                    parent_company="Hyperscale Group SE").id
    ids["cloud"] = svc.create_supplier("Nordic Cloud A/S", tier="CRITICAL", country="DK", owner_id=ids["jane"],
                                       description="Hosting of all production systems",
                                       contract_start=day, contract_end=s.month(48).isoformat(),
                                       next_review=D("2026-06-30"), processes_personal_data=True,
                                       data_locations=["DK", "DE"], certifications=["ISO 27001", "ISAE 3402 type 2"],
                                       subcontractor_ids=[ids["dc"]], lei="DEMO00NORDICCLOUD134",
                                       company_number="DK12345678").id
    ids["portal"] = svc.create_service(ids["dev"], "Citizen self-service portal", criticality="CRITICAL",
                                       owner_id=ids["david"], asset_ids=[ids["webapp"], ids["db"]],
                                       supplier_ids=[ids["cloud"]], rto_hours=4, rpo_hours=1,
                                       outage_cost_per_hour=3_000,
                                       description="SaaS portal our customers offer to their citizens",
                                       ict_service_type="Software as a service (SaaS)", data_locations=["DK", "DE"]).id
    ids["payroll"] = svc.create_service(ids["fin"], "Payroll processing", criticality="MEDIUM",
                                        owner_id=ids["john"]).id
    ids["north"] = svc.create_customer("North Municipality", sector="municipal", regulations=["NIS2_IMPORTANT", "GDPR"],
                                       service_ids=[ids["portal"], ids["payroll"]], contract_value=1_800_000,
                                       notification_hours=24, audit_rights=True, account_owner_id=ids["robert"],
                                       contract_end=s.month(54, 30).isoformat(), penalty_per_hour=2_500,
                                       penalty_grace_hours=8, penalty_cap=150_000).id

    ids["ransomware"] = svc.create_risk(
        ids["it"], "Ransomware attack", frequency=P(0.25), impact=LN(200_000, 5_000_000), category="cyber",
        asset_ids=[ids["db"]], owner_id=ids["jane"], service_ids=[ids["portal"]], evidence_categories=["ransomware"],
        description="Workshop estimate: about one attack in four years gets far enough to encrypt systems").id
    ids["outage"] = svc.create_risk(
        ids["it"], "Database outage", frequency=P(2.5), impact=PE(5_000, 25_000, 250_000), category="operational",
        asset_ids=[ids["db"]], owner_id=ids["jane"], supplier_ids=[ids["cloud"]], service_ids=[ids["portal"]],
        outage_hours=LN(1, 24), evidence_categories=["hosting outage"],
        description="From the hosting provider's incident history: 2-3 outages a year").id
    ids["breach"] = svc.create_risk(  # assessed the FAIR way
        ids["dev"], "Web app data breach", method="fair",
        method_inputs={"tef": R3(1, 4, 12), "vulnerability": R3(0.01, 0.02, 0.05),
                       "primary_loss": R3(50_000, 300_000, 2_000_000), "secondary_probability": 0.3,
                       "secondary_loss": R3(100_000, 500_000, 3_000_000),
                       "rationale": "Attack attempts from the WAF logs of a comparable portal; "
                                    "losses from the cost of notifying citizens and customers"},
        category="cyber", asset_ids=[ids["webapp"]], owner_id=ids["david"], service_ids=[ids["portal"]],
        evidence_categories=["data breach"]).id
    ids["fraud"] = svc.create_risk(
        ids["fin"], "Payment fraud", frequency=P(0.6), impact=LN(20_000, 400_000), category="financial",
        asset_ids=[ids["records"]], owner_id=ids["john"], evidence_categories=["payment fraud"],
        description="Insurance claims of the last five years, adjusted for our growth").id
    svc.create_risk(  # assessed the ISO 27005 way
        ids["hr"], "Loss of key personnel", method="iso27005",
        method_inputs={"likelihood": 4, "consequence": 2,
                       "rationale": "Two of five architects left in three years; hiring takes 4-6 months"},
        category="operational", owner_id=ids["mike"])
    ids["churn"] = svc.create_risk(
        ids["sm"], "Major customer churn", frequency=B(0.15), impact=PE(200_000, 600_000, 2_000_000),
        category="strategic", owner_id=ids["robert"]).id
    svc.create_risk(ids["hq"], "Fire at headquarters", frequency=B(0.01), impact=LN(1_000_000, 20_000_000),
                    category="hazard", asset_ids=[ids["office"]],
                    description="Fire statistics for office buildings; the building has sprinklers")

    ids["backups"] = svc.create_control(ids["it"], "Offline backups", control_type="CORRECTIVE",
                                        implementation_status="IMPLEMENTED", effectiveness_rating=4,
                                        owner_id=ids["jane"], risk_ids=[ids["ransomware"]], iso_refs=["A.8.13"],
                                        implementation_cost=80_000, annual_cost=40_000, impact_reduction=0.5).id
    ids["four_eyes"] = svc.create_control(ids["fin"], "Four-eyes approval of payments", control_type="PREVENTIVE",
                                          implementation_status="IMPLEMENTED", effectiveness_rating=3,
                                          owner_id=ids["john"], risk_ids=[ids["fraud"]], annual_cost=25_000,
                                          frequency_reduction=0.5).id
    svc.update_risk(ids["ransomware"], residual_impact=LN(100_000, 2_500_000))  # offline backups
    svc.update_risk(ids["fraud"], residual_frequency=P(0.3))  # four-eyes approval
    ids["edr"] = svc.create_control(ids["it"], "EDR on all endpoints", control_type="PREVENTIVE",
                                    implementation_status="PLANNED", owner_id=ids["jane"],
                                    risk_ids=[ids["ransomware"]], iso_refs=["A.8.7"], implementation_cost=150_000,
                                    annual_cost=90_000, frequency_reduction=0.6).id
    ids["pentest"] = svc.create_control(ids["dev"], "Annual penetration test", control_type="DETECTIVE",
                                        implementation_status="IMPLEMENTED", effectiveness_rating=3,
                                        owner_id=ids["david"], risk_ids=[ids["breach"]], annual_cost=60_000,
                                        frequency_reduction=0.3, iso_refs=["A.8.8"]).id
    svc.create_appetite("Group risk appetite", owner_id=ids["john"],
                        points=[{"loss": 3_000_000, "probability": 0.25}, {"loss": 8_000_000, "probability": 0.05},
                                {"loss": 25_000_000, "probability": 0.005}],
                        statement="We accept a bad year, but losing more than 8m should happen at most "
                                  "once in 20 years and more than 25m at most once in 200 years.")


def _first_year(s: _Story) -> None:
    svc, ids = s.svc, s.ids
    @s.at(s.month(5))
    def step1(day: str) -> None:  # EDR rolled out
        svc.update_control(ids["edr"], implementation_status="IMPLEMENTED", effectiveness_rating=4)
        svc.update_risk(ids["ransomware"], residual_frequency=P(0.1),
                        description="EDR stops most attacks before they spread: about one in ten years now")

    @s.at(s.month(9))
    def step2(day: str) -> None:  # a second customer, and the service it buys
        ids["metering"] = svc.create_service(ids["it"], "Meter data hub", criticality="HIGH", owner_id=ids["jane"],
                                             asset_ids=[ids["db"]], supplier_ids=[ids["cloud"]], rto_hours=8,
                                             rpo_hours=0.25, outage_cost_per_hour=2_000,
                                             ict_service_type="Data management and hosting",
                                             data_locations=["DK", "DE"]).id
        ids["south"] = svc.create_customer("South Energy Grid", sector="energy", regulations=["NIS2_ESSENTIAL", "CER"],
                                           service_ids=[ids["metering"]], contract_value=3_200_000,
                                           notification_hours=12, audit_rights=True, exit_support=True,
                                           account_owner_id=ids["robert"], penalty_per_hour=10_000,
                                           penalty_grace_hours=2, penalty_cap=500_000).id
        svc.update_risk(ids["ransomware"], service_ids=[ids["portal"], ids["metering"]])
        svc.update_risk(ids["outage"], service_ids=[ids["portal"], ids["metering"]])
        ids["late"] = svc.create_risk(
            ids["it"], "Meter data delivered late", frequency=P(1.0), impact=PE(10_000, 40_000, 300_000),
            category="operational", owner_id=ids["jane"], service_ids=[ids["metering"]], supplier_ids=[ids["cloud"]],
            description="Penalties in the contract with South Energy Grid; one late delivery a year expected").id


def _second_year(s: _Story) -> None:
    svc, ids = s.svc, s.ids
    @s.at(s.month(13))
    def step3(day: str) -> None:  # after the first annual review: common causes and dependence
        hygiene = svc.create_driver("Patch and access hygiene", owner_id=ids["jane"], uncertainty=1.4,
                                    indicator="% of critical patches installed within 14 days",
                                    description="How quickly we patch and how tightly we control privileged access")
        ids["hygiene"] = hygiene.id
        svc.create_driver_effect(hygiene.id, ids["ransomware"], frequency_sensitivity=1.2,
                                 rationale="Most ransomware enters through unpatched systems or stolen credentials")
        svc.create_driver_effect(hygiene.id, ids["breach"], frequency_sensitivity=1.0)
        economy = svc.create_driver("Economic climate", owner_id=ids["john"], uncertainty=1.5,
                                    indicator="Customer budget growth; business confidence index",
                                    description="A downturn makes customers leave and fraudsters more active")
        ids["economy"] = economy.id
        svc.create_driver_effect(economy.id, ids["churn"], frequency_sensitivity=1.5)
        svc.create_driver_effect(economy.id, ids["fraud"], frequency_sensitivity=0.8, impact_sensitivity=0.5)
        platform = svc.create_driver("Hosting platform stability", owner_id=ids["jane"], uncertainty=1.3,
                                     indicator="Unplanned downtime minutes per month at Nordic Cloud")
        ids["platform"] = platform.id
        svc.create_driver_effect(platform.id, ids["outage"], frequency_sensitivity=1.0, impact_sensitivity=0.5)
        svc.create_driver_effect(platform.id, ids["late"], frequency_sensitivity=0.8)
        svc.create_correlation(ids["ransomware"], ids["breach"], 0.5,
                               rationale="Same attackers and the same weaknesses in patching and access control")
        svc.create_correlation(ids["ransomware"], ids["outage"], 0.3, rationale="Shared database and hosting platform")
        svc.create_correlation(ids["breach"], ids["churn"], 0.4, rationale="Customers leave after a public data breach")

    @s.at(s.month(14))
    def step4(day: str) -> None:  # Sales and Marketing split in two
        plan = svc.plan_reorganisation([ids["sm"]])
        result = svc.reorganise(
            [ids["sm"]],
            [{"key": "sales", "name": "Sales", "parent_id": ids["hq"], "code": "SAL",
              "risk_owner_id": ids["robert"], "delegate_ids": []},
             {"key": "mkt", "name": "Marketing", "parent_id": ids["hq"], "code": "MKT",
              "risk_owner_id": ids["sara"], "delegate_ids": []}],
            {x["id"]: "sales" for x in plan["items"]}, default="sales", effective_date=day,
            note="Sales and marketing get a manager each, as the customer base grows")
        ids["sales"], ids["mkt"] = result["created"]
        svc.create_risk(ids["mkt"], "Campaign breaches marketing consent rules", frequency=P(0.3),
                        impact=LN(20_000, 600_000), category="compliance", owner_id=ids["sara"],
                        description="Fines and complaints when e-mail campaigns reach people without consent")

    @s.at(s.month(17))
    def step5(day: str) -> None:  # after the data breach: a new assessment, and a WAF ordered
        kept = svc.get_risk(ids["breach"]).method_adjustments  # the pentest still works on top of it
        svc.update_risk(ids["breach"], method_adjustments=kept, method_inputs={
            "tef": R3(2, 6, 15), "vulnerability": R3(0.01, 0.03, 0.06),
            "primary_loss": R3(50_000, 300_000, 2_000_000), "secondary_probability": 0.4,
            "secondary_loss": R3(100_000, 600_000, 3_500_000),
            "rationale": "Raised after the breach through a misconfigured API: attempts were more frequent "
                         "than the WAF logs of the comparable portal suggested"})
        ids["waf"] = svc.create_control(ids["dev"], "Web application firewall", control_type="PREVENTIVE",
                                        implementation_status="IN_PROGRESS", owner_id=ids["david"],
                                        risk_ids=[ids["breach"]], implementation_cost=60_000, annual_cost=25_000,
                                        frequency_reduction=0.4).id

    @s.at(s.month(18))
    def step6(day: str) -> None:  # a bank as customer: DORA, and an e-mail supplier
        ids["mail"] = svc.create_supplier("SecureMail ApS", tier="IMPORTANT", country="DK", owner_id=ids["jane"],
                                          description="E-mail and notification service",
                                          next_review=s.month(30).isoformat(), processes_personal_data=True,
                                          data_locations=["EU"], exit_plan=True, certifications=["ISO 27001"],
                                          company_number="DK87654321").id
        svc.update_service(ids["portal"], supplier_ids=[ids["cloud"], ids["mail"]])
        ids["bank"] = svc.create_customer("East Savings Bank", sector="finance", regulations=["DORA", "GDPR"],
                                          service_ids=[ids["portal"]], contract_value=2_400_000, critical_function=True,
                                          notification_hours=4, audit_rights=True, account_owner_id=ids["robert"],
                                          penalty_per_hour=8_000, penalty_grace_hours=4, penalty_cap=400_000).id
        svc.create_risk(ids["it"], "Missed DORA incident reporting deadline", frequency=P(0.2),
                        impact=LN(50_000, 1_500_000), category="compliance", owner_id=ids["ali"],
                        service_ids=[ids["portal"]],
                        description="The bank must report major ICT incidents within hours, and depends on us to know")

    @s.at(s.month(20))
    def step7(day: str) -> None:  # the WAF in place
        svc.update_control(ids["waf"], implementation_status="IMPLEMENTED", effectiveness_rating=3)

    @s.at(s.month(22))
    def step8(day: str) -> None:  # the board sets a tolerance for IT, and an IT objective
        svc.create_appetite("IT risk tolerance", business_unit_id=ids.get("tech") or ids["it"], owner_id=ids["jane"],
                            points=[{"loss": 1_000_000, "probability": 0.6}, {"loss": 4_000_000, "probability": 0.03}],
                            statement="IT losses above 4m in at most 3 years out of 100.")


def _recent(s: _Story) -> None:
    svc, ids = s.svc, s.ids
    quarters = [end for end, keys in closing_plan(s.today) if any("-Q" in k for k in keys)]
    merge_day = date(quarters[2].year, quarters[2].month - 2, 16)  # early in the third of the four quarters
    @s.at(merge_day)
    def step9(day: str) -> None:  # IT and Software Development become Technology
        units = [ids["it"], ids["dev"]]
        plan = svc.plan_reorganisation(units)
        result = svc.reorganise(
            units, [{"key": "tech", "name": "Technology", "parent_id": ids["hq"], "code": "TECH",
                     "risk_owner_id": ids["jane"], "delegate_ids": [ids["david"], ids["ali"]]}],
            {x["id"]: "tech" for x in plan["items"]}, default="tech", effective_date=day,
            note="One technology department for operations and development")
        ids["tech"] = result["created"][0]

    @s.at(quarters[0] - timedelta(days=45))
    def step10(day: str) -> None:  # better monitoring of the meter data deliveries
        svc.update_risk(ids["late"], frequency=P(0.5),
                        description="Halved after delivery monitoring with alerts was set up")

    @s.at(quarters[1] - timedelta(days=45))
    def step11(day: str) -> None:  # a new kind of fraud
        svc.create_risk(ids.get("tech") or ids["it"], "AI-assisted phishing of finance staff", frequency=P(0.4),
                        impact=LN(30_000, 800_000), category="cyber", owner_id=ids["ali"],
                        description="New: convincing voice and e-mail fakes of managers asking for payments")

    @s.at(merge_day + timedelta(days=30))
    def step12(day: str) -> None:  # the concentration on one provider is seen, and plans are made
        ids["concentration"] = svc.create_risk(
            ids["tech"], "Nordic Cloud fails for days", frequency=B(0.03), impact=LN(300_000, 4_000_000),
            category="third party", owner_id=ids["jane"], supplier_ids=[ids["cloud"], ids["dc"]],
            service_ids=[ids["portal"], ids["metering"]], outage_hours=LN(24, 120),
            description="All our services run at one provider, in one data centre: there is no exit plan yet").id
        svc.create_control(ids["fin"], "Call-back verification of new payees", control_type="PREVENTIVE",
                           owner_id=ids["john"], risk_ids=[ids["fraud"]], implementation_cost=20_000, annual_cost=15_000,
                           frequency_reduction=0.6)
        svc.create_control(ids["tech"], "Second hosting provider", control_type="CORRECTIVE", owner_id=ids["jane"],
                           risk_ids=[ids["outage"], ids["concentration"]], implementation_cost=400_000,
                           annual_cost=120_000, frequency_reduction=0.3, impact_reduction=0.6,
                           description="Also the exit plan DORA asks for")
        svc.create_control(ids["tech"], "Automated patching and privileged access management", control_type="PREVENTIVE",
                           owner_id=ids["jane"], implementation_cost=180_000, annual_cost=70_000,
                           driver_id=ids["hygiene"], driver_reduction=0.35,
                           description="Patches within 72 hours; no standing admin rights")
        svc.create_objective("Citizen portal available to our municipal customers", criticality="MISSION_CRITICAL",
                             service_ids=[ids["portal"]], owner_id=ids["david"],
                             kpi="Availability at least 99.9% per month", tolerance_loss=1_000_000,
                             tolerance_probability=0.05)
        svc.create_objective("Meter data delivered to the energy market on time", criticality="MISSION_CRITICAL",
                             service_ids=[ids["metering"]], owner_id=ids["jane"],
                             kpi="99.5% of daily deliveries before 10:00", tolerance_loss=750_000,
                             tolerance_probability=0.10)
        growth = svc.create_objective(f"Grow sales 10% in {s.today.year + 1}", criticality="IMPORTANT",
                                      business_unit_id=ids["sales"], owner_id=ids["robert"], kpi="Revenue growth",
                                      target_date=date(s.today.year + 1, 12, 31).isoformat())
        svc.update_risk(ids["churn"], objective_ids=[growth.id])
        svc.create_scenario("Data centre down for two days", likelihood="once in 20 years",
                            description="Power and cooling failure at the data centre behind Nordic Cloud",
                            outage_supplier_id=ids["dc"], outage_hours=48)
        svc.create_scenario("Geopolitical crisis", likelihood="plausible within 5 years",
                            description="State-backed cyber campaigns and a recession at the same time",
                            driver_levels={ids["economy"]: 1.5, ids["hygiene"]: 1.3},
                            risk_factors={ids["ransomware"]: {"frequency": 3.0}, ids["breach"]: {"frequency": 2.0}})
        product = svc.create_org_dimension("Product", "What we deliver, across the departments")
        digital = svc.create_org_node(product.id, "Digital services")
        portal_node = svc.create_org_node(product.id, "Customer portal", parent_id=digital.id, owner_id=ids["david"])
        hosting_node = svc.create_org_node(product.id, "Managed hosting", parent_id=digital.id, owner_id=ids["jane"])
        svc.update_business_unit(ids["tech"], dimension_node_ids=[portal_node.id, hosting_node.id],
                                 effective_date=day)
        svc.update_business_unit(ids["fin"], dimension_node_ids=[portal_node.id, hosting_node.id],
                                 effective_date=day)

    @s.at(s.training)
    def step13(day: str) -> None:  # phishing training rolled out
        svc.create_control(ids["hq"], "Phishing awareness training", control_type="DIRECTIVE", owner_id=ids["mike"],
                           risk_ids=[ids["ransomware"], ids["breach"]], implementation_status="IMPLEMENTED",
                           effectiveness_rating=3, implementation_cost=10_000, annual_cost=30_000,
                           frequency_reduction=0.25)
        svc.update_risk(ids["ransomware"], residual_frequency=P(0.075))


# -- dated records: what happened, measured and found ---------------------------------------------------

def _records(s: _Story) -> None:
    svc, ids = s.svc, s.ids
    m, ago = s.month, s.days_ago
    hosting_customers = [ids["north"], ids["south"]]

    # incidents: handled ones over the years, and one running now
    svc.create_incident("Hosting outage, portal down 3 hours", f"{m(7, 12).isoformat()}T09:10", status="CLOSED",
                        supplier_ids=[ids["cloud"]], resolved_at=f"{m(7, 12).isoformat()}T12:20",
                        owner_id=ids["jane"], root_cause="Network change at the hosting provider without a rollback plan",
                        financial_impact=21_000,
                        notifications={f"customer:{ids['north']}": f"{m(7, 12).isoformat()}T10:00"})
    svc.create_incident("Customer data exposed through a misconfigured API", f"{m(16, 9).isoformat()}T14:30",
                        status="CLOSED", owner_id=ids["david"], resolved_at=f"{m(16, 10).isoformat()}T18:00",
                        root_cause="Test endpoint left open after a release", financial_impact=85_000,
                        nis2_significant=False,
                        notifications={f"customer:{ids['north']}": f"{m(16, 10).isoformat()}T09:00"})
    svc.create_incident("Duplicate supplier payment", f"{m(19, 2).isoformat()}T11:00", status="CLOSED",
                        owner_id=ids["john"], resolved_at=f"{m(19, 20).isoformat()}T15:00",
                        root_cause="Invoice registered twice; four-eyes check done by one person", financial_impact=18_500)
    detected = ago(35).isoformat()
    svc.create_incident("Hosting outage, portal down 6 hours", f"{detected}T07:40", status="CLOSED",
                        supplier_ids=[ids["cloud"]], resolved_at=f"{detected}T13:45", owner_id=ids["jane"],
                        root_cause="Failed storage firmware update at the hosting provider", financial_impact=48_000,
                        notifications={f"customer:{c}": f"{detected}T09:15" for c in hosting_customers})
    svc.create_incident("Data centre power loss", Dates.hours_ago(5), status="CONTAINED", supplier_ids=[ids["dc"]],
                        nis2_significant=True, owner_id=ids["jane"],
                        description="Power loss at the data centre behind Nordic Cloud; portal and meter hub down",
                        notifications={"nis2:early_warning": Dates.hours_ago(1)})

    # loss events and near misses under the risks
    for risk, name, when, kind, status, loss, desc in (
            ("fraud", "CEO-fraud attempt", m(3, 4), "NEAR_MISS", "CLOSED", 0, "Fake invoice detected by the bank"),
            ("outage", "Database failover took 40 minutes", m(7, 12), "INCIDENT", "CLOSED", 21_000,
             "Hosting network change"),
            ("ransomware", "Malware in an e-mail attachment blocked", m(11, 20), "NEAR_MISS", "CLOSED", 0,
             "Caught by EDR before it ran"),
            ("breach", "Customer data exposed through a test endpoint", m(16, 9), "INCIDENT", "CLOSED", 85_000,
             "Found by a customer's security team"),
            ("fraud", "Duplicate supplier payment", m(19, 2), "INCIDENT", "CLOSED", 18_500,
             "Invoice paid twice, partly recovered"),
            ("late", "Meter data delivered 3 hours late", m(21, 5), "INCIDENT", "CLOSED", 30_000,
             "Penalty under the contract"),
            ("ransomware", "Phishing with malware attachment", ago(47), "INCIDENT", "INVESTIGATING", 4_200,
             "One laptop infected, isolated by EDR"),
            ("outage", "Portal down 6 hours (storage firmware)", ago(35), "INCIDENT", "CLOSED", 48_000,
             "Failed firmware update at the hosting provider")):
        svc.create_risk_event(ids[risk], name, when.isoformat(), event_type=kind, status=status,
                              description=desc, financial_impact=loss)

    # control tests: quarterly for EDR and restores, twice a year for payments, a pentest a year
    q = 0
    while m(q * 3 + 2, 15) < s.today:
        when = m(q * 3 + 2, 15)
        if when >= m(6):
            svc.create_control_event(ids["edr"], when.isoformat(), event_type="TEST", status="PASSED",
                                     description=f"Quarterly EDR coverage check: {97 + q % 3 * 0.9:.1f}% of endpoints")
        restore = ("PASSED", "Restore test within the 24-hour target") if q % 4 != 3 else \
            ("PARTIAL", "Restore succeeded, but took 30 hours (target 24)")
        svc.create_control_event(ids["backups"], when.isoformat(), event_type="TEST", status=restore[0],
                                 description=restore[1])
        if q % 2 == 1:
            failed = q == 5
            svc.create_control_event(ids["four_eyes"], when.isoformat(), event_type="REVIEW",
                                     status="FAILED" if failed else "PASSED",
                                     description="3 of 40 sampled payments approved by one person only" if failed
                                     else "40 sampled payments, all approved by two people")
        q += 1
    for year_month in (5, 17, 29):
        if m(year_month, 20) < s.today:
            svc.create_control_event(ids["pentest"], m(year_month, 20).isoformat(), event_type="AUDIT",
                                     status="PASSED", description="External penetration test, findings reported")

    # audit and pentest findings: the yearly ISAE 3402 audit in March, the pentest in June
    findings = [
        ("Critical patches not installed within the policy's 14 days", m(2, 15), "HIGH", "A.8.8", "CLOSED",
         m(6, 30), m(6, 20), "ISAE3402", f"ISAE-{s.start.year}-01"),
        ("Leavers' accounts not removed within 5 days", m(2, 15), "MEDIUM", "A.5.18", "CLOSED", m(5, 31), m(5, 2),
         "ISAE3402", f"ISAE-{s.start.year}-02"),
        ("Web server reveals its software version", m(5, 20), "LOW", "A.8.9", "CLOSED", m(8, 31), m(6, 30),
         "PENTEST", f"PT-{s.start.year}-03"),
        ("Critical patches not installed within the policy's 14 days", m(14, 15), "HIGH", "A.8.8", "CLOSED",
         m(18, 30), m(19, 10), "ISAE3402", f"ISAE-{s.start.year + 1}-01"),
        ("Restore tests are not documented", m(14, 15), "MEDIUM", "A.8.13", "CLOSED", m(20, 30), m(21, 2),
         "ISAE3402", f"ISAE-{s.start.year + 1}-02"),
        ("Outdated TLS configuration on the customer portal", m(17, 20), "HIGH", "A.8.24", "IN_PROGRESS",
         ago(-60), None, "PENTEST", f"PT-{s.start.year + 1}-04"),
        ("Shared admin account on the payment server", m(17, 20), "CRITICAL", "A.5.16", "OPEN", ago(100), None,
         "PENTEST", f"PT-{s.start.year + 1}-01"),
        ("No exit plan for the hosting provider", ago(90), "HIGH", "A.5.23", "OPEN", ago(-90), None, "INTERNAL",
         "IA-07"),
    ]
    if m(26, 15) < s.today:
        findings.append(("Critical patches not installed within the policy's 14 days", m(26, 15), "MEDIUM",
                         "A.8.8", "OPEN", ago(-30), None, "ISAE3402", f"ISAE-{s.start.year + 2}-01"))
    for title, found, sev, iso, status, due, closed, src, ref in findings:
        if found < s.today:
            svc.create_finding(title, found.isoformat(), severity=sev, iso_control=iso, status=status,
                               due_at=due.isoformat(), closed_at=closed.isoformat() if closed else None,
                               source_type=src, reference=ref)

    # vulnerability scans every quarter, and the KRIs they feed
    for scanned, content in _scans(s):
        svc.import_scan(content, f"scan-{scanned.isoformat()}.csv", source="Quarterly scan (demo)",
                        scan_date=scanned.isoformat())
    svc.create_kri("Critical patches within 14 days", "patched_within_days",
                   params={"window": 120, "max_scan_age": 100},      # they scan every quarter
                   green=90, red=60, driver_id=ids["hygiene"], driver_at_green=0.8, driver_at_red=1.4,
                   owner_id=ids["jane"], description="Share of critical vulnerabilities fixed within 14 days")
    svc.create_kri("Open critical vulnerabilities", "open_vulnerabilities", params={"max_scan_age": 100},
                   green=0, red=5, owner_id=ids["jane"])
    svc.create_kri("Findings past their due date", "overdue_findings", green=0, red=3, owner_id=ids["eva"])
    phishing = svc.create_kri("Phishing simulation click rate", unit="%", green=3, red=8, driver_id=ids["hygiene"],
                              driver_at_green=0.9, driver_at_red=1.3, owner_id=ids["mike"],
                              description="Monthly simulation; awareness training was rolled out in "
                                          f"{s.training.strftime('%B %Y')}")
    downtime = svc.create_kri("Unplanned downtime at Nordic Cloud", unit="minutes", green=30, red=120,
                              driver_id=ids["platform"], driver_at_green=0.9, driver_at_red=1.3,
                              owner_id=ids["jane"], description="Minutes a month, from the provider's reports")
    rng = random.Random(2024)
    month = 6
    while m(month + 1) - timedelta(days=1) < s.today:
        end = m(month + 1) - timedelta(days=1)
        age = (s.today - end).days
        trend = 11.0 - 4.0 * month / 30 - (3.0 if end > s.training else 0.0)
        svc.create_kri_reading(phishing.id, end.isoformat(), round(max(1.5, trend + rng.uniform(-1.2, 1.2)), 1))
        spike = 190 if end.month == m(7).month and end.year == m(7).year else 0
        svc.create_kri_reading(downtime.id, end.isoformat(),
                               round(spike + rng.uniform(5, 70) + (330 if age < 40 else 0)))
        month += 1

    # evidence: losses we have recorded, and illustrative public figures
    for when, n, loss in ((m(3, 11), 1, 18_000), (m(7, 12), 1, 21_000), (m(12, 3), 2, 41_000),
                          (m(15, 22), 1, 9_500), (m(20, 15), 1, 64_000), (ago(35), 1, 48_000)):
        svc.create_observation(when.isoformat(), "hosting outage", count=n, loss=loss, supplier_id=ids["cloud"],
                               source="Incident log")
    svc.create_observation(m(16, 9).isoformat(), "data breach", loss=85_000, business_unit_id=ids["tech"],
                           source="Incident log", description="Customer data exposed through a misconfigured API")
    for when, loss in ((m(3, 12), 35_000), (m(19, 2), 18_500)):
        svc.create_observation(when.isoformat(), "payment fraud", loss=loss, business_unit_id=ids["fin"],
                               source="Insurance claims")
    svc.create_benchmark("Illustrative: data breaches in mid-size companies", "data breach",
                         source="Example figure - replace with a real source", year=s.today.year - 1,
                         events_per_year=0.12, loss_p10=40_000, loss_p90=1_200_000, weight=2)
    svc.create_benchmark("Illustrative: ransomware against mid-size companies", "ransomware",
                         source="Example figure - replace with a real source", year=s.today.year - 1,
                         events_per_year=0.04, loss_p10=250_000, loss_p90=4_000_000, weight=3)


_HOSTS = ("srv-web01", "srv-web02", "srv-db01", "srv-app01", "srv-app02", "srv-pay01", "srv-file01", "srv-mail01")
_TITLES = ("Buffer overflow in TLS library", "Request smuggling in web server", "Database privilege escalation",
           "Remote code execution in file sharing", "Kernel elevation of privilege",
           "Remote code execution in mail server", "Resolver memory corruption", "Print service code execution",
           "Deserialisation flaw in application server", "Authentication bypass in admin console")


def _scans(s: _Story) -> List[Tuple[date, bytes]]:
    """
    A scan every quarter, each listing every vulnerability found so far with its state on that day.
    Critical ones are fixed faster year by year (the KRI shows it); two stay open: the shared admin
    server and a file server waiting for a maintenance window.
    """
    rng = random.Random(1138)
    vulns: List[Tuple[str, str, str, int, date, Optional[date]]] = []  # (host, qid, title, severity, found, fixed)
    day, n = s.month(1, 3), 0
    total = (s.today - s.start).days
    while day < s.today:
        progress = (day - s.start).days / total
        for _ in range(rng.randint(3, 6)):
            sev = rng.choice((5, 5, 5, 4, 3))
            found = day + timedelta(days=rng.randint(0, 27))
            median = 32 - 24 * progress  # days to fix a critical one: from about a month to about a week
            fix_days = max(1, round(rng.lognormvariate(0, 0.5) * (median if sev == 5 else median * 2)))
            n += 1
            vulns.append((rng.choice(_HOSTS), str(90000 + n), rng.choice(_TITLES), sev, found,
                          found + timedelta(days=fix_days)))
        day = (day.replace(day=1) + timedelta(days=32)).replace(day=3)
    vulns.append(("srv-pay01", "99001", "Remote code execution in mail server", 5, s.days_ago(75), None))
    vulns.append(("srv-file01", "99002", "Print service code execution", 5, s.days_ago(40), None))
    out = []
    scanned = s.month(2, 28)
    while scanned <= s.today:
        lines = ['"Scan Results","Demo Company"', f'"Scan date","{_us(scanned)}"', "",
                 '"IP","DNS","QID","Title","Severity","Vuln Status","First Detected","Last Detected",'
                 '"Date Last Fixed"']
        for host, qid, title, sev, found, fixed in vulns:
            if found > scanned:
                continue
            done = fixed is not None and fixed <= scanned
            last = fixed if done else scanned
            lines.append(f'"10.0.0.{_HOSTS.index(host) + 10}","{host}","{qid}","{title}","{sev}",'
                         f'"{"Fixed" if done else "Active"}","{_us(found)}","{_us(last)}",'
                         f'"{_us(fixed) if done else ""}"')
        out.append((scanned, ("\n".join(lines) + "\n").encode()))
        nxt = scanned + timedelta(days=91)
        scanned = nxt if nxt <= s.today or scanned >= s.today - timedelta(days=7) else s.today - timedelta(days=7)
    return out


def _us(d: Optional[date]) -> str:
    return f"{d.month}/{d.day}/{d.year}" if d else ""


# =====================================================================================================
# A large organisation for measuring performance
# =====================================================================================================

_DIVISIONS = ("Retail", "Logistics", "Manufacturing", "Energy", "Health", "Public Sector", "Finance Services",
              "Research")
_DEPARTMENTS = ("Operations", "Sales", "IT", "Finance", "Compliance")
_RISK_KINDS = (  # (name, category, frequency, impact)
    ("Ransomware in {}", "cyber", lambda r: P(r.uniform(0.05, 0.3)), lambda r: LN(r.uniform(1e5, 5e5), r.uniform(2e6, 8e6))),
    ("Data breach in {}", "cyber", lambda r: B(r.uniform(0.02, 0.15)), lambda r: LN(r.uniform(5e4, 2e5), r.uniform(1e6, 4e6))),
    ("System outage in {}", "operational", lambda r: P(r.uniform(0.5, 4)), lambda r: PE(5e3, r.uniform(2e4, 6e4), r.uniform(2e5, 6e5))),
    ("Supplier failure in {}", "third party", lambda r: B(r.uniform(0.02, 0.1)), lambda r: LN(r.uniform(1e5, 3e5), r.uniform(1e6, 5e6))),
    ("Payment fraud in {}", "financial", lambda r: P(r.uniform(0.2, 1)), lambda r: LN(r.uniform(1e4, 4e4), r.uniform(2e5, 6e5))),
    ("Key person leaves {}", "operational", lambda r: B(r.uniform(0.1, 0.4)), lambda r: PE(5e4, r.uniform(1e5, 2e5), r.uniform(5e5, 1e6))),
    ("Regulatory breach in {}", "compliance", lambda r: B(r.uniform(0.03, 0.15)), lambda r: LN(r.uniform(5e4, 2e5), r.uniform(1e6, 1e7))),
    ("Lost customer in {}", "strategic", lambda r: B(r.uniform(0.05, 0.25)), lambda r: PE(1e5, r.uniform(3e5, 8e5), r.uniform(1.5e6, 4e6))),
    ("Safety incident in {}", "hazard", lambda r: P(r.uniform(0.05, 0.5)), lambda r: LN(r.uniform(2e4, 1e5), r.uniform(5e5, 3e6))),
    ("Project overrun in {}", "strategic", lambda r: B(r.uniform(0.1, 0.35)), lambda r: PE(5e4, r.uniform(2e5, 5e5), r.uniform(1e6, 3e6))),
)


def seed_demo_large(svc: RiskService, today: Optional[date] = None, progress: Optional[Progress] = None,
                    risks: int = 500) -> None:
    """
    Replaces all data with a large invented group: 8 divisions of 5 departments and about 500 risks,
    with suppliers, services, controls, drivers, correlations, incidents and findings over the last
    two years. No periods are closed: it is for measuring how long things take.
    """
    today = today or date.today()
    start_example(svc, "demo-large", "Demo Group (large)", today,
                  f"An invented group with {risks} risks, for measuring performance")
    report = progress or (lambda _text: None)
    rng = random.Random(500)
    began = date(today.year - 2, 1, 1).isoformat()
    report("Building the organisation")
    top = svc.create_business_unit("Demo Group", "The parent company", code="GRP", organization_type="COMPANY",
                                   effective_date=began)
    people = [svc.create_person(f"Manager {i + 1:02d}", "Risk owner", f"manager{i + 1:02d}@example.com").id
              for i in range(48)]
    svc.assign_risk_owner(top.id, people[0])
    units: List[str] = []
    for d, division in enumerate(_DIVISIONS):
        div = svc.create_business_unit(division, code=f"D{d + 1}", parent_id=top.id, effective_date=began)
        svc.assign_risk_owner(div.id, people[d + 1])
        for k, dept in enumerate(_DEPARTMENTS):
            u = svc.create_business_unit(f"{division} {dept}", code=f"D{d + 1}-{k + 1}", parent_id=div.id,
                                         effective_date=began)
            svc.assign_risk_owner(u.id, people[(d * 5 + k) % 39 + 9])
            units.append(u.id)
    suppliers = [svc.create_supplier(f"Supplier {i + 1:02d} ApS", tier=rng.choice(("CRITICAL", "IMPORTANT", "STANDARD")),
                                     country=rng.choice(("DK", "SE", "DE", "NL", "IE"))).id for i in range(30)]
    services = [svc.create_service(units[i % len(units)], f"Service {i + 1:02d}",
                                   criticality=rng.choice(("CRITICAL", "HIGH", "MEDIUM")),
                                   supplier_ids=rng.sample(suppliers, rng.randint(1, 3)),
                                   rto_hours=rng.choice((2, 4, 8, 24)),
                                   outage_cost_per_hour=rng.choice((500, 1_000, 2_000, 5_000))).id
                for i in range(40)]
    for i in range(25):
        svc.create_customer(f"Customer {i + 1:02d}", sector=rng.choice(("municipal", "energy", "finance", "health")),
                            service_ids=rng.sample(services, rng.randint(1, 4)),
                            contract_value=rng.randint(5, 50) * 100_000)
    report(f"Adding {risks} risks")
    risk_ids = []
    for i in range(risks):
        name, category, freq, impact = _RISK_KINDS[i % len(_RISK_KINDS)]
        unit = units[(i // len(_RISK_KINDS)) % len(units)]
        unit_name = svc.get_business_unit(unit).name
        suffix = f" ({i // (len(_RISK_KINDS) * len(units)) + 1})" if i >= len(_RISK_KINDS) * len(units) else ""
        risk_ids.append(svc.create_risk(unit, name.format(unit_name) + suffix, frequency=freq(rng), impact=impact(rng),
                                        category=category,
                                        service_ids=rng.sample(services, 1) if rng.random() < 0.4 else [],
                                        supplier_ids=rng.sample(suppliers, 1) if rng.random() < 0.3 else []).id)
    report("Adding controls, drivers and dependence")
    for i in range(300):
        svc.create_control(units[i % len(units)], f"Control {i + 1:03d}",
                           control_type=rng.choice(("PREVENTIVE", "DETECTIVE", "CORRECTIVE")),
                           implementation_status=rng.choice(("IMPLEMENTED", "IMPLEMENTED", "IN_PROGRESS", "PLANNED")),
                           risk_ids=rng.sample(risk_ids, rng.randint(1, 3)), annual_cost=rng.randint(1, 20) * 5_000,
                           frequency_reduction=round(rng.uniform(0.1, 0.5), 2))
    for name in (("Economic climate", "Patch hygiene", "Supplier stability", "Staff turnover",
                 "Regulatory pressure", "Energy prices")):
        driver = svc.create_driver(name, uncertainty=round(rng.uniform(1.2, 1.6), 2))
        for rid in rng.sample(risk_ids, 25):
            svc.create_driver_effect(driver.id, rid, frequency_sensitivity=round(rng.uniform(0.3, 1.5), 2))
    pairs: Set[Tuple[str, str]] = set()
    while len(pairs) < 60:
        a, b = sorted(rng.sample(risk_ids, 2))
        if (a, b) not in pairs:
            pairs.add((a, b))
            svc.create_correlation(a, b, round(rng.uniform(0.1, 0.6), 2))
    svc.create_appetite("Group risk appetite", points=[{"loss": 20_000_000, "probability": 0.25},
                                                       {"loss": 60_000_000, "probability": 0.05}])
    report("Adding incidents and findings")
    span = (today - date.fromisoformat(began)).days
    for i in range(50):
        when = date.fromisoformat(began) + timedelta(days=rng.randint(0, span - 1))
        svc.create_incident(f"Incident {i + 1:02d}", f"{when.isoformat()}T{rng.randint(6, 20):02d}:00",
                            status="CLOSED", financial_impact=rng.randint(1, 200) * 1_000,
                            resolved_at=f"{when.isoformat()}T23:00")
    for i in range(200):
        found = date.fromisoformat(began) + timedelta(days=rng.randint(0, span - 1))
        done = rng.random() < 0.7 and found + timedelta(days=30) < today
        svc.create_finding(f"Finding {i + 1:03d}", found.isoformat(), severity=rng.choice(("LOW", "MEDIUM", "HIGH")),
                           status="CLOSED" if done else "OPEN",
                           due_at=(found + timedelta(days=90)).isoformat(),
                           closed_at=(found + timedelta(days=30)).isoformat() if done else None)
