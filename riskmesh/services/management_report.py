"""
The report for management and the board (docs/MANAGEMENT_REPORT.md): what the figures say, in Word
and PowerPoint, in English or Danish.

management_report gathers the figures once - the total with and without controls, appetite, the
largest risks, the units, who causes the bad years, the controls worth doing next, the change since
the last closed period, and the conditions from the model card - and the two writers lay them out.
Every figure comes from the same calculations as the rest of RiskMesh (the analytic engine, or the
full calculation where the configuration says so for reports); nothing is estimated here. The
fingerprint and the audit position on the last page say exactly which data the report was made from.
"""

import math
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import ooxml
from ..domain.errors import ValidationError
from ..domain.models import BusinessUnit, Person, Risk

LANGUAGES = ("en", "da")
TOP_RISKS = 10
REPORT_TRIALS = 50_000      # when the reports mode simulates (as the customer report)
UNCERTAIN_SHARE = 0.05      # an appetite kept at the estimates but breached in this share of the draws is uncertain

TEXT: Dict[str, Dict[str, str]] = {
    "title": {"en": "Risk report", "da": "Risikorapport"},
    "for": {"en": "for {}", "da": "for {}"},
    "whole": {"en": "the whole organisation", "da": "hele organisationen"},
    "made": {"en": "Made {} by RiskMesh {} · amounts in {} · figures per year after controls unless stated",
             "da": "Lavet {} af RiskMesh {} · beløb i {} · tal pr. år efter kontroller, medmindre andet er angivet"},
    "summary": {"en": "Summary", "da": "Sammenfatning"},
    "s_expected": {"en": "We expect to lose {} a year from {} risks; the controls in place remove {} ({} of the risk "
                           "before controls).",
                   "da": "Vi forventer at tabe {} om året fra {} risici; kontrollerne på plads fjerner {} ({} af "
                         "risikoen før kontroller)."},
    "s_bad": {"en": "In a bad year (1 in 100) the loss is {} or more; the average of those years is {}.",
              "da": "I et dårligt år (1 ud af 100) er tabet {} eller mere; gennemsnittet af de år er {}."},
    "s_appetite_ok": {"en": "The losses are within every risk appetite.",
                      "da": "Tabene er inden for alle risikoappetitter."},
    "s_appetite_out": {"en": "Outside appetite: {}.", "da": "Uden for appetitten: {}."},
    "s_appetite_uncertain": {"en": "The figures cannot say whether {} is kept: within what the estimates allow, it is "
                                   "breached in {} of the cases. Narrow the estimates that matter most before "
                                   "deciding on it.",
                             "da": "Tallene kan ikke sige, om {} overholdes: inden for det, estimaterne tillader, "
                                   "brydes den i {} af tilfældene. Gør de vigtigste estimater mere præcise, før der "
                                   "besluttes på den."},
    "s_range": {"en": "The estimates are uncertain: with 90% probability the expected loss is between {} and {}, and "
                      "the year in a hundred between {} and {}.",
                "da": "Estimaterne er usikre: med 90% sandsynlighed ligger det forventede tab mellem {} og {}, og "
                      "året ud af hundrede mellem {} og {}."},
    "range": {"en": "{} (90%: {} to {})", "da": "{} (90%: {} til {})"},
    "s_appetite_unassessed": {"en": "Kept at the estimates, but how uncertain that is could not be calculated: {}.",
                              "da": "Overholdt ved estimaterne, men det kunne ikke beregnes, hvor usikkert det er: "
                                    "{}."},
    "not_assessed": {"en": "within, uncertainty not assessed", "da": "inden for, usikkerhed ikke vurderet"},
    "uncertain": {"en": "UNCERTAIN ({})", "da": "USIKKER ({})"},
    "m_range": {"en": "The ranges are from the uncertainty of the estimates (each risk's own factors, its source or "
                      "calibration, with the errors of estimates of the same basis taken as shared); amounts are "
                      "rounded to two significant digits. An appetite is uncertain when it is kept at the estimates "
                      "but breached in 5% or more of the cases they allow.",
                "da": "Spændene kommer fra usikkerheden om estimaterne (hver risikos egne faktorer, dens kilde eller "
                      "kalibrering, hvor fejl i estimater med samme grundlag regnes som fælles); beløb er afrundet "
                      "til to betydende cifre. En appetit er usikker, når den holder ved estimaterne, men brydes i "
                      "5% eller flere af de tilfælde, de tillader."},
    "s_tail": {"en": "{} risks cause half of the bad years; the largest is {} ({}).",
               "da": "{} risici står for halvdelen af de dårlige år; den største er {} ({})."},
    "s_change": {"en": "Since {} the expected loss has gone {} by {} ({}).",
                 "da": "Siden {} er det forventede tab gået {} med {} ({})."},
    "up": {"en": "up", "da": "op"}, "down": {"en": "down", "da": "ned"},
    "s_control": {"en": "The control most worth doing next is {}: it would remove {} a year for {} a year.",
                  "da": "Den kontrol, der er mest værd at gennemføre nu, er {}: den vil fjerne {} om året for {} "
                        "om året."},
    "s_insurance": {"en": "Insurance costs {} a year in premiums and recovers {} in an average year; with it, the year "
                          "in a hundred is {} instead of {} (premiums included).",
                    "da": "Forsikring koster {} om året i præmie og dækker {} i et gennemsnitsår; med den er året ud af "
                          "hundrede {} i stedet for {} (præmie medregnet)."},
    "s_ins_appetite": {"en": "With insurance, {} is within appetite.",
                       "da": "Med forsikring er {} inden for appetitten."},
    "s_contradicted": {"en": "The figures rest on {} estimates after controls that the implemented controls "
                             "contradict and nobody has explained: {}.",
                       "da": "Tallene bygger på {} estimater efter kontroller, som de implementerede kontroller "
                             "modsiger, og som ingen har begrundet: {}."},
    "contradicted": {"en": "Estimates after controls that the controls contradict",
                     "da": "Estimater efter kontroller, som kontrollerne modsiger"},
    "cr_head": {"en": "Risk|Estimate a year|The controls imply|Explained",
                "da": "Risiko|Estimat om året|Kontrollerne giver|Begrundet"},
    "cr_no": {"en": "NO", "da": "NEJ"},
    "insurance": {"en": "Insurance", "da": "Forsikring"},
    "i_head": {"en": "Policy|Premium a year|Recovers a year|Net cost a year",
               "da": "Police|Præmie om året|Dækker om året|Nettoomkostning om året"},
    "i_lines": {"en": "|Without insurance|With insurance (premiums included)",
                "da": "|Uden forsikring|Med forsikring (præmie medregnet)"},
    "i_note": {"en": "The appetite above is judged before insurance.",
               "da": "Appetitten ovenfor er vurderet før forsikring."},
    "key": {"en": "Key figures", "da": "Nøgletal"},
    "k_expected": {"en": "Expected loss a year", "da": "Forventet tab om året"},
    "k_inherent": {"en": "Expected loss without controls", "da": "Forventet tab uden kontroller"},
    "k_net_expected": {"en": "Expected loss after insurance", "da": "Forventet tab efter forsikring"},
    "k_net_p99": {"en": "A year in a hundred after insurance", "da": "Et år ud af hundrede efter forsikring"},
    "k_p80": {"en": "A normal bad year (P80)", "da": "Et almindeligt dårligt år (P80)"},
    "k_p99": {"en": "A year in a hundred (P99)", "da": "Et år ud af hundrede (P99)"},
    "k_tvar": {"en": "Average of those years (TVaR 99)", "da": "Gennemsnit af de år (TVaR 99)"},
    "k_any": {"en": "Chance of any loss in a year", "da": "Chance for et tab i løbet af et år"},
    "k_risks": {"en": "Risks", "da": "Risici"},
    "appetite": {"en": "Risk appetite", "da": "Risikoappetit"},
    "a_none": {"en": "No risk appetite is set for this scope.", "da": "Der er ikke sat en risikoappetit for dette "
                                                                       "omfang."},
    "a_head": {"en": "Appetite|Loss above|Accepted chance|Actual chance|", "da": "Appetit|Tab over|Accepteret "
                                                                                "chance|Faktisk chance|"},
    "within": {"en": "within", "da": "inden for"}, "outside": {"en": "OUTSIDE", "da": "UDENFOR"},
    "top": {"en": "The largest risks", "da": "De største risici"},
    "t_head": {"en": "Risk|Unit|Owner|Expected a year|P90", "da": "Risiko|Enhed|Ejer|Forventet om året|P90"},
    "units": {"en": "By unit", "da": "Efter enhed"},
    "u_head": {"en": "Unit|Risks|Expected a year|P99 with the units below",
               "da": "Enhed|Risici|Forventet om året|P99 med enhederne under"},
    "u_note": {"en": "Each unit includes the units below it, so the P99s cannot be added up.",
               "da": "Hver enhed indeholder enhederne under den, så P99 kan ikke lægges sammen."},
    "tail": {"en": "Who causes the bad years", "da": "Hvem står for de dårlige år"},
    "tl_head": {"en": "Risk|Share of the worst 1%|Expected a year",
                "da": "Risiko|Andel af de værste 1%|Forventet om året"},
    "controls": {"en": "Controls worth doing next", "da": "Kontroller, der er værd at gennemføre"},
    "c_head": {"en": "Control|Status|Removes a year|Costs a year|Net a year",
               "da": "Kontrol|Status|Fjerner om året|Koster om året|Netto om året"},
    "c_none": {"en": "No planned control removes more than it costs a year (or none has a cost and an effect yet).",
               "da": "Ingen planlagt kontrol fjerner mere, end den koster om året (eller ingen har endnu en omkostning "
                     "og en effekt)."},
    "change": {"en": "Since the last closed period", "da": "Siden sidste lukkede periode"},
    "ch_head": {"en": "|{}|Now|Change", "da": "|{}|Nu|Ændring"},
    "conditions": {"en": "How far the figures can be relied on", "da": "Hvor langt tallene kan bruges"},
    "fit": {"en": "Fit for", "da": "Egnet til"}, "cautions": {"en": "Be careful with", "da": "Vær varsom med"},
    "method": {"en": "About the figures", "da": "Om tallene"},
    "m_lines": {"en": "The figures are calculated from each risk's estimates of how often it happens and what it "
                      "costs, with the controls in place. Percentiles (P80, P99) cannot be added up across risks or "
                      "units; the expected loss can.|{}|Data fingerprint {} · audit log entry {}.",
                "da": "Tallene er beregnet ud fra hver risikos estimater af, hvor ofte den sker, og hvad den koster, "
                      "med de kontroller, der er på plads. Percentiler (P80, P99) kan ikke lægges sammen på tværs af "
                      "risici eller enheder; det forventede tab kan.|{}|Datafingeraftryk {} · revisionslog "
                      "post {}."},
    "dep_on": {"en": "Correlations and drivers that vary from year to year are included.",
               "da": "Korrelationer og drivere, der varierer fra år til år, er medregnet."},
    "dep_off": {"en": "The risks are treated as independent; correlations and the drivers' variation are not "
                      "included.",
                "da": "Risiciene behandles som uafhængige; korrelationer og drivernes variation er ikke "
                      "medregnet."},
    "dep_none": {"en": "The risks are independent of each other.", "da": "Risiciene er uafhængige af hinanden."},
    "status_IMPLEMENTED": {"en": "implemented", "da": "implementeret"},
    "status_IN_PROGRESS": {"en": "in progress", "da": "i gang"},
    "status_PLANNED": {"en": "planned", "da": "planlagt"},
    "status_NOT_IMPLEMENTED": {"en": "not implemented", "da": "ikke implementeret"},
    "none": {"en": "–", "da": "–"},
}


