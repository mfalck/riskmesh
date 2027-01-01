"""
The model card: one page that says what a set of figures is, what it rests on, how far it has been
checked, and what it may and may not be used for.

The service gathers the facts (services/model_card.py); this module turns them into
conditions of use and into Markdown. The conditions follow from the facts by fixed rules, so the same
data always gives the same card, and a reader can see why each condition is there.
"""

from typing import Any, Dict, List, Optional

JUDGEMENT_HEAVY = 0.5      # above this share of the expected loss from judgement, the amounts are orders of magnitude
OLD_ESTIMATE_DAYS = 365    # an estimate not changed for longer than this is old
UNDECIDED = (0.05, 0.95)   # an appetite breached in between these shares of the draws cannot be decided

# The assumptions and limits that hold for every card, in short (docs/MODEL.md §10 and §11 in full)
LIMITATIONS = (
    "The figures are for one year with today's estimates; nothing is discounted.",
    "Only the risks in the register are counted; a risk that is not there adds nothing.",
    "Within a risk, events happen independently and their losses are independent of each other.",
    "The tail beyond the estimated points is that of the chosen distribution; P99 and TVaR depend on it.",
    "Risks are independent unless a driver, an outage or a correlation joins them; with the Gaussian copula "
    "(the default) a correlation has no tail dependence.",
    "Controls act as multipliers and fail independently of the events, and of each other unless a shared weakness is "
    "stated for them.",
    "Consequences that are not money are shown apart and never added to the amounts.",
)


def _pct(x: float) -> str:
    return f"{x:.0%}"


def conditions(facts: Dict[str, Any]) -> Dict[str, List[str]]:
    """
    From the facts of a card: what the figures are fit for (`fit_for`) and the conditions and cautions
    for using them (`cautions`), each with the reason in the sentence.
    """
    fit: List[str] = ["Ranking the risks and seeing which ones carry the total: the order depends far less on "
                      "the precision of the estimates than the amounts do."]
    cautions: List[str] = []
    inputs = facts["inputs"]
    judgement = inputs["share_of_expected_loss"].get("judgement", 0.0)
    if judgement > JUDGEMENT_HEAVY:
        cautions.append(f"{_pct(judgement)} of the expected loss rests on judgement (or on estimates without a "
                        "source): use the amounts as orders of magnitude, not to price insurance or set capital, "
                        "until the largest estimates rest on data or structured expert judgement.")
        fit.append("Comparing controls and decisions with each other (the same estimates on both sides).")
    else:
        fit.append("Comparing controls and decisions, and the expected loss and P80 as figures for planning "
                   "and budgets.")
    if inputs["old"]:
        cautions.append(f"{inputs['old']} of {inputs['risks']} risks have estimates not changed for more than a "
                        "year: review them before the figures are used for a decision.")
    if inputs.get("implausible"):
        cautions.append("Some estimates look like a slip; check them first: " + " ".join(inputs["implausible"][:5]))
    if inputs.get("without_owner"):
        cautions.append(f"{inputs['without_owner']} of {inputs['risks']} risks have no owner: nobody answers for "
                        "their estimates.")
    if "governance" in facts and not facts["governance"].get("validator"):
        cautions.append("No independent validation of the model for this use is recorded ([model] validator).")

    method = facts["method"]
    if method["dependence"] and not method["dependence_included"]:
        cautions.append(f"The dependence between risks is left out of these figures ({method['dependence']}): "
                        "the tail of the total (P99, TVaR) is too light. Use the full calculation for the tail.")
    copula = method.get("copula") or {}
    if (copula.get("applies") and method["dependence_included"]
            and (copula.get("copula", "gaussian") != "gaussian" or copula.get("tail_stress"))):
        cautions.append(f"The correlations are joined by a {copula['name']}: the tail of the total is heavier "
                        "than with the Gaussian copula, by assumption rather than from data.")
        reach = copula.get("reach")
        if reach and reach["risks"] < reach["of"]:
            cautions.append(f"That reaches only the {reach['risks']} of {reach['of']} risks that have a correlation "
                            f"({_pct(reach['share_of_expected_loss'])} of the expected loss); the others stay "
                            "independent also in the worst years, however strong the stress.")

    if facts.get("common_failures"):
        cautions.append(f"{facts['common_failures']} group(s) of controls fail together in some years, on every risk they act "
                        "on; the chance per year is a judgement.")
    if facts.get("shared_weaknesses"):
        cautions.append(f"{facts['shared_weaknesses']} shared weakness(es) between controls are in the figures after "
                        "controls. To what degree the controls fail together is a judgement: compare with independent "
                        "controls before a decision that hangs on it.")

    outcomes = facts["outcomes"]
    last = outcomes.get("last_check")
    if last is None:
        cautions.append("The figures have not yet been checked against what happened (no forecast check with a "
                        "complete test year): the tail figures are unchecked.")
    else:
        verdicts = [v for v in (last.get("frequency"), last.get("p90"), last.get("p99")) if v]
        if any(v != "as_expected" for v in verdicts):
            cautions.append(f"The forecast of {last['period']} did not hold in its test year ("
                            f"{last['summary']}): find out why before relying on the figures.")
        else:
            fit.append(f"Figures that have held against outcomes once: the forecast of {last['period']} was as "
                       f"expected in its test year ({last['summary']}).")
        if last.get("weak"):
            cautions.append("The forecast check had few expected incidents, so it can only find large errors.")

    checks = facts.get("checks") or {}
    bounds = checks.get("bounds")
    if bounds and bounds.get("position") is not None and method["dependence"]:
        cautions.append(f"The P99 with the dependence modelled lies {_pct(bounds['position'])} of the way from "
                        "independent risks to risks that are all bad together: the modelled dependence matters "
                        f"{'much' if bounds['position'] > 0.25 else 'little'} for the tail.")
    if bounds and bounds.get("steady") is False:
        cautions.append("The simulation's tail figures move between seeds by more than 5%: use more trials.")
    ranges = checks.get("uncertainty")
    if ranges:
        p99 = ranges["figures"]["p99"]
        cautions.append(f"From the uncertainty of the estimates alone, the P99 lies between {p99['p5']:,.0f} and "
                        f"{p99['p95']:,.0f} (90%); quote it as a range. It is rather too narrow: only the size of "
                        "each estimate is taken as uncertain, not the shape of its tail or the dependence between risks, "
                        "and the risks are added up as independent.")
        for a in ranges["appetite"]:
            if UNDECIDED[0] <= a["share_breached"] <= UNDECIDED[1]:
                cautions.append(f"Whether '{a['name']}' is kept cannot be decided with these estimates (breached "
                                f"in {_pct(a['share_breached'])} of the draws): narrow the estimates that matter "
                                "most first.")
    else:
        cautions.append("The amounts are single figures from uncertain estimates; how wide they are is not worked out "
                        "here (the model card with checks does it).")
    if facts.get("non_monetary"):
        cautions.append(f"{facts['non_monetary']} risks also have consequences that are not money; they are not "
                        "in the amounts and must be read beside them.")
    run = facts.get("run")
    if run and run.get("stale"):
        cautions.append(f"The data has changed since run #{run['number']}: this card describes the data as it is "
                        "now, while the run's report is what was reported then.")
    return {"fit_for": fit, "cautions": cautions}


