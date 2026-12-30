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
import re
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Set, Tuple

from ..domain import ooxml
from ..domain.decisions import how_often
from ..domain.errors import ValidationError
from ..domain.models import Appetite, AuditEntry, BusinessUnit, Control, Finding, Objective, Person, Risk
from .control_assurance import UNASSESSED
from .effectiveness import STATE

LANGUAGES = ("en", "da")
TOP_RISKS = 10
REPORT_TRIALS = 50_000      # when the reports mode simulates (as the customer report)
NOISE = 0.005               # a change of the expected loss smaller than this is no change
NOISE_TAIL = 0.03           # the percentiles come from different calculations (simulated, exact): closer is the same
STALE_DAYS = 31             # figures fetched from another application longer ago than this need a new sync
SWAP = str.maketrans(".,", ",.")   # 1,200.5 -> 1.200,5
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
    "s_bad": {"en": "In a bad year (1 in 10) the loss is {} or more; in a typical year it is {}.",
              "da": "I et dårligt år (1 ud af 10) er tabet {} eller mere; i et typisk år er det {}."},
    "s_appetite_ok": {"en": "The losses are within every risk appetite.",
                      "da": "Tabene er inden for alle risikoappetitter."},
    "s_appetite_out": {"en": "Outside appetite: {}.", "da": "Uden for appetitten: {}."},
    "s_appetite_uncertain": {"en": "The figures cannot say whether {} is kept: within what the estimates allow, it is "
                                   "breached in {} of the cases. Narrow the estimates that matter most before "
                                   "deciding on it.",
                             "da": "Tallene kan ikke sige, om {} overholdes: inden for det, estimaterne tillader, "
                                   "brydes den i {} af tilfældene. Gør de vigtigste estimater mere præcise, før der "
                                   "besluttes på den."},
    "s_appetite_likely": {"en": "{} is probably breached: it is kept at the estimates themselves, but breached in {} of "
                                "the cases they allow.",
                          "da": "{} er sandsynligvis brudt: den holder ved selve estimaterne, men brydes i {} af de "
                                "tilfælde, de tillader."},
    "likely": {"en": "PROBABLY OUTSIDE ({})", "da": "SANDSYNLIGVIS UDENFOR ({})"},
    "s_decide": {"en": "{} matters need a decision or follow-up (see the list).",
                 "da": "{} forhold kræver en beslutning eller opfølgning (se listen)."},
    "s_failed": {"en": "{} controls failed their latest test, wholly or partly. The figures count them as they are "
                       "registered; at the failure rates their tests suggest, the expected loss is {} higher a year.",
                 "da": "{} kontroller bestod ikke deres seneste test helt. Tallene regner med dem, som de er "
                       "registreret; med de fejlrater, testene peger på, er det forventede tab {} højere om året."},
    "s_no_change": {"en": "The expected loss is unchanged since {}.",
                    "da": "Det forventede tab er uændret siden {}."},
    "decide": {"en": "Needs a decision or follow-up", "da": "Kræver en beslutning eller opfølgning"},
    "d_head": {"en": "What|Concerns|Responsible|Due", "da": "Hvad|Vedrører|Ansvarlig|Frist"},
    "d_none": {"en": "Nothing registered needs a decision now.", "da": "Intet registreret kræver en beslutning nu."},
    "d_appetite_outside": {"en": "Outside appetite: lower the risk, or change the appetite",
                           "da": "Uden for appetitten: sænk risikoen, eller ændr appetitten"},
    "d_appetite_likely": {"en": "Appetite probably breached", "da": "Appetitten er sandsynligvis brudt"},
    "d_objective": {"en": "Objective outside its tolerance", "da": "Mål uden for sin tolerance"},
    "d_acc_EXPIRED": {"en": "Risk acceptance has expired", "da": "Risikoaccept er udløbet"},
    "d_acc_NOT_ACCEPTED": {"en": "To be accepted, but nobody has", "da": "Skal accepteres, men ingen har gjort det"},
    "d_acc_TAIL_HIGHER": {"en": "Accepted, but the worst years are worse since",
                          "da": "Accepteret, men de værste år er blevet værre siden"},
    "d_acc": {"en": "Accepted, but the expected loss is higher since",
              "da": "Accepteret, men det forventede tab er steget siden"},
    "d_kri": {"en": "Key risk indicator in the red", "da": "Risikoindikator er rød"},
    "d_kri_none": {"en": "Risk indicator without a value: its scan or catalogue is missing or too old",
                   "da": "Risikoindikator uden værdi: dens scanning eller katalog mangler eller er for gammelt"},
    "d_finding": {"en": "Finding overdue", "da": "Fund er over fristen"},
    "d_owner": {"en": "Large risk without an owner", "da": "Stor risiko uden ejer"},
    "d_third": {"en": "Third party needs attention", "da": "Tredjepart kræver opmærksomhed"},
    "d_sync": {"en": "Data not fetched for over a month", "da": "Data er ikke hentet i over en måned"},
    "d_left": {"en": "Control no longer in place, but still in the figures",
               "da": "Kontrol er ikke længere på plads, men er stadig med i tallene"},
    "d_unproven": {"en": "Control not concluded effective: its effect counts 0%",
                   "da": "Kontrol er ikke konkluderet effektiv: dens virkning tæller 0 %"},
    "d_unassessed": {"en": "Control not assessed yet: assess it, its effect counts 0% until then",
                     "da": "Kontrol er ikke vurderet endnu: vurdér den, indtil da tæller dens virkning 0 %"},
    "d_still_in": {"en": "Control not concluded effective, but still in an estimate: assess the risk again",
                   "da": "Kontrol er ikke konkluderet effektiv, men stadig med i et estimat: vurdér risikoen igen"},
    "d_override": {"en": "Control not concluded effective counts by an override until",
                   "da": "Kontrol, der ikke er konkluderet effektiv, regnes med efter en undtagelse til"},
    "no_owner": {"en": "NO OWNER", "da": "INGEN EJER"},
    "failed": {"en": "Controls that did not pass their latest test",
               "da": "Kontroller, der ikke bestod deres seneste test"},
    "f_head": {"en": "Control|Tested|Failure rate used|Tests suggest|Loss a year not in the figures",
               "da": "Kontrol|Testet|Fejlrate brugt|Testene peger på|Tab om året, der ikke er i tallene"},
    "yardstick": {"en": "Limits changed since {}", "da": "Grænser ændret siden {}"},
    "y_head": {"en": "What|Changed|By|Was|Now", "da": "Hvad|Ændret|Af|Var|Nu"},
    "y_note": {"en": "A verdict above can come from a changed limit rather than from less risk. The estimates of {} "
                     "risks were changed in the same time.",
               "da": "En vurdering ovenfor kan skyldes en ændret grænse og ikke mindre risiko. Estimaterne for {} "
                     "risici er ændret i samme tidsrum."},
    "own_risks": {"en": "{} (own risks)", "da": "{} (egne risici)"},
    "source": {"en": "From {}, last fetched {} UTC.", "da": "Fra {}, senest hentet {} UTC."},
    "source_never": {"en": "From {}: never fetched.", "da": "Fra {}: aldrig hentet."},
    "s_range": {"en": "The estimates are uncertain: with 90% probability the expected loss is between {} and {}, and "
                      "the bad year between {} and {}.",
                "da": "Estimaterne er usikre: med 90% sandsynlighed ligger det forventede tab mellem {} og {}, og "
                      "det dårlige år mellem {} og {}."},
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
    "s_tail": {"en": "{} risks cause half of the worst years (1 in 100); the largest is {} ({}).",
               "da": "{} risici står for halvdelen af de værste år (1 ud af 100); den største er {} ({})."},
    "s_tail_one": {"en": "One risk causes half of the worst years (1 in 100): {} ({}).",
                   "da": "Én risiko står for halvdelen af de værste år (1 ud af 100): {} ({})."},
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
    "s_ins_appetite": {"en": "With insurance, {} is within appetite, also when the premiums count as a loss.",
                       "da": "Med forsikring er {} inden for appetitten, også når præmien regnes som et tab."},
    "s_expected_only": {"en": "We expect to lose {} a year from {} risks.",
                        "da": "Vi forventer at tabe {} om året fra {} risici."},
    "s_uncounted": {"en": "NOT COUNTED: the effect of the implemented controls on {} risks is not in these figures, "
                          "because nobody has said whether the estimate is from before or after them: {}.",
                    "da": "IKKE REGNET MED: Virkningen af de implementerede kontroller på {} risici er ikke med i "
                          "tallene, fordi ingen har sagt, om estimatet er fra før eller efter dem: {}."},
    "s_included": {"en": "For {} risks the estimate was made with the controls in place, so what the controls remove "
                         "is not known: {}.",
                   "da": "For {} risici er estimatet lavet med kontrollerne på plads, så det vides ikke, hvad "
                         "kontrollerne fjerner: {}."},
    "s_ins_appetite_not": {"en": "With insurance, {} is within appetite, but not when the premiums count as a loss.",
                           "da": "Med forsikring er {} inden for appetitten, men ikke når præmien regnes som et tab."},
    "s_contradicted": {"en": "The figures rest on {} estimates after controls that the implemented controls "
                             "contradict and nobody has explained: {}.",
                       "da": "Tallene bygger på {} estimater efter kontroller, som de implementerede kontroller "
                             "modsiger, og som ingen har begrundet: {}."},
    "contradicted": {"en": "Estimates after controls that the controls contradict",
                     "da": "Estimater efter kontroller, som kontrollerne modsiger"},
    "cr_head": {"en": "Risk|Estimate a year|The controls imply|Explained",
                "da": "Risiko|Estimat om året|Kontrollerne giver|Begrundet"},
    "cr_no": {"en": "NO", "da": "NEJ"},
    "s_zero": {"en": "{} controls that are in place count 0%, because they are not concluded effective: {}.",
               "da": "{} kontroller, der er på plads, tæller 0 %, fordi de ikke er konkluderet effektive: {}."},
    "s_unassessed": {"en": "{} controls that are in place are not assessed yet, so they count 0%: {}. That is missing "
                           "evidence, not a new risk: if they work, the expected loss a year is {} lower.",
                     "da": "{} kontroller, der er på plads, er ikke vurderet endnu og tæller derfor 0 %: {}. Det er manglende "
                           "bevis, ikke en ny risiko: Hvis de virker, er det forventede tab om året {} lavere."},
    "s_unproven": {"en": "The effect of {} controls that are not concluded effective is in the figures all the same: {}. "
                         "Without it the expected loss a year would be {} higher.",
                   "da": "Virkningen af {} kontroller, som ikke er konkluderet effektive, er alligevel med i tallene: {}. "
                         "Uden den ville det forventede tab om året være {} højere."},
    "unproven": {"en": "Controls in place that are not concluded effective",
                 "da": "Kontroller på plads, der ikke er konkluderet effektive"},
    "un_head": {"en": "Control|Conclusion|Risks|Loss a year|Without the effect|Counts",
                "da": "Kontrol|Konklusion|Risici|Tab om året|Uden virkningen|Regnes med"},
    "un_zero": {"en": "0%", "da": "0 %"},
    "un_still": {"en": "In the estimate: assess the risk again", "da": "I estimatet: vurdér risikoen igen"},
    "un_until": {"en": "Override until {}: {}", "da": "Undtagelse til {}: {}"},
    "un_work": {"en": "If the controls that count 0% did work, the expected loss a year would be lower by {}. All of them "
                      "together: {}.",
                "da": "Hvis de kontroller, der tæller 0 %, virkede, ville det forventede tab om året være lavere med {}. "
                      "Alle tilsammen: {}."},
    "un_note": {"en": "All the risks together, calculated as independent and before insurance: expected loss {} a year, "
                      "without the effects still in it {}; P99 {}, without {}.",
                "da": "Alle risici tilsammen, regnet som uafhængige og før forsikring: forventet tab {} om året, uden "
                      "de virkninger, der stadig er med, {}; P99 {}, uden {}."},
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
    "k_p50": {"en": "A typical year (P50)", "da": "Et typisk år (P50)"},
    "k_p80": {"en": "One year in five (P80)", "da": "Et år ud af fem (P80)"},
    "k_p90": {"en": "A bad year, one in ten (P90)", "da": "Et dårligt år, ét ud af ti (P90)"},
    "k_p99": {"en": "A year in a hundred (P99)", "da": "Et år ud af hundrede (P99)"},
    "k_tvar": {"en": "Average of those years (TVaR 99)", "da": "Gennemsnit af de år (TVaR 99)"},
    "k_any": {"en": "Chance of any loss in a year", "da": "Chance for et tab i løbet af et år"},
    "k_risks": {"en": "Risks", "da": "Risici"},
    "appetite": {"en": "Risk appetite", "da": "Risikoappetit"},
    "a_none": {"en": "No risk appetite is set for this scope.", "da": "Der er ikke sat en risikoappetit for dette "
                                                                       "omfang."},
    "a_head": {"en": "Appetite|Loss above|Accepted chance|Chance at the estimates|Chance with their uncertainty|",
               "da": "Appetit|Tab over|Accepteret chance|Chance ved estimaterne|Chance med usikkerheden|"},
    "within": {"en": "within", "da": "inden for"}, "outside": {"en": "OUTSIDE", "da": "UDENFOR"},
    "top": {"en": "The largest risks", "da": "De største risici"},
    "t_head": {"en": "Risk|Unit|Owner|Chance a year|Expected a year|P90",
               "da": "Risiko|Enhed|Ejer|Chance om året|Forventet om året|P90"},
    "t_note": {"en": "P90 is what the risk costs in 1 of 10 years. It is 0 for a risk that happens more seldom than "
                     "that, however much it costs when it does: see who causes the worst years.",
               "da": "P90 er, hvad risikoen koster i 1 ud af 10 år. Den er 0 for en risiko, der sker sjældnere end "
                     "det, uanset hvor dyr den er, når den sker: se hvem der giver de værste år."},
    "units": {"en": "By unit", "da": "Efter enhed"},
    "u_head": {"en": "Unit|Risks|Expected a year|P90 with the units below",
               "da": "Enhed|Risici|Forventet om året|P90 med enhederne under"},
    "u_note": {"en": "Each unit includes the units below it, so the P90s cannot be added up. P90 "
                     "is 0 when a loss is rarer than one year in ten.",
               "da": "Hver enhed indeholder enhederne under den, så P90 kan ikke lægges sammen. "
                     "P90 er 0, når et tab er sjældnere end ét år ud af ti."},
    "far": {"en": "The rare years", "da": "De sjældne år"},
    "far_note": {"en": "Read these as an order of magnitude and a direction, not as an amount to plan by. Few or no "
                       "data reach this far, so they follow from the shape chosen for the losses. They are used to "
                       "judge insurance and to compare with earlier periods. For a rare and large event, ask instead "
                       "how often it must happen before an investment pays (see the controls).",
                 "da": "Læs dem som en størrelsesorden og en retning, ikke som et beløb at planlægge efter. Der er få "
                       "eller ingen data så langt ude, så de følger af den form, der er valgt for tabene. De bruges "
                       "til at vurdere forsikring og til at sammenligne med tidligere perioder. Spørg i stedet ved en "
                       "sjælden og stor hændelse, hvor ofte den skal ske, før en investering kan betale sig (se "
                       "kontrollerne)."},
    "tail": {"en": "Who causes the worst years", "da": "Hvem står for de værste år"},
    "tl_head": {"en": "Risk|Share of the worst 1%|Expected a year",
                "da": "Risiko|Andel af de værste 1%|Forventet om året"},
    "tl_note": {"en": "The shares are simulated: ± is their 90% margin.",
                "da": "Andelene er simuleret: ± er deres margen på 90%."},
    "controls": {"en": "Controls worth doing next", "da": "Kontroller, der er værd at gennemføre"},
    "c_head": {"en": "Control|Status|Removes a year|Costs a year|Net a year|Pays at|Pays if it happens|Estimated",
               "da": "Kontrol|Status|Fjerner om året|Koster om året|Netto om året|Betaler sig ved|Betaler sig, hvis det sker|Skønnet"},
    "c_note": {"en": "Pays at: the share of its stated effect the control must deliver to pay for itself. Near 100% "
                     "there is no margin for the effect being overstated. Pays if it happens: how often its risks must happen "
                     "without the control, at the least, for it to pay for itself, beside how often they are "
                     "estimated to.",
               "da": "Betaler sig ved: den andel af den angivne virkning, kontrollen skal levere for at tjene sig "
                     "hjem. Tæt på 100% er der ingen margin, hvis virkningen er overvurderet. Betaler sig, hvis det sker: "
                     "hvor ofte dens risici mindst skal ske uden kontrollen, før den tjener sig hjem, ved siden af "
                     "hvor ofte de skønnes at ske."},
    "c_none": {"en": "No planned control removes more than it costs a year (or none has a cost and an effect yet).",
               "da": "Ingen planlagt kontrol fjerner mere, end den koster om året (eller ingen har endnu en omkostning "
                     "og en effekt)."},
    "change": {"en": "Since the last closed period", "da": "Siden sidste lukkede periode"},
    "ch_head": {"en": "|{}|Now|Change", "da": "|{}|Nu|Ændring"},
    "conditions": {"en": "How far the figures can be relied on", "da": "Hvor langt tallene kan bruges"},
    "fit": {"en": "Fit for", "da": "Egnet til"}, "cautions": {"en": "Be careful with", "da": "Vær varsom med"},
    "method": {"en": "About the figures", "da": "Om tallene"},
    "m_lines": {"en": "The figures are calculated from each risk's estimates of how often it happens and what it "
                      "costs, with the controls in place. Percentiles (P80, P90) cannot be added up across risks or "
                      "units; the expected loss can.|{}|Data fingerprint {} · audit log entry {}.",
                "da": "Tallene er beregnet ud fra hver risikos estimater af, hvor ofte den sker, og hvad den koster, "
                      "med de kontroller, der er på plads. Percentiler (P80, P90) kan ikke lægges sammen på tværs af "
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
    texts = TEXT      # another report has its own

    def __init__(self, language: str, currency: str):
        self.language, self.currency = language, currency

    def t(self, key: str, *args: Any) -> str:
        text = self.texts[key][self.language]
        return text.format(*args) if args else text

    def money(self, value: Optional[float]) -> str:
        if value is None:
            return "–"
        return f"{self.number(value)} {self.currency}"

    def number(self, value: float) -> str:
        text = f"{value:,.0f}"
        return text.replace(",", ".") if self.language == "da" else text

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

    def often(self, events: Optional[float]) -> str:
        """How often: "every 40 years"."""
        if not events:
            return "–"
        from ..gui.i18n import translated  # texts only: it needs no Qt
        text = how_often(events)
        return translated(text.translate(SWAP), self.language) if self.language == "da" else text

    def pct(self, value: Optional[float], digits: int = 0) -> str:
        if value is None:
            return "–"
        text = f"{value * 100:.{digits}f}%"
        return text.replace(".", ",") if self.language == "da" else text


def stale_sources(svc: Any) -> List[str]:
    """The applications whose data was last fetched more than STALE_DAYS ago, or never: name and day."""
    from .integration import last_syncs
    owners = sorted({owner for owner, _ in getattr(svc, "owned", {}).values()})
    known = last_syncs(svc) if owners else {}
    limit = (date.today() - timedelta(days=STALE_DAYS)).isoformat()
    return [f"{o} ({known[o]['at'][:10] if o in known else '–'})" for o in owners
            if o not in known or known[o]["at"][:10] < limit]


class ManagementReport:
    if TYPE_CHECKING:  # members of other service areas this one uses
        from ..storage.base import Repository
        repo: Repository
        def third_party_findings(self, g: Optional[Dict[str, Any]] = None,
                                 today: Optional[date] = None) -> List[Dict[str, Any]]: ...

        @property
        def currency_code(self) -> str: ...
        def engine_for(self, purpose: str, unit_id: Optional[str] = None,
                       full: Optional[bool] = None) -> Tuple[str, Optional[str], bool]: ...
        def simulation_report(self, n_trials: int = 50_000, seed: Optional[int] = 42, residual: bool = True,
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
        def uncounted_controls(self) -> List[Dict[str, Any]]: ...
        def list_periods(self) -> List[Any]: ...
        owned: Dict[str, Any]
        def acceptance_reviews(self, today: Optional[date] = None) -> List[Dict[str, Any]]: ...
        def kri_overview(self, as_of: Optional[str] = None, months: int = 12) -> Dict[str, Any]: ...
        def control_failure_rates(self, years: float = 3.0, by_reference: bool = False) -> List[Dict[str, Any]]: ...
        def latest_control_tests(self) -> Dict[str, Any]: ...
        def effects_left(self) -> List[Dict[str, Any]]: ...
        def unproven_effects(self, unit_id: Optional[str] = None, totals: bool = True) -> Dict[str, Any]: ...
        def risk_scores(self, risk: Risk, g: Optional[Dict[str, Any]] = None) -> Dict[str, Any]: ...
        def _graph(self) -> Dict[str, Any]: ...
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
                "p90": r["p90"], "chance": r.get("prob_any_loss")} for r in sorted(residual["risks"], key=lambda r: -r["mean"])[:TOP_RISKS]]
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
                           "mean": u["rolled_up"]["mean"], "p90": u["rolled_up"]["p90"], "p99": u["rolled_up"]["p99"]} for u in children),
                         key=lambda u: -u["mean"])
        # the risks placed on the units above these: without them the table does not add up to the total
        shown = {u["id"] for u in children}
        direct: Dict[str, int] = {}
        for r in residual["risks"]:
            direct[r.get("business_unit_id")] = direct.get(r.get("business_unit_id"), 0) + 1
        above = {uid for u in children for uid in self._above(u["id"], parent)} - shown
        by_unit += [{"id": u["id"], "name": f.t("own_risks", u["name"]), "risks": direct[u["id"]],
                     "mean": u["own"]["mean"], "p90": u["own"]["p90"], "p99": u["own"]["p99"]}
                    for u in rows if u["id"] in above and direct.get(u["id"])]
        try:
            tail = self.tail_contributions(n_trials=REPORT_TRIALS, seed=42, unit_id=unit_id, level=99)
            means = {r["id"]: r["mean"] for r in residual["risks"]}   # one expected loss per risk in the report
            tail_rows = [{"name": t["name"], "share": t["share"], "mean": means.get(t["id"], t.get("mean")),
                          "margin": 1.645 * t["std_error"] / tail["tvar"] if t.get("std_error") and tail["tvar"]
                          else None} for t in tail["risks"][:5]]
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
            for k in ("mean", "p50", "p80", "p90", "p99", "tvar99"):
                r = ranges["figures"].get(k) or {}
                if r.get("today") and total.get(k) is not None:
                    bands[k] = {"low": total[k] * r["p5"] / r["today"], "high": total[k] * r["p95"] / r["today"]}
            shares = {a["id"]: a["share_breached"] for a in ranges["appetite"]}
        chances = {(a["id"], p["loss"]): p["with_uncertainty"] for a in (ranges or {}).get("appetite", [])
                   for p in a["points"]}

        def status(a: Dict[str, Any]) -> str:
            share = shares.get(a.get("id") or "")
            if a["breached"]:
                return "outside"
            if share is None:   # the ranges could not be calculated: kept at the estimates, but not relied on
                return "not_assessed"
            return "likely" if share > 0.5 else "uncertain" if share >= UNCERTAIN_SHARE else "within"
        appetite = [{"name": a["name"], "statement": a.get("statement"), "breached": a["breached"],
                     "share_breached": shares.get(a.get("id") or ""), "status": status(a),
                     "points": [{**{k: p[k] for k in ("loss", "tolerance", "actual", "breached")},
                                 "with_uncertainty": chances.get((a.get("id"), p["loss"]))} for p in a["points"]]}
                    for a in residual.get("appetite") or []]
        previous = None
        closed = sorted((p for p in self.list_periods() if p.status == "closed"), key=lambda p: p.end)
        if closed:
            last = closed[-1]
            facts = self.period_facts(last.key, "unit" if unit_id else "total")
            fact = next((x for x in facts if not unit_id or x.entity_id == unit_id), None)
            if fact is not None and fact.eal_residual is not None:
                previous = {"period": last.key, "mean": fact.eal_residual, "p90": fact.p90, "p99": fact.p99,
                            "net_mean": fact.eal_net, "net_p99": fact.p99_net,
                            "currency": last.currency or self.currency_code}
        # held against the exact expected loss, as the closing is, not against this report's simulated one
        graph = self._graph()
        now = sum(float(self.risk_scores(stored[i], graph)["residual"]["expected_annual_loss"] or 0)
                  for i in in_scope if i in stored)
        since = closed[-1].end if closed else (date.today() - timedelta(days=90)).isoformat()
        failed = self._failed_controls(values, in_scope)
        unproven = self.unproven_effects(unit_id)
        decisions = self._to_decide(f, appetite, residual, top, in_scope, people, unproven["controls"])
        limits, estimates = self._changed_limits(f, since, in_scope)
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
                "appetite_within_with_premium": [a["name"] for a in ins.get("appetite") or []
                                                 if not a["breached_with_premium"]],
            }
        reduction = before["mean"] - total["mean"]
        one_estimate = [r for r in self.uncounted_controls() if r["risk_id"] in in_scope]
        # with the same figure before and after, nothing is known of what the controls remove: that is not 0
        summary = [f.t("s_expected_only", f.rough(total["mean"]), len(residual["risks"]))
                   if one_estimate and reduction <= 1e-6 * max(before["mean"], 1.0) else
                   f.t("s_expected", f.rough(total["mean"]), len(residual["risks"]), f.rough(reduction),
                       f.pct(reduction / before["mean"] if before["mean"] else None))]
        for key, told in (("s_uncounted", False), ("s_included", True)):
            names = [r["risk"] for r in one_estimate if bool(r["said"]) == told]
            if names:
                summary.append(f.t(key, len(names), ", ".join(names[:3]) + (" …" if len(names) > 3 else "")))
        summary += [f.t("s_bad", f.rough(total["p90"]), f.rough(total["p50"]))]
        if "mean" in bands and "p90" in bands:
            summary.append(f.t("s_range", f.rough(bands["mean"]["low"]), f.rough(bands["mean"]["high"]),
                               f.rough(bands["p90"]["low"]), f.rough(bands["p90"]["high"])))
        outside = [a["name"] for a in appetite if a["status"] == "outside"]
        uncertain = [a for a in appetite if a["status"] == "uncertain"]
        unassessed = [a["name"] for a in appetite if a["status"] == "not_assessed"]
        if outside:
            summary.append(f.t("s_appetite_out", ", ".join(outside)))
        for a in uncertain:
            summary.append(f.t("s_appetite_uncertain", a["name"], f.pct(a["share_breached"])))
        if unassessed:
            summary.append(f.t("s_appetite_unassessed", ", ".join(unassessed)))
        likely = [a for a in appetite if a["status"] == "likely"]
        for a in likely:
            summary.append(f.t("s_appetite_likely", a["name"], f.pct(a["share_breached"])))
        if appetite and not outside and not uncertain and not unassessed and not likely:
            summary.append(f.t("s_appetite_ok"))
        if tail_rows:
            first = tail_rows[0]["name"], f.pct(tail_rows[0]["share"])
            summary.append(f.t("s_tail_one", *first) if half == 1 else f.t("s_tail", half or len(tail_rows), *first))
        if previous and previous["currency"] == self.currency_code and previous["mean"]:
            delta = now - previous["mean"]
            summary.append(f.t("s_change", previous["period"], f.t("up" if delta >= 0 else "down"),
                               f.rough(abs(delta)), f.pct(delta / previous["mean"], 1))
                           if abs(delta) > NOISE * previous["mean"] else f.t("s_no_change", previous["period"]))
        if failed:
            summary.append(f.t("s_failed", len(failed), f.rough(sum(c["missing"] or 0 for c in failed))))
        if decisions:
            summary.append(f.t("s_decide", len(decisions)))
        unexplained = [r["risk"] for r in contradicted if not r["explained"]]
        if unexplained:
            summary.append(f.t("s_contradicted", len(unexplained), ", ".join(unexplained[:3])
                               + (" …" if len(unexplained) > 3 else "")))
        work = unproven["if_they_work"]
        by_state: List[Dict[str, Any]] = work["by_state"] if work else []
        nobody_said: Dict[str, Any] = next((x for x in by_state if x["state"] == UNASSESSED), {})
        if nobody_said:
            names = nobody_said["controls"]
            summary.append(f.t("s_unassessed", len(names), ", ".join(names[:3]) + (" …" if len(names) > 3 else ""),
                               f.rough(nobody_said["lower"])))
        zero = [c["name"] for c in unproven["controls"] if not c["counts"] and not c["risks"]
                and not (nobody_said and c["name"] in nobody_said["controls"])]
        if zero:
            summary.append(f.t("s_zero", len(zero), ", ".join(zero[:3]) + (" …" if len(zero) > 3 else "")))
        if unproven["total"]:
            names = [c["name"] for c in unproven["controls"] if c["risks"]]
            summary.append(f.t("s_unproven", len(names), ", ".join(names[:3]) + (" …" if len(names) > 3 else ""),
                               f.rough(unproven["total"]["eal_without"] - unproven["total"]["eal"])))
        if insurance:
            summary.append(f.t("s_insurance", f.money(insurance["premium"]), f.rough(insurance["recovered_mean"]),
                               f.rough(insurance["net_with_premium"]["p99"]), f.rough(insurance["gross"]["p99"])))
            for name in insurance["appetite_within"]:
                if name in outside:
                    summary.append(f.t("s_ins_appetite" if name in insurance["appetite_within_with_premium"]
                                       else "s_ins_appetite_not", name))
        if next_controls:
            c = next_controls[0]
            summary.append(f.t("s_control", c["name"], f.rough(c.get("benefit")), f.money(c.get("annualised_cost"))))
        return {
            "language": language, "currency": self.currency_code,
            "scope": {"unit_id": unit_id, "name": unit.name if unit else f.t("whole")},
            "made": date.today().isoformat(), "engine": residual.get("engine"), "dependence_note": note,
            "total": {k: total.get(k) for k in ("mean", "p50", "p80", "p90", "p99", "tvar99", "prob_any_loss")},
            "bands": bands, "ranges_note": ranges["note"] if ranges else None,
            "inherent": {k: before.get(k) for k in ("mean", "p80", "p90", "p99", "tvar99")},
            "reduction": reduction, "risk_count": len(residual["risks"]), "summary": summary,
            "appetite": appetite, "top_risks": top, "units": by_unit, "tail": tail_rows, "tail_half": half,
            "controls": [{"name": c["name"], "status": c.get("status"), "benefit": c.get("benefit"),
                          "cost": c.get("annualised_cost"), "net": c.get("net_benefit"),
                          "break_even": c["annualised_cost"] / c["benefit"] if c.get("benefit") else None,
                          "often": c["frequency_without"],
                          "needed": c["needed_frequency"]}
                         for c in next_controls],
            "decisions": decisions, "failed_controls": failed, "limits_changed": limits, "since": since,
            "estimates_changed": estimates, "expected_now": now,
            "sources": [{"name": o, "at": ((card.get("sources") or {}).get(o) or {}).get("at")}
                        for o in sorted({owner for owner, _ in self.owned.values()})],
            "contradicted": [{"name": r["risk"], "estimate": r["after_controls"], "implied": r["implied_by_controls"],
                              "reason": (r["explained"] or {}).get("reason")} for r in contradicted],
            "unproven": [{"name": c["name"], "state": c["state"], "assessed_on": c["assessed_on"],
                          "risks": list(dict.fromkeys([*(r["name"] for r in c["risks"]), *c["taken_out"]])),
                          "still_in": bool(c["risks"]), "eal": sum(r["eal"] for r in c["risks"]),
                          "eal_without": sum(r["eal_without"] for r in c["risks"]),
                          "override": c["override"]} for c in unproven["controls"]],
            "unproven_total": unproven["total"],
            "unproven_if_they_work": work,
            "insurance": insurance, "previous": previous,
            "conditions": self._conditions(card, language),
            "fingerprint": card["scope"].get("fingerprint"), "audit_seq": card["scope"].get("audit_seq"),
            "version": card["scope"].get("version"),
        }

    @staticmethod
    def _conditions(card: Dict[str, Any], language: str) -> Dict[str, List[str]]:
        """The model card's conditions in the report's language (the texts are those of the desktop application)."""
        return ManagementReport._conditions_in(card["conditions"], language, card["inputs"].get("implausible") or [])

    @staticmethod
    def _conditions_in(conditions: Dict[str, List[str]], language: str, slips: Sequence[str] = ()) -> Dict[str, List[str]]:
        if language == "en":
            return conditions
        from ..gui.i18n import translated  # texts only: it needs no Qt

        def say(text: str) -> str:
            for x in slips:                  # each a sentence of its own inside the caution
                text = text.replace(x, translated(x, language))
            # 1,234,567 -> 1.234.567
            return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", ".", translated(text, language))
        return {k: [say(x) for x in texts] for k, texts in conditions.items()}

    @staticmethod
    def _above(unit_id: str, parent: Dict[str, Optional[str]]) -> List[str]:
        out: List[str] = []
        up = parent.get(unit_id)
        while up and up not in out:
            out.append(up)
            up = parent.get(up)
        return out

    def _failed_controls(self, values: Dict[str, Any], in_scope: Set[str]) -> List[Dict[str, Any]]:
        """
        The implemented controls whose latest test was not passed, and what the figures leave out: a failed test
        moves no estimate by itself. `missing` is the expected loss a year that comes on top when the control
        fails as often as its tests and findings suggest (None: its effect is not in the figures in kroner).
        """
        tests = self.latest_control_tests()
        rates = {r["id"]: r for r in self.control_failure_rates()}
        worth = {c["id"]: c["benefit"] for c in values.get("controls", [])}
        out = []
        for c in sorted(self.repo.list(Control), key=lambda c: c.name.lower()):
            t = tests.get(c.id)
            if t is None or t.status not in ("FAILED", "PARTIAL") or c.implementation_status != "IMPLEMENTED" \
                    or (c.risk_ids and not in_scope & set(c.risk_ids)):
                continue
            used, suggested = c.failure_rate or 0.0, rates[c.id]["failure_rate"]
            missing = worth[c.id] * max(suggested - used, 0.0) / (1.0 - used) if c.id in worth and used < 1 else None
            out.append({"id": c.id, "name": c.name, "tested": t.date[:10], "status": t.status, "used": used,
                        "suggested": suggested, "missing": missing})
        return out

    def _to_decide(self, f: Formatter, appetite: List[Dict[str, Any]], report: Dict[str, Any],
                   top: List[Dict[str, Any]], in_scope: Set[str], people: Dict[str, Person],
                   unproven: Sequence[Dict[str, Any]] = ()) -> List[Dict[str, Any]]:
        """What somebody has to decide or follow up on, with who is responsible and when it is due."""
        def who(person_id: Optional[str]) -> str:
            p = people.get(person_id or "")
            return p.name if p else ""
        today = date.today().isoformat()
        out: List[Dict[str, Any]] = []

        def add(key: str, name: str, owner: str = "", due: Optional[str] = None) -> None:
            out.append({"kind": key, "what": f.t(key), "name": name, "owner": owner, "due": due})
        owners = {a.name: who(a.owner_id) for a in self.repo.list(Appetite)}
        for a in appetite:
            if a["status"] in ("outside", "likely"):
                add(f"d_appetite_{a['status']}", a["name"], owners.get(a["name"], ""))
        goals = {o.id: o for o in self.repo.list(Objective)}
        for o in report.get("objectives") or []:
            if (o.get("tolerance") or {}).get("breached"):
                add("d_objective", o["name"], who(goals[o["id"]].owner_id) if o["id"] in goals else "")
        risks = {r.id: r for r in self.repo.list(Risk)}
        for row in self.acceptance_reviews():
            if row["risk_id"] in in_scope:
                key = f"d_acc_{row['problem']}"
                add(key if key in TEXT else "d_acc", row["risk"], who(risks[row["risk_id"]].owner_id), row["valid_until"])
        for k in self.kri_overview(months=0)["kris"]:
            if k["status"] == "red":
                add("d_kri", k["name"], who(k["owner_id"]))
            elif k["why"]:
                add("d_kri_none", k["name"], who(k["owner_id"]))
        for x in sorted(self.repo.list(Finding), key=lambda x: x.due_at or ""):
            if x.status in ("OPEN", "IN_PROGRESS") and x.due_at and x.due_at[:10] < today:
                add("d_finding", x.title, who(x.owner_id) or x.owner_name or "", x.due_at[:10])
        from ..gui.i18n import translated  # texts only: it needs no Qt
        for issue in self.third_party_findings():
            if issue["severity"] == "high":
                add("d_third", f"{issue['name']}: {translated(issue['finding'], f.language)}")
        for r in top[:5]:
            if not r["owner"]:
                add("d_owner", r["name"])
        for row in self.effects_left():
            add("d_left", row["name"])
        for row in unproven:
            if row["override"]:
                add("d_override", row["name"], due=row["override"]["expires"])
            else:
                add("d_still_in" if row["risks"] else "d_unassessed" if row["state"] == UNASSESSED else "d_unproven",
                    row["name"])
        for text in stale_sources(self):
            add("d_sync", text)
        return out

    def _changed_limits(self, f: Formatter, since: str, in_scope: Set[str]) -> Tuple[List[Dict[str, Any]], int]:
        """
        The appetites and tolerances changed since that day, by whom and from what, and how many risks had their
        estimates changed: who is measured can move what they are measured by, and the report must show it.
        """
        def limit(value: Any) -> str:
            if isinstance(value, list):
                return "; ".join(f"{f.money(p.get('loss'))}: {f.pct(p.get('probability'), 1)}" for p in value) or "–"
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return "–" if value is None else str(value)
            return f.pct(value, 1) if 0 < value <= 1 else f.money(value)
        fields = {Appetite.kind: ("points",), Objective.kind: ("tolerance_loss", "tolerance_probability")}
        out = []
        for cls in (Appetite, Objective):
            names = {x.id: str(getattr(x, "name", "")) for x in self.repo.list(cls)}
            for e in self.repo.list(AuditEntry, entity_type=cls.kind):
                if e.action != "UPDATE" or e.timestamp[:10] <= since or e.entity_id not in names:
                    continue
                for field in fields[cls.kind]:
                    if field in (e.changes or {}):
                        was, is_now = (e.changes or {})[field]
                        out.append({"name": names[e.entity_id], "on": e.timestamp[:10], "by": e.user_id,
                                    "was": limit(was), "now": limit(is_now)})
        moved = {e.entity_id for e in self.repo.list(AuditEntry, entity_type=Risk.kind)
                 if e.action == "UPDATE" and e.timestamp[:10] > since and e.entity_id in in_scope
                 and {"frequency", "impact", "residual_frequency", "residual_impact", "events", "method_inputs"}
                 & set(e.changes or {})}
        return out, len(moved)

    # -- Word -------------------------------------------------------------------------------------

    def management_report_docx(self, unit_id: Optional[str] = None, language: str = "en") -> bytes:
        d = self.management_report(unit_id, language)
        f = Formatter(language, d["currency"])
        doc = ooxml.Document(f"{f.t('title')} {d['scope']['name']}")
        doc.heading(f"{f.t('title')} {f.t('for', d['scope']['name'])}", 0)
        doc.paragraph(f.t("made", d["made"], d["version"], d["currency"]), italic=True, size=9, color="595959")
        doc.heading(f.t("summary"), 1)
        doc.bullets(d["summary"])
        doc.heading(f.t("decide"), 1)
        if d["decisions"]:
            doc.table([f.t("d_head").split("|")] + [[x["what"], x["name"], x["owner"] or f.t("no_owner"), x["due"] or "–"]
                                                    for x in d["decisions"]])
        else:
            doc.paragraph(f.t("d_none"))
        doc.heading(f.t("key"), 1)
        t = d["total"]
        b = d["bands"]
        doc.label_value([(f.t("k_expected"), f.band(t["mean"], b.get("mean"))),
                         (f.t("k_inherent"), f.rough(d["inherent"]["mean"])),
                         (f.t("k_p50"), f.band(t["p50"], b.get("p50"))),
                         (f.t("k_p80"), f.band(t["p80"], b.get("p80"))), (f.t("k_p90"), f.band(t["p90"], b.get("p90"))),
                         (f.t("k_any"), f.pct(t["prob_any_loss"])), (f.t("k_risks"), str(d["risk_count"]))])
        doc.heading(f.t("appetite"), 1)
        if d["appetite"]:
            head = f.t("a_head").split("|")
            rows: List[List[Any]] = [head]
            colors: List[Optional[str]] = [None]
            for a in d["appetite"]:
                for p in a["points"]:
                    rows.append([a["name"], f.money(p["loss"]), f.pct(p["tolerance"], 1), f.pct(p["actual"], 1),
                                 f.pct(p["with_uncertainty"], 1), self._verdict(f, a, p)])
                    colors.append(ooxml.RED if p["breached"] or a["status"] == "likely" else
                                  ooxml.GREEN if a["status"] == "within" else ooxml.AMBER)
            doc.table(rows, right=[1, 2, 3, 4], colors=colors)
        else:
            doc.paragraph(f.t("a_none"))
        if d["limits_changed"]:
            doc.heading(f.t("yardstick", d["since"]), 1)
            doc.table([f.t("y_head").split("|")] + [[x["name"], x["on"], x["by"], x["was"], x["now"]]
                                                    for x in d["limits_changed"]])
            doc.paragraph(f.t("y_note", d["estimates_changed"]), italic=True, size=9, color="595959")
        doc.heading(f.t("top"), 1)
        doc.table([f.t("t_head").split("|")] + [[r["name"], r["unit"], r["owner"] or f.t("no_owner"),
                                                  f.pct(r["chance"], 1), f.money(r["mean"]), f.rough(r["p90"])]
                                                 for r in d["top_risks"]], right=[3, 4, 5])
        if any(r["mean"] > 0 and not r["p90"] for r in d["top_risks"]):
            doc.paragraph(f.t("t_note"), italic=True, size=9, color="595959")
        if d["units"]:
            doc.heading(f.t("units"), 1)
            doc.table([f.t("u_head").split("|")] + [[u["name"], str(u["risks"]), f.money(u["mean"]), f.rough(u["p90"])]
                                                     for u in d["units"]], right=[1, 2, 3])
            doc.paragraph(f.t("u_note"), italic=True, size=9, color="595959")
        doc.heading(f.t("far"), 1)
        doc.label_value([(f.t("k_p99"), f.band(t["p99"], b.get("p99"))),
                         (f.t("k_tvar"), f.band(t["tvar99"], b.get("tvar99")))])
        doc.paragraph(f.t("far_note"), italic=True, size=9, color="595959")
        if d["tail"]:
            doc.heading(f.t("tail"), 1)
            doc.table([f.t("tl_head").split("|")] + [
                [x["name"], f.pct(x["share"]) + (f" ± {f.pct(x['margin'])}" if x["margin"] else ""), f.money(x["mean"])]
                for x in d["tail"]], right=[1, 2])
            if any(x["margin"] for x in d["tail"]):
                doc.paragraph(f.t("tl_note"), italic=True, size=9, color="595959")
        doc.heading(f.t("controls"), 1)
        if d["controls"]:
            doc.table([f.t("c_head").split("|")] + [[c["name"], self._status(f, c["status"]), f.money(c["benefit"]),
                                                     f.money(c["cost"]), f.money(c["net"]), f.pct(c["break_even"]),
                                                     f.often(c["needed"]), f.often(c["often"])]
                                                    for c in d["controls"]], right=[2, 3, 4, 5, 6, 7])
            doc.paragraph(f.t("c_note"), italic=True, size=9, color="595959")
        else:
            doc.paragraph(f.t("c_none"))
        if d["failed_controls"]:
            doc.heading(f.t("failed"), 1)
            doc.table([f.t("f_head").split("|")] + self._failed_rows(f, d), right=[2, 3, 4])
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
                       [f.t("k_expected"), f.money(p["mean"]), f.money(d["expected_now"]),
                        f.money(d["expected_now"] - p["mean"]) if abs(d["expected_now"] - p["mean"])
                        > NOISE * abs(p["mean"]) else "0"],
                       [f.t("k_p90"), f.money(p["p90"]), f.money(t["p90"]),
                        "–" if p["p90"] is None else f.money(t["p90"] - p["p90"])
                        if abs(t["p90"] - p["p90"]) > NOISE_TAIL * abs(p["p90"]) else "≈ 0"], *after], right=[1, 2, 3])
        if d["contradicted"]:
            doc.heading(f.t("contradicted"), 1)
            doc.table([f.t("cr_head").split("|")] + [[r["name"], f.money(r["estimate"]), f.money(r["implied"]),
                                                      r["reason"] or f.t("cr_no")] for r in d["contradicted"]],
                      right=[1, 2])
        if d["unproven"]:
            doc.heading(f.t("unproven"), 1)
            doc.table([f.t("un_head").split("|")] + self._unproven_rows(f, d), right=[3, 4])
            if d["unproven_if_they_work"]:
                doc.paragraph(self._work_note(f, d))
            if d["unproven_total"]:
                doc.paragraph(self._unproven_note(f, d), size=9, color="595959")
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
        if a["status"] == "likely":
            return f.t("likely", f.pct(a["share_breached"]))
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
        lines[1:1] = [f.t("source", s["name"], s["at"][:16].replace("T", " ")) if s["at"] else
                      f.t("source_never", s["name"]) for s in d["sources"]]
        return lines[:-1] + [f.t("m_range")] + lines[-1:] if d["bands"] else lines

    @staticmethod
    def _unproven_rows(f: Formatter, d: Dict[str, Any]) -> List[List[Any]]:
        from ..gui.i18n import translated  # texts only: it needs no Qt
        return [[c["name"], translated(STATE[c["state"]], f.language)
                 + (f" ({c['assessed_on']})" if c["assessed_on"] else ""),
                 ", ".join(c["risks"][:3]) + (" …" if len(c["risks"]) > 3 else ""),
                 f.money(c["eal"]) if c["still_in"] else "", f.money(c["eal_without"]) if c["still_in"] else "",
                 f.t("un_until", c["override"]["expires"], c["override"]["reason"]) if c["override"] else
                 f.t("un_still" if c["still_in"] else "un_zero")] for c in d["unproven"]]

    @staticmethod
    def _work_note(f: Formatter, d: Dict[str, Any]) -> str:
        from ..gui.i18n import translated
        work = d["unproven_if_they_work"]
        return f.t("un_work", ", ".join(f"{f.money(x['lower'])} ({translated(STATE[x['state']], f.language).lower()})"
                                        for x in work["by_state"]), f.money(work["lower"]))

    @staticmethod
    def _unproven_note(f: Formatter, d: Dict[str, Any]) -> str:
        t = d["unproven_total"]
        return f.t("un_note", *(f.money(t[k]) for k in ("eal", "eal_without", "p99", "p99_without")))

    @staticmethod
    def _failed_rows(f: Formatter, d: Dict[str, Any]) -> List[List[Any]]:
        return [[c["name"], c["tested"], f.pct(c["used"]), f.pct(c["suggested"]), f.money(c["missing"])]
                for c in d["failed_controls"]]

    # -- PowerPoint -------------------------------------------------------------------------------

    def management_report_pptx(self, unit_id: Optional[str] = None, language: str = "en") -> bytes:
        d = self.management_report(unit_id, language)
        f = Formatter(language, d["currency"])
        deck = ooxml.Presentation(f"{f.t('title')} {d['scope']['name']}",
                                  footer=f"{f.t('title')} · {d['scope']['name']} · {d['made']}")
        s = deck.slide(f"{f.t('title')} {f.t('for', d['scope']['name'])}")
        s.text(0.5, 1.4, 12.3, 0.5, [f.t("made", d["made"], d["version"], d["currency"])], size=12, color="595959")
        s.text(0.5, 2.1, 12.3, 4.6, ["• " + line for line in d["summary"]], size=18)
        s = deck.slide(f.t("decide"))
        if d["decisions"]:
            s.table(0.5, 1.5, [4.6, 4.2, 2.1, 1.4], [f.t("d_head").split("|")] + [
                [x["what"], x["name"][:60], x["owner"] or f.t("no_owner"), x["due"] or "–"] for x in d["decisions"][:12]])
        else:
            s.text(0.5, 1.6, 12.3, 1, [f.t("d_none")], size=16)
        s = deck.slide(f.t("key"))
        t = d["total"]
        tiles = [("mean", f.t("k_expected"), ooxml.ACCENT), ("p50", f.t("k_p50"), ooxml.GREEN),
                 ("p80", f.t("k_p80"), "2E75B6"), ("p90", f.t("k_p90"), ooxml.AMBER)]
        for i, (key, label, color) in enumerate(tiles):
            x = 0.5 + i * 3.1
            s.box(x, 1.6, 2.9, 1.5, color, f.short(t[key]), size=26)
            band = d["bands"].get(key)
            lines = [label] + ([f"90%: {f.short(band['low'])} – {f.short(band['high'])}"] if band else [])
            s.text(x, 3.2, 2.9, 0.9, lines, size=13, align="ctr")
        s.text(0.5, 4.3, 12.3, 2.4, [
            f"{f.t('k_inherent')}: {f.money(d['inherent']['mean'])}",
            f"{f.t('k_any')}: {f.pct(t['prob_any_loss'])}   ·   {f.t('k_risks')}: {d['risk_count']}",
            f"{f.t('far')}: {f.t('k_p99')} {f.rough(t['p99'])}"], size=16)
        s = deck.slide(f.t("appetite"))
        if d["appetite"]:
            rows: List[List[Any]] = [f.t("a_head").split("|")]
            for a in d["appetite"]:
                for p in a["points"]:
                    rows.append([a["name"], f.money(p["loss"]), f.pct(p["tolerance"], 1), f.pct(p["actual"], 1),
                                 f.pct(p["with_uncertainty"], 1), self._verdict(f, a, p)])
            s.table(0.5, 1.5, [3.2, 2.0, 1.6, 1.7, 1.7, 2.1], rows[:14], right=[1, 2, 3, 4])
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
                [u["name"], str(u["risks"]), f.money(u["mean"]), f.rough(u["p90"])] for u in d["units"][:12]],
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
            s.table(0.5, 1.5, [3.0, 1.3, 1.5, 1.5, 1.5, 0.9, 1.4, 1.2], [f.t("c_head").split("|")] + [
                [c["name"], self._status(f, c["status"]), f.money(c["benefit"]), f.money(c["cost"]), f.money(c["net"]),
                 f.pct(c["break_even"]), f.often(c["needed"]), f.often(c["often"])] for c in d["controls"]],
                right=[2, 3, 4, 5, 6, 7])
            s.text(0.5, 6.2, 12.3, 0.6, [f.t("c_note")], size=11, color="595959")
        else:
            s.text(0.5, 1.6, 12.3, 1, [f.t("c_none")], size=16)
        if d["failed_controls"]:
            s = deck.slide(f.t("failed"))
            s.table(0.5, 1.5, [4.3, 1.8, 1.9, 1.9, 2.4], [f.t("f_head").split("|")] + self._failed_rows(f, d)[:12],
                    right=[2, 3, 4])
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
        if d["unproven"]:
            s = deck.slide(f.t("unproven"))
            s.table(0.5, 1.5, [2.8, 2.1, 2.5, 1.5, 1.5, 1.9], [f.t("un_head").split("|")] + [
                [str(x)[:60] for x in row] for row in self._unproven_rows(f, d)[:10]], right=[3, 4])
            if d["unproven_if_they_work"]:
                s.text(0.5, 6.0, 12.3, 0.5, [self._work_note(f, d)], size=12)
            if d["unproven_total"]:
                s.text(0.5, 6.5, 12.3, 0.8, [self._unproven_note(f, d)], size=10, color="595959")
        s = deck.slide(f.t("conditions"))
        lines = []
        if d["conditions"].get("fit_for"):
            lines += [f.t("fit")] + ["• " + x for x in d["conditions"]["fit_for"]]
        if d["conditions"].get("cautions"):
            lines += [f.t("cautions")] + ["• " + x for x in d["conditions"]["cautions"]]
        s.text(0.5, 1.4, 12.3, 3.9, lines, size=14)
        s.text(0.5, 5.4, 12.3, 1.5, self._method_lines(f, d), size=10, color="595959")
        return deck.save()