class Formatter:
    def __init__(self, language: str, currency: str):
        self.language, self.currency = language, currency

    def t(self, key: str, *args: Any) -> str:
        text = TEXT[key][self.language]
        return text.format(*args) if args else text

    def money(self, value: Optional[float]) -> str:
        if value is None:
            return "–"
        text = f"{value:,.0f}"
        if self.language == "da":
            text = text.replace(",", ".")
        return f"{text} {self.currency}"

    def short(self, value: Optional[float]) -> str:
        """Large amounts for slides: 1.2m / 1,2 mio."""
        if value is None:
            return "–"
        a = abs(value)
        if a >= 1e6:
            text = f"{value / 1e6:.1f}"
            unit = " mio." if self.language == "da" else "m"
        elif a >= 1e3:
            text = f"{value / 1e3:.0f}"
            unit = " t." if self.language == "da" else "k"
        else:
            text, unit = f"{value:.0f}", ""
        if self.language == "da":
            text = text.replace(".", ",")
        return f"{text}{unit} {self.currency}"

    def rough(self, value: Optional[float]) -> str:
        """An amount rounded to two significant digits: as precise as an estimate can be."""
        if value is None:
            return "–"
        if value == 0:
            return self.money(0)
        step = 10 ** max(0, math.floor(math.log10(abs(value))) - 1)
        return self.money(round(value / step) * step)

    def band(self, value: Optional[float], band: Optional[Dict[str, float]]) -> str:
        """The rounded amount with its 90% range, when there is one."""
        if not band:
            return self.rough(value)
        return self.t("range", self.rough(value), self.rough(band["low"]), self.rough(band["high"]))

    def pct(self, value: Optional[float], digits: int = 0) -> str:
        if value is None:
            return "–"
        text = f"{value * 100:.{digits}f}%"
        return text.replace(".", ",") if self.language == "da" else text