def _source_line(name: str, n: int, share: Optional[float]) -> str:
    return f"| {name} | {n} | {'' if share is None else _pct(share)} |"


def markdown(card: Dict[str, Any]) -> str:
    """The card as a Markdown document."""
    s, m, i, o = card["scope"], card["method"], card["inputs"], card["outcomes"]
    lines = [f"# Model card: {s['unit']}", "",
             f"Made {s['made']} with RiskMesh {s['version']}. Amounts in {s['currency']}, after controls, "
             "for one year.", ""]
    run = card.get("run")
    if run:
        lines += [f"For analysis run #{run['number']}" + (f" '{run['label']}'" if run.get("label") else "")
                  + f" of {run['created_at'][:10]}" + (" (the data has changed since)." if run["stale"] else "."), ""]
    lines += ["## What the figures are", "", f"- {s['risks']} risks in {s['units']} units.",
              f"- Engine: {m.get('engine_name', m['engine'])}. {m['description']}"]
    if m["dependence"]:
        lines.append(f"- Dependence: {m['dependence']} ("
                     + ("included" if m["dependence_included"] else "left out") + ").")
    copula = m.get("copula") or {}
    if copula.get("applies"):
        lines.append(f"- Copula of the correlations: {copula['name']}.")
    lines += ["", "## What they rest on", "", "| Source of the estimates | Risks | Share of expected loss |",
              "|---|---:|---:|"]
    for key, name in (("data", "Data"), ("elicitation", "Structured expert judgement"), ("judgement", "Judgement"),
                      ("none", "Not given (counted as judgement)")):
        if i["by_source"].get(key):
            lines.append(_source_line(name, i["by_source"][key], i["share_by_source"].get(key)))
    lines += ["", f"- Risks with observed events or benchmarks as evidence: {i.get('with_evidence', 0)}; of them, "
              f"calibration narrows the frequency of {i['calibrated']} beyond what the source of the estimate "
              "says.",
              "- Assessment methods: " + ", ".join(f"{k} ({v})" for k, v in sorted(i["methods"].items())) + ".",
              f"- Estimates not changed for more than a year: {i['old']}.", "",
              "## How far they are checked", ""]
    last = o.get("last_check")
    lines.append(f"- Closed periods: {o['closed_periods']}. " + (
        f"Last forecast check: {last['period']}, {last['summary']}." if last else
        "No forecast check with a complete test year yet."))
    lines.append("- RiskMesh's own tests hold the engines against known answers (docs/MODEL.md §12). They are run by "
                 "its developers, not by this installation, and are not an independent validation.")
    lines.append(f"- In this installation the two engines were held against each other at {o['closed_periods']} "
                 "closed periods; a closing is refused when they disagree.")
    if "governance" in card:
        g = card["governance"]
        lines += [f"- Model owner: {g.get('owner') or 'not recorded'}.",
                  f"- Independent validation: {g.get('validator') or 'not recorded'}"
                  + (f", {g['validated_on']}" if g.get("validated_on") else "") + "."]
    for name, sync in (card.get("sources") or {}).items():
        lines.append(f"- From {name}, last fetched {sync['at'][:16].replace('T', ' ')} UTC by {sync['by']}.")
    for line in card.get("check_lines", []):
        lines.append(f"- {line}")
    lines += ["", "## Fit for", ""] + [f"- {x}" for x in card["conditions"]["fit_for"]]
    lines += ["", "## Conditions and cautions", ""] + [f"- {x}" for x in card["conditions"]["cautions"] or
                                                       ["None beyond the limits below."]]
    lines += ["", "## Limits that always hold", ""] + [f"- {x}" for x in LIMITATIONS]
    lines += ["", "## To reproduce", "", f"- Data fingerprint: `{s['fingerprint']}`",
              f"- Audit log at entry {s['audit_seq']} (`{s['audit_hash'][:16]}`)", ""]
    return "\n".join(lines)
