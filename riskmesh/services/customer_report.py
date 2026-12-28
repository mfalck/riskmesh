"""
Customer assurance report: everything one customer should know about the
services we deliver to it, as a Word document or a page they can print or save
as PDF, in English or Danish.

- the services it uses and the suppliers behind them, by rank (DORA);
- the risks that can disrupt those services, with and without controls, and
  the controls with their latest test;
- our expected penalty exposure to the customer from outages;
- the objectives behind those services and whether they are within tolerance;
- incidents in the last 12 months that hit the customer, and whether we
  notified it in time;
- the open findings on those controls, services and suppliers, and what the
  suppliers' own assurance reports say, with their reservations;
- what the report does not show, so that nobody takes it for the whole;
- what is still missing (an LEI, an RTO, an exit plan ...).

The report carries the audit chain head it was made from and the latest
closed reporting period, and a SHA-256 of its own content, so a customer can
check later that the copy they hold is the one we issued.
"""

import html
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Set, Tuple

from ..domain import audit, ooxml
from ..domain.compound import AccuracyError
from ..domain.errors import DomainError, ValidationError
from ..domain.models import SEVERITIES, AssuranceReport, Control, Finding, Incident, Objective
from ..gui.i18n import translated  # texts only: it needs no Qt
from .core import ServiceCore
from .management_report import Formatter
from .third_party import CRITICAL_FUNCTION_NOT_RATED

if TYPE_CHECKING:  # the assembled service: the areas this module calls
    from ..domain.branding import Logo
    from ..domain.models import BusinessUnit, ControlEvent, ReportingPeriod


REPORT_VERSION = "6"  # 2: without the root causes of incidents; 3: says how the figures were calculated;
# 4: only the customer's own figures (no risk losses, levels or totals that include other customers);
# 5: the conditions for using the figures (from the model card);
# 6: open findings, the suppliers' assurance reports, where a control was tested, and what the report leaves out
REPORT_TRIALS = 50_000  # simulated years when the report simulates (see engine_for)


LANGUAGES = ("en", "da")
OPTIONAL_SECTIONS = ("penalties", "open_points", "exit")   # what can be left out before the customer gets it
MUTED = "595959"
Block = Tuple[Any, ...]     # (kind, content): heading, text, muted, bullets, or table with head, rows, right-aligned