class ManagementReport:
    if TYPE_CHECKING:  # members of other service areas this one uses
        from ..storage.base import Repository
        repo: Repository

        @property
        def currency_code(self) -> str: ...
        def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                       full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]: ...
        def simulation_report(self, n_trials: int = 10_000, seed: Optional[int] = None, residual: bool = True,
                              unit_id: Optional[str] = None, engine: str = "analytic",
                              vary_drivers: bool = False) -> Dict[str, Any]: ...
        def input_uncertainty(self, draws: int = 100, seed: int = 42, unit_id: Optional[str] = None,
                              stop: Any = None, progress: Any = None, common: Optional[float] = None,
                              shared: Optional[float] = None) -> Dict[str, Any]: ...
        def tail_contributions(self, n_trials: int = 100_000, seed: Optional[int] = 42, residual: bool = True,
                               unit_id: Optional[str] = None, level: float = 99,
                               engine: str = "auto") -> Dict[str, Any]: ...
        def model_card(self, unit_id: Optional[str] = None, run_id: Optional[str] = None,
                       checks: bool = False) -> Dict[str, Any]: ...
        def control_values(self, tail: bool = True) -> Dict[str, Any]: ...
        def residual_consistency(self, tolerance: float = 0.25) -> List[Dict[str, Any]]: ...
        def list_periods(self) -> List[Any]: ...
        def period_facts(self, key: Optional[str] = None, level: Optional[str] = None) -> List[Any]: ...
        def get_business_unit(self, unit_id: str) -> BusinessUnit: ...

    def management_report(self, unit_id: Optional[str] = None, language: str = "en") -> Dict[str, Any]:
        """The figures of the report, with the sentences of its summary in the chosen language."""
        if language not in LANGUAGES:
            raise ValidationError(f"language must be one of {', '.join(LANGUAGES)}.")
        f = Formatter(language, self.currency_code)
        unit = self.get_business_unit(unit_id) if unit_id else None
        # how much to calculate: the reports mode, as every other report (simulated when it must be)
        engine, note, vary = self.engine_for("reports", unit_id)
        kwargs: Dict[str, Any] = {"n_trials": REPORT_TRIALS, "seed": 42, "unit_id": unit_id, "engine": engine,
                                  "vary_drivers": vary}
        residual = self.simulation_report(residual=True, **kwargs)
        inherent = self.simulation_report(residual=False, **kwargs)
        total, before = residual["total"], inherent["total"]
        units = {u.id: u for u in self.repo.list(BusinessUnit)}
        people = {p.id: p for p in self.repo.list(Person)}
        stored = {r.id: r for r in self.repo.list(Risk)}

        def owner_of(risk_id: str) -> str:
            r = stored.get(risk_id)
            p = people.get(r.owner_id or "") if r else None
            return p.name if p else ""
        top = [{"id": r["id"], "name": r["name"], "unit": units[r["business_unit_id"]].name
                if r.get("business_unit_id") in units else "", "owner": owner_of(r["id"]), "mean": r["mean"],
                "p90": r["p90"]} for r in sorted(residual["risks"], key=lambda r: -r["mean"])[:TOP_RISKS]]
        root = unit_id
        rows = residual.get("business_units") or []
        children = [u for u in rows if u.get("parent_id") == root] if root else \
            [u for u in rows if u.get("parent_id") in [x["id"] for x in rows if not x.get("parent_id")]]
        if not children:
            children = [u for u in rows if not u.get("parent_id")]
        counts: Dict[str, int] = {}
        parent = {u.id: u.parent_id for u in units.values()}
        for r in residual["risks"]:
            uid = r.get("business_unit_id")
            while uid:
                counts[uid] = counts.get(uid, 0) + 1
                uid = parent.get(uid)
        by_unit = sorted(({"id": u["id"], "name": u["name"], "risks": counts.get(u["id"], 0),
                           "mean": u["rolled_up"]["mean"], "p99": u["rolled_up"]["p99"]} for u in children),
                         key=lambda u: -u["mean"])
        try:
            tail = self.tail_contributions(n_trials=20_000, seed=42, unit_id=unit_id, level=99)
            tail_rows = [{"name": t["name"], "share": t["share"], "mean": t.get("mean")} for t in tail["risks"][:5]]
            half = (((tail.get("concentration") or {}).get("tail") or {}).get("risks") or {}).get("half_count")
        except ValidationError:
            tail_rows, half = [], None
        values = self.control_values(tail=False)
        in_scope = {r["id"] for r in residual["risks"]}
        # only controls that pay for themselves: the expected loss they remove is more than they cost a year
        # (what the investment plan would choose too); the rest are no recommendation
        # (after the insurance in force: a control does not save what the insurer would have paid)
        next_controls = sorted(({**c, "benefit": c["benefit_after_insurance"], "net_benefit": c["net_after_insurance"]}
                                for c in values.get("controls", []) if c.get("status") != "IMPLEMENTED"
                                and c["net_after_insurance"] > 0 and any(x["id"] in in_scope for x in c["risks"])),
                               key=lambda c: -(c.get("net_benefit") or 0))[:5]
        # the estimates after controls that the implemented controls contradict: every figure here rests on them
        contradicted = sorted((r for r in self.residual_consistency() if r["risk_id"] in in_scope),
                              key=lambda r: (bool(r["explained"]), -r["after_controls"]))
        # the ranges from the uncertainty of the estimates: today's figure of the report moved by what the
        # draws give around today's figure of independent risks
        try:
            ranges = self.input_uncertainty(unit_id=unit_id)
        except ValidationError:
            ranges = None
        bands: Dict[str, Dict[str, float]] = {}
        shares: Dict[str, float] = {}
        if ranges:
            for k in ("mean", "p80", "p99", "tvar99"):
                r = ranges["figures"].get(k) or {}
                if r.get("today") and total.get(k) is not None:
                    bands[k] = {"low": total[k] * r["p5"] / r["today"], "high": total[k] * r["p95"] / r["today"]}
            shares = {a["id"]: a["share_breached"] for a in ranges["appetite"]}

        def status(a: Dict[str, Any]) -> str:
            share = shares.get(a.get("id") or "")
            if a["breached"]:
                return "outside"
            if share is None:   # the ranges could not be calculated: kept at the estimates, but not relied on
                return "not_assessed"
            return "uncertain" if share >= UNCERTAIN_SHARE else "within"
        appetite = [{"name": a["name"], "statement": a.get("statement"), "breached": a["breached"],
                     "share_breached": shares.get(a.get("id") or ""), "status": status(a),
                     "points": [{k: p[k] for k in ("loss", "tolerance", "actual", "breached")} for p in a["points"]]}
                    for a in residual.get("appetite") or []]
        previous = None
        closed = sorted((p for p in self.list_periods() if p.status == "closed"), key=lambda p: p.end)
        if closed:
            last = closed[-1]
            facts = self.period_facts(last.key, "unit" if unit_id else "total")
            fact = next((x for x in facts if not unit_id or x.entity_id == unit_id), None)
            if fact is not None and fact.eal_residual is not None:
                previous = {"period": last.key, "mean": fact.eal_residual, "p99": fact.p99,
                            "net_mean": fact.eal_net, "net_p99": fact.p99_net,
                            "currency": last.currency or self.currency_code}
        card = self.model_card(unit_id=unit_id)
        ins = residual.get("insurance") or {}
        insurance = None
        if ins.get("policies"):
            it = ins["total"]
            insurance = {
                "premium": it["premium"], "recovered_mean": it["recovered_mean"],
                "gross": {k: it["gross"].get(k) for k in ("mean", "p99", "tvar99")},
                "net": {k: it["net"].get(k) for k in ("mean", "p99", "tvar99")},
                "net_with_premium": {k: it["net_with_premium"].get(k) for k in ("mean", "p99")},
                "policies": [{"name": p["name"], "premium": p.get("premium"), "recovered": p["recovered"]["mean"],
                              "net_cost": p.get("cost_of_transfer")} for p in ins["policies"]],
                "appetite_within": [a["name"] for a in ins.get("appetite") or [] if not a["breached"]],
            }
        reduction = before["mean"] - total["mean"]
        summary = [f.t("s_expected", f.rough(total["mean"]), len(residual["risks"]), f.rough(reduction),
                       f.pct(reduction / before["mean"] if before["mean"] else None)),
                   f.t("s_bad", f.rough(total["p99"]), f.rough(total.get("tvar99")))]
        if "mean" in bands and "p99" in bands:
            summary.append(f.t("s_range", f.rough(bands["mean"]["low"]), f.rough(bands["mean"]["high"]),
                               f.rough(bands["p99"]["low"]), f.rough(bands["p99"]["high"])))
        outside = [a["name"] for a in appetite if a["status"] == "outside"]
        uncertain = [a for a in appetite if a["status"] == "uncertain"]
        unassessed = [a["name"] for a in appetite if a["status"] == "not_assessed"]
        if outside:
            summary.append(f.t("s_appetite_out", ", ".join(outside)))
        for a in uncertain:
            summary.append(f.t("s_appetite_uncertain", a["name"], f.pct(a["share_breached"])))
        if unassessed:
            summary.append(f.t("s_appetite_unassessed", ", ".join(unassessed)))
        if appetite and not outside and not uncertain and not unassessed:
            summary.append(f.t("s_appetite_ok"))
        if tail_rows:
            summary.append(f.t("s_tail", half or len(tail_rows), tail_rows[0]["name"], f.pct(tail_rows[0]["share"])))
        if previous and previous["currency"] == self.currency_code and previous["mean"]:
            delta = total["mean"] - previous["mean"]
            summary.append(f.t("s_change", previous["period"], f.t("up" if delta >= 0 else "down"),
                               f.money(abs(delta)), f.pct(delta / previous["mean"], 1)))
        unexplained = [r["risk"] for r in contradicted if not r["explained"]]
        if unexplained:
            summary.append(f.t("s_contradicted", len(unexplained), ", ".join(unexplained[:3])
                               + (" …" if len(unexplained) > 3 else "")))
        if insurance:
            summary.append(f.t("s_insurance", f.money(insurance["premium"]), f.rough(insurance["recovered_mean"]),
                               f.rough(insurance["net_with_premium"]["p99"]), f.rough(insurance["gross"]["p99"])))
            for name in insurance["appetite_within"]:
                if name in outside:
                    summary.append(f.t("s_ins_appetite", name))
        if next_controls:
            c = next_controls[0]
            summary.append(f.t("s_control", c["name"], f.money(c.get("benefit")), f.money(c.get("annualised_cost"))))
        return {
            "language": language, "currency": self.currency_code,
            "scope": {"unit_id": unit_id, "name": unit.name if unit else f.t("whole")},
            "made": date.today().isoformat(), "engine": residual.get("engine"), "dependence_note": note,
            "total": {k: total.get(k) for k in ("mean", "p50", "p80", "p90", "p99", "tvar99", "prob_any_loss")},
            "bands": bands, "ranges_note": ranges["note"] if ranges else None,
            "inherent": {k: before.get(k) for k in ("mean", "p80", "p99", "tvar99")},
            "reduction": reduction, "risk_count": len(residual["risks"]), "summary": summary,
            "appetite": appetite, "top_risks": top, "units": by_unit, "tail": tail_rows, "tail_half": half,
            "controls": [{"name": c["name"], "status": c.get("status"), "benefit": c.get("benefit"),
                          "cost": c.get("annualised_cost"), "net": c.get("net_benefit")} for c in next_controls],
            "contradicted": [{"name": r["risk"], "estimate": r["after_controls"], "implied": r["implied_by_controls"],
                              "reason": (r["explained"] or {}).get("reason")} for r in contradicted],
            "insurance": insurance, "previous": previous, "conditions": card["conditions"],
            "fingerprint": card["scope"].get("fingerprint"), "audit_seq": card["scope"].get("audit_seq"),
            "version": card["scope"].get("version"),
        }

    # -- Word -------------------------------------------------------------------------------------

    def management_report_docx(self, unit_id: Optional[str] = None, language: str = "en") -> bytes:
        d = self.management_report(unit_id, language)
        f = Formatter(language, d["currency"])
        doc = ooxml.Document(f"{f.t('title')} {d['scope']['name']}")
        doc.heading(f"{f.t('title')} {f.t('for', d['scope']['name'])}", 0)
        doc.paragraph(f.t("made", d["made"], d["version"], d["currency"]), italic=True, size=9, color="595959")
        doc.heading(f.t("summary"), 1)
        doc.bullets(d["summary"])
        doc.heading(f.t("key"), 1)
        t = d["total"]
        b = d["bands"]
        doc.label_value([(f.t("k_expected"), f.band(t["mean"], b.get("mean"))),
                         (f.t("k_inherent"), f.rough(d["inherent"]["mean"])),
                         (f.t("k_p80"), f.band(t["p80"], b.get("p80"))), (f.t("k_p99"), f.band(t["p99"], b.get("p99"))),
                         (f.t("k_tvar"), f.band(t["tvar99"], b.get("tvar99"))),
                         (f.t("k_any"), f.pct(t["prob_any_loss"])), (f.t("k_risks"), str(d["risk_count"]))])
        doc.heading(f.t("appetite"), 1)
        if d["appetite"]:
            head = f.t("a_head").split("|")
            rows: List[List[Any]] = [head]
            colors: List[Optional[str]] = [None]
            for a in d["appetite"]:
                for p in a["points"]:
                    rows.append([a["name"], f.money(p["loss"]), f.pct(p["tolerance"], 1), f.pct(p["actual"], 1),
                                 self._verdict(f, a, p)])
                    colors.append(ooxml.RED if p["breached"] else
                                  ooxml.GREEN if a["status"] == "within" else ooxml.AMBER)
            doc.table(rows, right=[1, 2, 3], colors=colors)
        else:
            doc.paragraph(f.t("a_none"))
        doc.heading(f.t("top"), 1)
        doc.table([f.t("t_head").split("|")] + [[r["name"], r["unit"], r["owner"] or f.t("none"), f.money(r["mean"]),
                                                  f.money(r["p90"])] for r in d["top_risks"]], right=[3, 4])
        if d["units"]:
            doc.heading(f.t("units"), 1)
            doc.table([f.t("u_head").split("|")] + [[u["name"], str(u["risks"]), f.money(u["mean"]), f.money(u["p99"])]
                                                     for u in d["units"]], right=[1, 2, 3])
            doc.paragraph(f.t("u_note"), italic=True, size=9, color="595959")
        if d["tail"]:
            doc.heading(f.t("tail"), 1)
            doc.table([f.t("tl_head").split("|")] + [[x["name"], f.pct(x["share"]), f.money(x["mean"])]
                                                      for x in d["tail"]], right=[1, 2])
        doc.heading(f.t("controls"), 1)
        if d["controls"]:
            doc.table([f.t("c_head").split("|")] + [[c["name"], self._status(f, c["status"]), f.money(c["benefit"]),
                                                     f.money(c["cost"]), f.money(c["net"])] for c in d["controls"]],
                      right=[2, 3, 4])
        else:
            doc.paragraph(f.t("c_none"))
        if d["insurance"]:
            i = d["insurance"]
            doc.heading(f.t("insurance"), 1)
            doc.table([f.t("i_head").split("|")] + [[p["name"], f.money(p["premium"]), f.money(p["recovered"]),
                                                     f.money(p["net_cost"])] for p in i["policies"]], right=[1, 2, 3])
            doc.table([f.t("i_lines").split("|"),
                       [f.t("k_expected"), f.money(i["gross"]["mean"]), f.money(i["net_with_premium"]["mean"])],
                       [f.t("k_p99"), f.money(i["gross"]["p99"]), f.money(i["net_with_premium"]["p99"])]],
                      right=[1, 2])
            doc.paragraph(f.t("i_note"), italic=True, size=9, color="595959")
        if d["previous"]:
            p = d["previous"]
            doc.heading(f.t("change"), 1)
            after = []
            if d["insurance"]:  # premiums not included; periods closed before closing-4 do not have the figure
                for label, then, now in ((f.t("k_net_expected"), p["net_mean"], d["insurance"]["net"]["mean"]),
                                         (f.t("k_net_p99"), p["net_p99"], d["insurance"]["net"]["p99"])):
                    after.append([label, f.money(then), f.money(now), f.money(now - then) if then is not None else "–"])
            doc.table([f.t("ch_head", p["period"]).split("|"),
                       [f.t("k_expected"), f.money(p["mean"]), f.money(t["mean"]), f.money(t["mean"] - p["mean"])],
                       [f.t("k_p99"), f.money(p["p99"]), f.money(t["p99"]),
                        f.money(t["p99"] - p["p99"]) if p["p99"] is not None else "–"], *after], right=[1, 2, 3])
        if d["contradicted"]:
            doc.heading(f.t("contradicted"), 1)
            doc.table([f.t("cr_head").split("|")] + [[r["name"], f.money(r["estimate"]), f.money(r["implied"]),
                                                      r["reason"] or f.t("cr_no")] for r in d["contradicted"]],
                      right=[1, 2])
        doc.heading(f.t("conditions"), 1)
        if d["conditions"].get("fit_for"):
            doc.paragraph(f.t("fit"), bold=True)
            doc.bullets(d["conditions"]["fit_for"])
        if d["conditions"].get("cautions"):
            doc.paragraph(f.t("cautions"), bold=True)
            doc.bullets(d["conditions"]["cautions"])
        doc.heading(f.t("method"), 1)
        for line in self._method_lines(f, d):
            doc.paragraph(line, size=9, color="595959")
        return doc.save()

    @staticmethod
    def _verdict(f: Formatter, a: Dict[str, Any], p: Dict[str, Any]) -> str:
        if p["breached"]:
            return f.t("outside")
        if a["status"] == "uncertain":
            return f.t("uncertain", f.pct(a["share_breached"]))
        if a["status"] == "not_assessed":
            return f.t("not_assessed")
        return f.t("within")

    @staticmethod
    def _status(f: Formatter, status: Optional[str]) -> str:
        key = f"status_{status}"
        return f.t(key) if key in TEXT else str(status or "")

    @staticmethod
    def _method_lines(f: Formatter, d: Dict[str, Any]) -> List[str]:
        dep = f.t("dep_off") if d["dependence_note"] and d["dependence_note"].startswith("Exact") else (
            f.t("dep_on") if d["dependence_note"] else f.t("dep_none"))
        lines = f.t("m_lines", dep, (d["fingerprint"] or "")[:16], d["audit_seq"]).split("|")
        return lines[:-1] + [f.t("m_range")] + lines[-1:] if d["bands"] else lines

    # -- PowerPoint -------------------------------------------------------------------------------

    def management_report_pptx(self, unit_id: Optional[str] = None, language: str = "en") -> bytes:
        d = self.management_report(unit_id, language)
        f = Formatter(language, d["currency"])
        deck = ooxml.Presentation(f"{f.t('title')} {d['scope']['name']}",
                                  footer=f"{f.t('title')} · {d['scope']['name']} · {d['made']}")
        s = deck.slide(f"{f.t('title')} {f.t('for', d['scope']['name'])}")
        s.text(0.5, 1.4, 12.3, 0.5, [f.t("made", d["made"], d["version"], d["currency"])], size=12, color="595959")
        s.text(0.5, 2.1, 12.3, 4.6, ["• " + line for line in d["summary"]], size=18)
        s = deck.slide(f.t("key"))
        t = d["total"]
        tiles = [("mean", f.t("k_expected"), ooxml.ACCENT), ("p80", f.t("k_p80"), "2E75B6"),
                 ("p99", f.t("k_p99"), ooxml.AMBER), ("tvar99", f.t("k_tvar"), ooxml.RED)]
        for i, (key, label, color) in enumerate(tiles):
            x = 0.5 + i * 3.1
            s.box(x, 1.6, 2.9, 1.5, color, f.short(t[key]), size=26)
            band = d["bands"].get(key)
            lines = [label] + ([f"90%: {f.short(band['low'])} – {f.short(band['high'])}"] if band else [])
            s.text(x, 3.2, 2.9, 0.9, lines, size=13, align="ctr")
        s.text(0.5, 4.3, 12.3, 2.4, [
            f"{f.t('k_inherent')}: {f.money(d['inherent']['mean'])}",
            f"{f.t('k_any')}: {f.pct(t['prob_any_loss'])}   ·   {f.t('k_risks')}: {d['risk_count']}"], size=16)
        s = deck.slide(f.t("appetite"))
        if d["appetite"]:
            rows: List[List[Any]] = [f.t("a_head").split("|")]
            for a in d["appetite"]:
                for p in a["points"]:
                    rows.append([a["name"], f.money(p["loss"]), f.pct(p["tolerance"], 1), f.pct(p["actual"], 1),
                                 self._verdict(f, a, p)])
            s.table(0.5, 1.5, [4.3, 2.2, 2.0, 2.0, 1.8], rows[:14], right=[1, 2, 3])
        else:
            s.text(0.5, 1.6, 12.3, 1, [f.t("a_none")], size=16)
        s = deck.slide(f.t("top"))
        top = d["top_risks"][:8]
        largest = max((r["mean"] for r in top), default=0) or 1
        for i, r in enumerate(top):
            y = 1.45 + i * 0.66
            s.text(0.5, y, 4.4, 0.6, [r["name"], r["unit"]], size=12)
            s.box(5.0, y + 0.08, 5.6 * r["mean"] / largest, 0.42, ooxml.ACCENT)
            s.text(10.75, y + 0.08, 2.1, 0.42, [f.short(r["mean"])], size=12, align="r")
        if d["units"]:
            s = deck.slide(f.t("units"))
            s.table(0.5, 1.5, [5.3, 1.4, 2.8, 2.8], [f.t("u_head").split("|")] + [
                [u["name"], str(u["risks"]), f.money(u["mean"]), f.money(u["p99"])] for u in d["units"][:12]],
                right=[1, 2, 3])
            s.text(0.5, 6.4, 12.3, 0.4, [f.t("u_note")], size=11, color="595959")
        if d["tail"]:
            s = deck.slide(f.t("tail"))
            for i, x in enumerate(d["tail"]):
                y = 1.5 + i * 0.9
                s.text(0.5, y, 4.4, 0.7, [x["name"]], size=14)
                s.box(5.0, y + 0.1, 6.0 * x["share"], 0.5, ooxml.RED)
                s.text(11.2, y + 0.1, 1.6, 0.5, [f.pct(x["share"])], size=14, align="r")
        s = deck.slide(f.t("controls"))
        if d["controls"]:
            s.table(0.5, 1.5, [4.6, 1.9, 2.0, 1.9, 1.9], [f.t("c_head").split("|")] + [
                [c["name"], self._status(f, c["status"]), f.money(c["benefit"]), f.money(c["cost"]), f.money(c["net"])]
                for c in d["controls"]], right=[2, 3, 4])
        else:
            s.text(0.5, 1.6, 12.3, 1, [f.t("c_none")], size=16)
        if d["insurance"]:
            i = d["insurance"]
            s = deck.slide(f.t("insurance"))
            s.table(0.5, 1.5, [5.0, 2.4, 2.4, 2.5], [f.t("i_head").split("|")] + [
                [p["name"], f.money(p["premium"]), f.money(p["recovered"]), f.money(p["net_cost"])]
                for p in i["policies"]], right=[1, 2, 3])
            s.table(0.5, 4.0, [5.0, 3.6, 3.7], [f.t("i_lines").split("|"),
                    [f.t("k_expected"), f.money(i["gross"]["mean"]), f.money(i["net_with_premium"]["mean"])],
                    [f.t("k_p99"), f.money(i["gross"]["p99"]), f.money(i["net_with_premium"]["p99"])]], right=[1, 2])
        if d["contradicted"]:
            s = deck.slide(f.t("contradicted"))
            s.table(0.5, 1.5, [4.0, 2.1, 2.2, 4.0], [f.t("cr_head").split("|")] + [
                [r["name"], f.money(r["estimate"]), f.money(r["implied"]), (r["reason"] or f.t("cr_no"))[:80]]
                for r in d["contradicted"][:10]], right=[1, 2])
        s = deck.slide(f.t("conditions"))
        lines = []
        if d["conditions"].get("fit_for"):
            lines += [f.t("fit")] + ["• " + x for x in d["conditions"]["fit_for"]]
        if d["conditions"].get("cautions"):
            lines += [f.t("cautions")] + ["• " + x for x in d["conditions"]["cautions"]]
        s.text(0.5, 1.4, 12.3, 3.9, lines, size=14)
        s.text(0.5, 5.4, 12.3, 1.5, self._method_lines(f, d), size=10, color="595959")
        return deck.save()