TEXT: Dict[str, Dict[str, str]] = {
    "title": {"en": "Assurance report", "da": "Kunderapport"},
    "from": {"en": "From {}", "da": "Fra {}"},
    "the_provider": {"en": "the provider", "da": "leverandøren"},
    "regulation": {"en": "Regulation: {}", "da": "Regulering: {}"},
    "critical_function": {"en": "supports a critical or important function",
                          "da": "understøtter en kritisk eller vigtig funktion"},
    "contract": {"en": "contract {} – {}", "da": "kontrakt {} – {}"},
    "notify": {"en": "agreed deadline for notifying incidents: {} h", "da": "aftalt frist for underretning om hændelser: {} t."},
    "hours": {"en": "h", "da": "t."},
    "none": {"en": "None.", "da": "Ingen."},
    "services": {"en": "Services we deliver to you", "da": "Services, vi leverer til jer"},
    "services_head": {"en": "Service|Criticality|Recovery time (RTO)|Recovery point (RPO)",
                      "da": "Service|Kritikalitet|Genopretningstid (RTO)|Datatab højst (RPO)"},
    "suppliers": {"en": "Suppliers behind them", "da": "Leverandører bag dem"},
    "chain_head": {"en": "Service|Rank|Provider|LEI|Serves", "da": "Service|Led|Leverandør|LEI|Leverer til"},
    "suppliers_head": {"en": "Supplier|Level|Country", "da": "Leverandør|Niveau|Land"},
    "direct": {"en": "direct", "da": "direkte"},
    "fourth": {"en": "fourth party", "da": "underleverandør"},
    "risks": {"en": "Risks to these services", "da": "Risici for disse services"},
    "risks_head": {"en": "Risk|Likelihood (1-5, with controls)|Chance of at least one event a year",
                   "da": "Risiko|Sandsynlighed (1-5, med kontroller)|Chance for mindst én hændelse om året"},
    "controls": {"en": "Controls and their latest test", "da": "Kontroller og deres seneste test"},
    "controls_head": {"en": "Control|Type|Status|Last test|Result", "da": "Kontrol|Type|Status|Seneste test|Resultat"},
    "loss": {"en": "Annual loss (with controls)", "da": "Tab om året (med kontroller)"},
    "loss_head": {"en": " |Expected|Typical year (P50)|One year in five (P80)|Bad year, one in ten (P90)",
                  "da": " |Forventet|Typisk år (P50)|Et år ud af fem (P80)|Dårligt år, ét ud af ti (P90)"},
    "loss_row": {"en": "Your loss from outages of our services", "da": "Jeres tab ved nedbrud af vores services"},
    "far": {"en": "One year in 100 costs {} or more (P99). Few data reach that far, so it says less than the others.",
            "da": "Ét år ud af 100 koster {} eller mere (P99). Få data rækker så langt, så det siger mindre end de "
                  "andre."},
    "penalties": {"en": "Outage penalties to you (our exposure)", "da": "Bod til jer ved nedbrud (vores eksponering)"},
    "penalties_text": {"en": "Expected {} a year; in a bad year (1 in 10) {} or more; 1 in 100 {} or more.",
                       "da": "Forventet {} om året; i et dårligt år (1 ud af 10) {} eller mere; 1 ud af 100 {} eller "
                             "mere."},
    "simulated": {"en": "From {} simulated years, so that risks that go together count.",
                  "da": "Fra {} simulerede år, så det tæller med, at nogle risici rammer sammen."},
    "exact": {"en": "Calculated without simulation, from estimates, which are judgements.",
              "da": "Beregnet uden simulering, ud fra estimater, som er skøn."},
    "exact_with": {"en": "Calculated without simulation, from estimates, which are judgements, including that some risks go "
                         "together.",
                   "da": "Beregnet uden simulering, ud fra estimater, som er skøn, også at nogle risici rammer sammen."},
    "exact_without": {"en": "Calculated without simulation, from estimates, which are judgements, but as if the risks were independent, which they are not: bad years "
                            "are worse than shown.",
                      "da": "Beregnet uden simulering, ud fra estimater, som er skøn, men som om risiciene var uafhængige, hvilket de ikke er: dårlige år er "
                            "værre end vist."},
    "conditions": {"en": "How far these figures can be relied on", "da": "Hvor langt tallene holder"},
    "fit": {"en": "Fit for:", "da": "Kan bruges til:"},
    "cautions": {"en": "Conditions and cautions:", "da": "Betingelser og forbehold:"},
    "objectives": {"en": "Our objectives for these services", "da": "Vores mål for disse services"},
    "objectives_head": {"en": "Objective|Criticality|KPI", "da": "Mål|Kritikalitet|KPI"},
    "incidents": {"en": "Incidents in the last 12 months", "da": "Hændelser i de seneste 12 måneder"},
    "incidents_head": {"en": "Incident|Detected|Status|Notify by|Notified|On time",
                       "da": "Hændelse|Opdaget|Status|Underret senest|Underrettet|Til tiden"},
    "no_incidents": {"en": "No incidents that affected your services are recorded.",
                     "da": "Der er ikke registreret hændelser, som har ramt jeres services."},
    "not_tested": {"en": "not tested", "da": "ikke testet"},
    "findings": {"en": "Open findings about these services", "da": "Åbne fund om disse services"},
    "findings_head": {"en": "Reference|Finding|Severity|Status|Due", "da": "Reference|Fund|Alvor|Status|Frist"},
    "no_findings": {"en": "No open findings on these controls, services and suppliers are recorded.",
                    "da": "Der er ikke registreret åbne fund på disse kontroller, services og leverandører."},
    "reports": {"en": "What the suppliers' auditors say", "da": "Hvad leverandørernes revisorer siger"},
    "reports_head": {"en": "Supplier|Report|Period|Opinion|Controls with deviations|Not covered",
                     "da": "Leverandør|Erklæring|Periode|Konklusion|Kontroller med afvigelser|Ikke omfattet"},
    "no_report": {"en": "no assurance report recorded", "da": "ingen erklæring registreret"},
    "op_unqualified": {"en": "without reservations", "da": "uden forbehold"},
    "op_qualified": {"en": "WITH RESERVATIONS", "da": "MED FORBEHOLD"},
    "op_adverse": {"en": "ADVERSE", "da": "AFKRÆFTENDE"},
    "op_disclaimer": {"en": "NO CONCLUSION", "da": "INGEN KONKLUSION"},
    "no_opinion": {"en": "not stated", "da": "ikke oplyst"},
    "type_1": {"en": "type 1: design only, not that it worked", "da": "type 1: kun design, ikke at det virkede"},
    "lo_penalties": {"en": "What an outage can cost us in penalties to you. We chose to leave it out.",
                     "da": "Hvad et nedbrud kan koste os i bod til jer. Vi har valgt at udelade det."},
    "lo_open_points": {"en": "What is still missing in our records about these services. We chose to leave it out: ask for it.",
                       "da": "Hvad der endnu mangler i vores oplysninger om disse services. Vi har valgt at udelade det: "
                             "spørg efter det."},
    "lo_exit": {"en": "Our support if you leave us. We chose to leave it out: ask for it.",
                "da": "Vores hjælp, hvis I forlader os. Vi har valgt at udelade det: spørg efter det."},
    "left_out": {"en": "What this report does not show", "da": "Det viser rapporten ikke"},
    "lo_controls": {"en": "{} other controls. The table has only those linked to a risk to your services.",
                    "da": "{} andre kontroller. Tabellen har kun dem, der er knyttet til en risiko for jeres services."},
    "lo_findings": {"en": "{} other open findings, not linked to your services, their controls or suppliers. {} of them "
                          "are high or critical.",
                    "da": "{} andre åbne fund, der ikke er knyttet til jeres services, deres kontroller eller "
                          "leverandører. {} af dem er høje eller kritiske."},
    "lo_untested": {"en": "{} of the controls shown have no completed test.",
                    "da": "{} af de viste kontroller har ingen gennemført test."},
    "lo_evidence": {"en": "The evidence for the controls, periods without evidence, and whether each requirement in your "
                          "contract is met. Ask for them.",
                    "da": "Beviserne for kontrollerne, perioder uden bevis, og om hvert krav i jeres kontrakt er "
                          "opfyldt. Spørg efter dem."},
    "n_sent": {"en": "yes", "da": "ja"},
    "n_late": {"en": "late", "da": "for sent"},
    "n_not_sent": {"en": "not notified", "da": "ikke underrettet"},
    "n_overdue": {"en": "overdue", "da": "over fristen"},
    "open_points": {"en": "Open points", "da": "Åbne punkter"},
    "print": {"en": "Use your browser's Print (Ctrl+P) and \"Save as PDF\" to keep a copy.",
              "da": "Brug browserens Udskriv (Ctrl+P) og \"Gem som PDF\" for at beholde en kopi."},
    "period": {"en": "latest closed period {} (facts {}…)", "da": "seneste lukkede periode {} (tal {}…)"},
    "no_period": {"en": "no closed reporting period yet", "da": "ingen lukket rapporteringsperiode endnu"},
    "prepared": {"en": "Prepared from RiskMesh by {} at {}; audit chain entry {} ({}…), {}.",
                 "da": "Lavet fra RiskMesh af {} den {}; post {} i revisionsloggen ({}…), {}."},
    "fingerprint": {"en": "Report fingerprint (SHA-256 of its content): {}",
                    "da": "Rapportens fingeraftryk (SHA-256 af indholdet): {}"},
    "demo": {"en": "DEMO DATA: invented figures.", "da": "DEMODATA: en opdigtet organisation, ikke rigtige tal."},
    "sandbox": {"en": "SANDBOX: a temporary analysis, not the overall risk picture.",
                "da": "SANDKASSE: en midlertidig analyse, ikke det samlede risikobillede."},
}


class CustomerFormatter(Formatter):
    texts = TEXT

    def decimal(self, value: float) -> str:
        text = f"{value:g}"
        return text.replace(".", ",") if self.language == "da" else text

    def word(self, value: Optional[str]) -> str:
        """A status or type of ours (IN_PROGRESS) as a word."""
        return translated(value.replace("_", " ").capitalize(), self.language) if value else "–"

    def point(self, text: str) -> str:
        """An open point: 'name: what is missing'. The name is the user's own and stays as it is."""
        whole = translated(text, self.language)
        at = text.find(": ")
        while whole == text and at >= 0:   # a name can hold ': ' itself
            what = text[at + 2:]
            if translated(what, self.language) != what:
                return text[:at + 2] + translated(what, self.language)
            at = text.find(": ", at + 1)
        return whole


class CustomerReport(ServiceCore):
    """Mixin for RiskService."""

    if TYPE_CHECKING:  # members of other service areas this one uses
        def demo_notice(self) -> Optional[str]: ...
        def logo(self) -> Optional["Logo"]: ...
        def sandbox_notice(self) -> Optional[str]: ...
        @property
        def currency_code(self) -> str: ...
        def _graph(self) -> Dict[str, Any]: ...
        @staticmethod
        def _conditions_in(conditions: Dict[str, List[str]], language: str,
                           slips: Sequence[str] = ()) -> Dict[str, List[str]]: ...
        def customer_profile(self, customer_id: str) -> Dict[str, Any]: ...
        def dora_extract(self, customer_id: str) -> Dict[str, Any]: ...
        def incident_deadlines(self, incident_id: str, now: Optional[datetime] = None,
                               g: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        def latest_control_tests(self) -> Dict[str, ControlEvent]: ...
        def list_periods(self) -> List[ReportingPeriod]: ...
        def our_entity(self) -> Optional[BusinessUnit]: ...
        def simulation_report(self, n_trials: int = 50_000, seed: Optional[int] = 42,
                              residual: bool = True, unit_id: Optional[str] = None,
                              engine: str = "analytic", vary_drivers: bool = False) -> Dict[str, Any]: ...
        def model_card(self, unit_id: Optional[str] = None, run_id: Optional[str] = None,
                       checks: bool = False) -> Dict[str, Any]: ...
        def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                       full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]: ...


    def customer_report(self, customer_id: str, leave_out: Sequence[str] = ()) -> Dict[str, Any]:
        """leave_out: of OPTIONAL_SECTIONS; the report says which are left out."""
        wrong = set(leave_out) - set(OPTIONAL_SECTIONS)
        if wrong:
            raise ValidationError(f"Only these can be left out: {', '.join(OPTIONAL_SECTIONS)}.")
        profile = self.customer_profile(customer_id)
        c = profile["customer"]
        service_ids = {s["id"] for s in profile["services"]}
        risk_ids = {r["id"] for r in profile["risks"]}
        tests = self.latest_control_tests()

        # how much to calculate: the reports mode (simulated when the risks depend on each other)
        engine, note, vary = self.engine_for("reports")
        # outage penalties for this customer: from the report's consequences
        exposure = None
        try:
            rep = self.simulation_report(REPORT_TRIALS, 42, engine=engine, vary_drivers=vary)
            row = next((x for x in rep.get("consequences", {}).get("customers", []) if x["id"] == c["id"]), None)
            if row:   # with an annual cap, what the customer can get at most
                use = row.get("capped") or row
                exposure = {"mean": use["mean"], "p90": use["p90"], "p99": use["p99"]}
        except AccuracyError:  # never a report that silently leaves out the figures
            raise
        except Exception:  # no risks yet
            pass

        # what we aim for, not whether we are within our tolerance: that is our loss, incl. other customers'
        objectives = [{"name": o.name, "criticality": o.criticality, "kpi": o.kpi}
                      for o in sorted(self.repo.list(Objective), key=lambda o: o.name)
                      if set(o.service_ids) & service_ids]

        shown = [x for x in profile["controls"] if set(x["risk_ids"]) & risk_ids]
        findings, other_findings = self._customer_findings(c["id"], service_ids, {x["id"] for x in shown},
                                                           {s["id"] for s in profile["suppliers"]})
        active = [x for x in self.repo.list(Control) if x.implementation_status in ("IMPLEMENTED", "IN_PROGRESS")]

        since = (date.today() - timedelta(days=365)).isoformat()
        g = self._graph()
        incidents = []
        for inc in sorted(self.repo.list(Incident), key=lambda i: i.detected_at):
            if inc.detected_at[:10] < since:
                continue
            d = self.incident_deadlines(inc.id, g=g)
            mine = next((x for x in d["deadlines"] if x.get("customer_id") == c["id"]), None)
            if mine is None:
                continue
            incidents.append({"title": inc.title, "detected_at": inc.detected_at, "status": inc.status,
                              "resolved_at": inc.resolved_at,
                              "notify_by": mine["due"], "notified_at": mine["sent_at"], "notification": mine["status"]})

        analysis: Dict[str, Optional[Dict[str, Any]]] = {}
        # only the customer's own loss: our loss from these risks includes what we owe other customers
        for key, scope in (("customer", f"customer-own:{c['id']}"),):
            try:
                t = self.simulation_report(REPORT_TRIALS, 42, unit_id=scope, engine=engine, vary_drivers=vary)["total"]
                analysis[key] = {k: t[k] for k in ("mean", "p50", "p80", "p90", "p99")}
            except AccuracyError:
                raise
            except Exception:  # no risks, or no own loss per hour set
                analysis[key] = None

        dora = self.dora_extract(customer_id) if "DORA" in c["regulations"] else None
        gaps = list(dora["gaps"]) if dora else []
        for f in profile["findings"]:
            if f.get("code") == CRITICAL_FUNCTION_NOT_RATED:  # told from this customer's side, without the others
                if c["id"] in f["customer_ids"]:
                    gaps.append(f"{f['name']}: Supports your critical function but is not rated critical or high")
            else:
                gaps.append(f["name"] + ": " + f["finding"])

        conditions = None
        if analysis.get("customer"):  # the conditions for using the figures above (domain/modelcard.py)
            try:
                card = self.model_card(f"customer-own:{c['id']}")
                conditions = {"fit_for": card["conditions"]["fit_for"], "cautions": card["conditions"]["cautions"]}
            except (DomainError, ValueError):
                conditions = None
        closed = [p for p in self.list_periods() if p.status == "closed"]
        last_period = max(closed, key=lambda p: p.end) if closed else None
        seq, head = self._chain_head()
        us = self.our_entity()
        body = {
            "version": REPORT_VERSION,
            "customer": {"name": c["name"], "sector": c.get("sector"), "regulations": c["regulations"],
                         "critical_function": c["critical_function"], "contract_start": c.get("contract_start"),
                         "contract_end": c.get("contract_end"), "notification_hours": c.get("notification_hours"),
                         "audit_rights": c.get("audit_rights"), "exit_support": c.get("exit_support")},
            "provider": {"name": us.name if us else None, "lei": us.lei if us else None,
                         "country": us.country if us else None},
            "services": profile["services"],
            "suppliers": [{"name": s["name"], "depth": s["depth"], "country": s.get("country"), "tier": s.get("tier")}
                          for s in profile["suppliers"]],
            "supply_chain": dora["supply_chain"] if dora else None,
            # how likely, not what it costs: a risk's loss and level include what we owe other customers
            "risks": [{"name": r["name"], "likelihood": r["likelihood"], "annual_probability": r["annual_probability"]}
                      for r in profile["risks"]],
            "controls": [{"name": x["name"], "type": x["control_type"], "status": x["implementation_status"],
                          "last_test": (tests[x["id"]].date if x["id"] in tests else None),
                          "last_result": (tests[x["id"]].status if x["id"] in tests else None),
                          "last_place": (tests[x["id"]].place if x["id"] in tests else None)} for x in shown],
            "findings": findings,
            "assurance_reports": self._supplier_reports(profile["suppliers"]),
            "left_out": {"controls": len({x.id for x in active} - {x["id"] for x in shown}),
                         "untested": sum(1 for x in shown if x["id"] not in tests),
                         "findings": len(other_findings),
                         "serious_findings": sum(1 for x in other_findings if x.severity in ("CRITICAL", "HIGH"))},
            "penalty_exposure": exposure,
            "analysis": analysis,
            "conditions": conditions,
            "method": {"engine": engine, "n_trials": REPORT_TRIALS if engine == "monte_carlo" else None,
                       "note": note},
            "objectives": objectives,
            "incidents": incidents,
            "open_points": gaps,
            "integrity": {"audit_seq": seq, "audit_head": head,
                          "period": ({"key": last_period.key, "closed_at": last_period.closed_at,
                                      "facts_hash": last_period.facts_hash} if last_period else None)},
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "generated_by": self.actor,
        }
        if leave_out:
            body["sections_left_out"] = [x for x in OPTIONAL_SECTIONS if x in leave_out]
            if "penalties" in leave_out:
                body["penalty_exposure"] = None
            if "open_points" in leave_out:
                body["open_points"] = []
            if "exit" in leave_out:
                body["customer"]["exit_support"] = None
                body["open_points"] = [x for x in body["open_points"] if "exit" not in x.rpartition(": ")[2].lower()]
        body["currency"] = self.currency_code  # every amount in it
        notice = self.demo_notice()
        if notice:  # part of what the fingerprint covers
            body["demo_notice"] = notice
        temporary = self.sandbox_notice()
        if temporary:  # a sandbox: not the overall risk picture
            body["sandbox_notice"] = temporary
        return {**body, "report_hash": audit.sha256(body)}

    def _customer_findings(self, customer_id: str, service_ids: Set[str], control_ids: Set[str],
                           supplier_ids: Set[str]) -> Tuple[List[Dict[str, Any]], List[Finding]]:
        """The findings not closed that concern this customer, worst first, and the others (none of another customer)."""
        mine, others = [], []
        for x in sorted(self.repo.list(Finding), key=lambda x: (SEVERITIES.index(x.severity), x.found_at)):
            if x.status == "CLOSED" or (x.customer_id and x.customer_id != customer_id):
                continue
            if x.customer_id or x.service_id in service_ids or x.control_id in control_ids \
                    or x.supplier_id in supplier_ids:
                mine.append({"reference": x.reference, "title": x.title, "severity": x.severity, "status": x.status,
                             "due": x.due_at})
            else:
                others.append(x)
        return mine, others

    def _supplier_reports(self, suppliers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The newest assurance report of each supplier behind the services, with its reservations; or that there is none."""
        out = []
        for s in suppliers:
            own = [r for r in self.repo.list(AssuranceReport) if r.supplier_id == s["id"] and r.status != "draft"]
            r = max(own, key=lambda r: (r.period_end or r.issued_on or "", r.created_at or ""), default=None)
            out.append({"supplier": s["name"], "report": None} if r is None else {
                "supplier": s["name"], "report": r.name, "report_type": r.report_type, "period_start": r.period_start,
                "period_end": r.period_end, "opinion": r.opinion,
                "deviations": [str(x.get("reference") or x.get("control") or x.get("result") or "?") for x in r.controls
                               if x.get("deviations")],
                "not_covered": list(r.subservice_organisations) if r.subservice_method == "carve-out" else []})
        return out

    # -- the report as a document -------------------------------------------------------------------

    @staticmethod
    def _customer_blocks(r: Dict[str, Any], f: "CustomerFormatter") -> List[Block]:
        """What the page and the Word document say, in order: written once, so the two never differ."""
        out: List[Block] = []

        def table(heading: str, head: str, rows: List[List[Any]], right: Tuple[int, ...] = (), empty: str = "none") -> None:
            out.append(("heading", f.t(heading)))
            if rows:
                out.append(("table", f.t(head).split("|"), [["–" if v in (None, "") else str(v) for v in row]
                                                             for row in rows], right))
            else:
                out.append(("muted", f.t(empty)))

        def hours(v: Optional[float]) -> str:
            return "–" if v is None else f"{f.decimal(v)} {f.t('hours')}"

        def when(v: Optional[str]) -> str:
            return v.replace("T", " ") if v else "–"

        table("services", "services_head", [[s["name"], f.word(s["criticality"]), hours(s.get("rto_hours")),
                                             hours(s.get("rpo_hours"))] for s in r["services"]])
        if r["supply_chain"]:
            table("suppliers", "chain_head", [[x["service"], x["rank"], x["provider"], x["lei"], x["recipient"]]
                                              for x in r["supply_chain"]])
        else:
            table("suppliers", "suppliers_head", [[s["name"], f.t("direct" if s["depth"] == 1 else "fourth"),
                                                   s.get("country")] for s in r["suppliers"]])
        table("risks", "risks_head", [[x["name"], x["likelihood"], f"{x['annual_probability']:.0%}"]
                                      for x in r["risks"]], right=(1, 2))
        table("controls", "controls_head", [[x["name"], f.word(x["type"]), f.word(x["status"]), x["last_test"],
                                             (f.word(x["last_result"]) if x["last_result"] else f.t("not_tested"))
                                             + (f" ({x['last_place']})" if x.get("last_place") else "")]
                                            for x in r["controls"]])
        if "findings" in r:        # not in a report released by an earlier version
            table("findings", "findings_head", [[x["reference"], x["title"], f.word(x["severity"]), f.word(x["status"]),
                                                 x["due"]] for x in r["findings"]], empty="no_findings")
        if r.get("assurance_reports"):
            table("reports", "reports_head", [
                [x["supplier"], f.t("no_report")] + [None] * 4 if x["report"] is None else
                [x["supplier"], x["report"], " – ".join(d for d in (x["period_start"], x["period_end"]) if d),
                 f.t(f"op_{x['opinion']}" if f"op_{x['opinion']}" in TEXT else "no_opinion")
                 + (f" ({f.t('type_1')})" if x["report_type"] == "1" else ""),
                 ", ".join(x["deviations"]), ", ".join(x["not_covered"])] for x in r["assurance_reports"]])
        m = r.get("method") or {}
        note = m.get("note")
        how = f.t("simulated", f.number(m["n_trials"])) if m.get("engine") == "monte_carlo" else \
            f.t("exact") if not note else f.t("exact_without" if note.startswith("Exact, as if") else "exact_with")
        own, owed = (r.get("analysis") or {}).get("customer"), r["penalty_exposure"]
        if own:
            table("loss", "loss_head", [[f.t("loss_row"), *(f.money(own[k]) for k in ("mean", "p50", "p80", "p90"))]],
                  right=(1, 2, 3, 4))
            out.append(("muted", f.t("far", f.money(own["p99"]))))
        if owed:
            out += [("heading", f.t("penalties")),
                    ("text", f.t("penalties_text", *(f.money(owed[k]) for k in ("mean", "p90", "p99"))))]
        if own or owed:
            out.append(("muted", how))
        if r.get("conditions"):
            out += [("heading", f.t("conditions")), ("text", f.t("fit")), ("bullets", r["conditions"]["fit_for"])]
            if r["conditions"]["cautions"]:
                out += [("text", f.t("cautions")), ("bullets", r["conditions"]["cautions"])]
        if r["objectives"]:
            table("objectives", "objectives_head", [[o["name"], f.word(o["criticality"]), o.get("kpi")]
                                                    for o in r["objectives"]])
        table("incidents", "incidents_head", [
            [i["title"], when(i["detected_at"]), f.word(i["status"]), when(i["notify_by"]), when(i["notified_at"]),
             f.t("n_" + i["notification"]) if "n_" + str(i["notification"]) in TEXT else "–"]
            for i in r["incidents"]], empty="no_incidents")
        left = r.get("left_out")
        if left:
            said = [f.t("lo_controls", left["controls"])] if left["controls"] else []
            if left["findings"]:
                said.append(f.t("lo_findings", left["findings"], left["serious_findings"]))
            if left["untested"]:
                said.append(f.t("lo_untested", left["untested"]))
            said += [f.t(f"lo_{x}") for x in r.get("sections_left_out") or []]
            out += [("heading", f.t("left_out")), ("bullets", [*said, f.t("lo_evidence")])]
        if r["open_points"]:
            out += [("heading", f.t("open_points")), ("bullets", [f.point(x) for x in r["open_points"]])]
        return out

    def _customer_document(self, customer_id: str, language: str,
                           report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        The report's content in a language: title, facts under it, warnings, blocks and the last lines.
        `report` is one made earlier (a release); without it, the report as the data is now.
        """
        if language not in LANGUAGES:
            raise ValidationError(f"language must be one of {', '.join(LANGUAGES)}.")
        r = report or self.customer_report(customer_id)
        if r.get("conditions"):
            r["conditions"] = self._conditions_in(r["conditions"], language)
        f = CustomerFormatter(language, r["currency"])
        c, p, integ = r["customer"], r["provider"], r["integrity"]
        facts = [f.t("from", p["name"] or f.t("the_provider"))]
        if p["lei"]:
            facts.append(f"LEI {p['lei']}")
        facts.append(r["generated_at"][:10])
        regs = ", ".join(x.replace("_", " ") for x in c["regulations"]) or "–"
        terms = [f.t("regulation", regs)]
        if c["critical_function"]:
            terms.append(f.t("critical_function"))
        if c["contract_start"] or c["contract_end"]:
            terms.append(f.t("contract", c["contract_start"] or "?", c["contract_end"] or "?"))
        if c["notification_hours"] is not None:
            terms.append(f.t("notify", f.decimal(c["notification_hours"])))
        period = integ["period"]
        closed = f.t("period", period["key"], (period["facts_hash"] or "")[:16]) if period else f.t("no_period")
        return {"title": f"{f.t('title')}: {c['name']}", "facts": [" · ".join(facts), " · ".join(terms)],
                "demo": f.t("demo") if r.get("demo_notice") and language != "en" else r.get("demo_notice"),
                "sandbox": f.t("sandbox") if r.get("sandbox_notice") and language != "en" else r.get("sandbox_notice"),
                "blocks": self._customer_blocks(r, f), "f": f,
                "last": [f.t("prepared", r["generated_by"], r["generated_at"], integ["audit_seq"],
                             integ["audit_head"][:16], closed), f.t("fingerprint", r["report_hash"])]}

    def customer_report_docx(self, customer_id: str, language: str = "en",
                             report: Optional[Dict[str, Any]] = None) -> bytes:
        """The report as a Word document, in English or Danish. `report`: see _customer_document."""
        d = self._customer_document(customer_id, language, report)
        doc = ooxml.Document(d["title"])
        logo = self.logo()  # not part of the report's content, so not of its fingerprint either
        if logo:
            doc.picture(logo.data, logo.format, *logo.scaled(56))
        doc.heading(d["title"], 0)
        for text, color in ((d["demo"], "B45309"), (d["sandbox"], "0369A1")):
            if text:
                doc.paragraph(text, bold=True, color=color)
        for line in d["facts"]:
            doc.paragraph(line, color=MUTED)
        for kind, *what in d["blocks"]:
            if kind == "heading":
                doc.heading(what[0], 1)
            elif kind == "table":
                head, rows, right = what
                doc.table([head, *rows], right=right)
            elif kind == "bullets":
                doc.bullets(what[0])
            else:
                doc.paragraph(what[0], italic=kind == "muted", color=MUTED if kind == "muted" else None)
        doc.paragraph()
        for line in d["last"]:
            doc.paragraph(line, size=8, color=MUTED)
        return doc.save()

    def customer_report_html(self, customer_id: str, language: str = "en",
                             report: Optional[Dict[str, Any]] = None) -> str:
        """The report as a page to print or save as PDF, in English or Danish. `report`: see _customer_document."""
        d = self._customer_document(customer_id, language, report)
        f, e = d["f"], html.escape
        logo = self.logo()  # not part of the report's content, so not of its fingerprint either
        logo_tag = ""
        if logo:
            w, h = logo.scaled(56)
            logo_tag = f'<img class="logo" src="{logo.data_uri()}" width="{w}" height="{h}" alt="Logo">'

        def block(kind: str, *what: Any) -> str:
            if kind == "heading":
                return f"<h2>{e(what[0])}</h2>"
            if kind == "bullets":
                return "<ul>" + "".join(f"<li>{e(x)}</li>" for x in what[0]) + "</ul>"
            if kind == "table":
                head, rows, right = what
                cell = lambda tag, i, v: f"<{tag}{' class=num' if i in right else ''}>{e(v)}</{tag}>"
                return ("<table><thead><tr>" + "".join(cell("th", i, h) for i, h in enumerate(head))
                        + "</tr></thead><tbody>" + "".join("<tr>" + "".join(cell("td", i, v) for i, v in enumerate(row))
                                                           + "</tr>" for row in rows) + "</tbody></table>")
            return f"<p{' class=muted' if kind == 'muted' else ''}>{e(what[0])}</p>"

        return f"""<!doctype html>
<html lang="{language}"><head><meta charset="utf-8"><title>{e(d['title'])}</title>
<style>
 body {{ font: 14px/1.5 system-ui, -apple-system, Segoe UI, sans-serif; color: #111827; max-width: 860px; margin: 2rem auto; padding: 0 1.5rem; }}
 h1 {{ font-size: 1.6rem; margin-bottom: .2rem; }} h2 {{ font-size: 1.1rem; margin-top: 1.8rem; border-bottom: 1px solid #e5e7eb; padding-bottom: .2rem; }}
 table {{ border-collapse: collapse; width: 100%; font-size: 13px; }} th, td {{ text-align: left; padding: .35rem .5rem; border-bottom: 1px solid #f1f5f9; }}
 th {{ color: #475569; font-weight: 600; }} .num {{ text-align: right; }} .muted {{ color: #64748b; }} .meta {{ color: #475569; }}
 footer {{ margin-top: 2.5rem; font-size: 11px; color: #64748b; border-top: 1px solid #e5e7eb; padding-top: .6rem; word-break: break-all; }}
 .demo {{ background: #fef3c7; border: 2px solid #b45309; color: #78350f; font-weight: 700; padding: .6rem .8rem; border-radius: 6px; }}
 .logo {{ float: right; margin: 0 0 .5rem 1rem; max-width: 40%; height: auto; }}
 .sandbox {{ background: #e0f2fe; border: 2px solid #0369a1; color: #0c4a6e; font-weight: 700; padding: .6rem .8rem; border-radius: 6px; }}
 @media print {{ body {{ margin: 0; }} .noprint {{ display: none; }} h2 {{ break-after: avoid; }} tr {{ break-inside: avoid; }} }}
</style></head><body>
<p class="noprint muted">{e(f.t('print'))}</p>
{('<p class="demo">' + e(d['demo']) + '</p>') if d['demo'] else ''}
{('<p class="sandbox">' + e(d['sandbox']) + '</p>') if d['sandbox'] else ''}
{logo_tag}<h1>{e(d['title'])}</h1>
<p class="meta">{'<br>'.join(e(x) for x in d['facts'])}</p>
{''.join(block(*b) for b in d['blocks'])}
<footer>{'<br>'.join(e(x) for x in d['last'])}</footer>
</body></html>"""
