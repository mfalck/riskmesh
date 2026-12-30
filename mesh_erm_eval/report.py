"""
The run as Markdown, JSON and CSV. Amounts in the text have two significant digits, since the estimates bear no more;
the JSON has every digit, for whoever recalculates. What needs a person comes before any figure.
"""

import html
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from coremesh.export import csv_text

from .contracts import EXERCISE, Dataset, plain

BASIS = {"freshness": "Freshness", "coverage": "Losses reported", "carve_outs": "Left out of declarations", "spread": "Experts' spread"}
NEAR = 1e-12


def money(x: Optional[float]) -> str:
    if x is None:
        return "-"
    if abs(x) < NEAR:
        return "0"
    digits = 1 - math.floor(math.log10(abs(x)))
    return f"{round(x, digits):,.0f}" if abs(x) >= 10 else f"{x:.2g}"


def figure(x: Optional[float]) -> str:
    return "-" if x is None else f"{x:.2g}" if abs(x) < 100 else f"{x:,.0f}"


def cell(x: Any) -> str:
    """Text from a sheet is text here too, not Markdown, HTML or a new column."""
    text = " ".join(html.escape(str("-" if x is None else x), quote=False).split())
    return re.sub(r"([\\`*_\[\]|#])", r"\\\1", text)


def table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> List[str]:
    return ["| " + " | ".join(head) + " |", "|" + " --- |" * len(head),
            *("| " + " | ".join(cell(c) for c in r) + " |" for r in rows), ""]


def markdown(data: Dataset, evaluation: Dict[str, Any], simulation: Optional[Dict[str, Any]], trail_hash: str) -> str:
    s = data.scope
    out = [f"# ERM evaluation: {cell(data.settings.get('unit') or s.scope)}", ""]
    out += ["> **Invented data, for practice.** No figure here is about a real organisation." if s.kind == EXERCISE else
            "> **Customer data: confidential.**", "",
            f"Tenant {cell(s.tenant_id)}, scope {cell(s.scope)}, as of {data.as_of}, amounts in {data.currency}.", ""]
    flags = evaluation["flags"]
    waiting = [f for f in flags if f["needs_review"]]
    out += ["## A person must look at", ""]
    if waiting:
        out += table(["Risk", "Why", "Facts"], [[f["subject"], f["what"] + (f" (override refused: {f['override']['refused']})"
                                                                           if f["override"] else ""),
                                                 "; ".join(f["facts"])] for f in waiting])
    else:
        out += ["Nothing is waiting." if evaluation["consensus"]["risks"] else "No risk has been rated.", ""]
    answered = [f for f in flags if not f["needs_review"]]
    if answered:
        out += ["Answered by a person:", ""]
        out += table(["Risk", "Rule", "Reason", "Approved by", "Until"],
                     [[f["subject"], f["rule"], f["override"]["reason"], f["override"]["approved_by"],
                       f["override"]["valid_until"]] for f in answered])

    if evaluation["unused_overrides"]:
        out += ["Overrides that answer nothing:", "", *(f"- {cell(x)}" for x in evaluation["unused_overrides"]), ""]

    out += ["## What was read", ""]
    out += table(["File", "Sheet", "Read as", "Rows", "Accepted", "Quarantine", "Columns not used"],
                 [[x.file, x.sheet, x.kind or "-", x.read, x.accepted, x.quarantined, ", ".join(x.unused) or "-"] for x in data.sheets])
    if data.quarantine:
        out += [f"The {len({(q.file, q.sheet, q.row) for q in data.quarantine})} rows in quarantine are in no figure. "
                "Each is in `quarantine.csv` with the reason.", ""]
    if simulation:
        out += _simulated(data, simulation)
    out += _experts(evaluation["consensus"])
    out += _history(evaluation["history"], data.currency)
    out += _graph(evaluation["graph"])
    out += ["## To do it again", "", f"- Snapshot: `{evaluation['input_snapshot_hash']}`"]
    if simulation:
        out += [f"- Run: `{simulation['run_hash']}`, seed {simulation['seed']}, {simulation['settings']['years']:,} years",
                f"- Model: {simulation['model_version']}"]
    out += [f"- Last line of the trail: `{trail_hash}`", ""]
    return "\n".join(out)


def _simulated(data: Dataset, sim: Dict[str, Any]) -> List[str]:
    t, e = sim["total"], sim["total"]["std_errors"]
    out = ["## The year's losses", ""]
    if sim["provisional"]:
        why = [f"{sim['waiting']} flags are unanswered"] * bool(sim["waiting"]) + [f"{len(sim['left_out'])} risks are left out"] * bool(sim["left_out"])
        out += [f"**Provisional:** {' and '.join(why)}.", ""]

    def row(name: str, k: str) -> List[Any]:
        return [name, money(t[k]), "± " + money(2 * e[k]) if e.get(k) is not None else "-"]
    out += table(["", data.currency, "From the simulation"],
                 [row("Average year", "mean"), ["Middle half of the years", f"{money(t['p25'])} to {money(t['p75'])}", "-"],
                  row("One year in 10 is worse than", "p90"), row("One year in 100 is worse than (VaR 99%)", "p99"),
                  row("Average of the worst 1% (CVaR 99%)", "cvar99"), ["Lowest and highest simulated", f"{money(t['min'])} to {money(t['max'])}", "-"]])
    out += ["± is only how exact the simulation is. How uncertain the estimates are is seen here:", ""]
    x = sim["sensitivity"]
    rows: List[Tuple[str, Any]] = [
            ("As combined", t), ("The lowest expert is right throughout", x["lowest"]["figures"]),
            ("The highest expert is right throughout", x["highest"]["figures"])]
    if x["stress"]["figures"]:
        rows.append(("The risks go wrong together", x["stress"]["figures"]))
    out += table(["", "Average year", "VaR 99%", "CVaR 99%"],
                 [[name, *(money(f[k]) for k in ("mean", "p99", "cvar99"))] for name, f in rows if f])
    if x["stress"]["figures"]:
        out += [f"Going wrong together assumes: {cell(x['stress']['assumes'])}.", ""]
    exact = (sim["exact"] or {}).get("figures")
    if exact:
        out += [f"Checked without simulation (FFT, independent risks): VaR 99% {money(exact['p99'])}, CVaR 99% {money(exact['cvar99'])}.", ""]
    out += table(["Risk", "Name", "Average year", "P90", "VaR 99%", "CVaR 99%"],
                 [[r["risk"], r["name"], *(money(r[k]) for k in ("mean", "p90", "p99", "cvar99"))] for r in sim["risks"]])
    if sim["left_out"]:
        out += ["Left out:", "", *(f"- {cell(r['risk'])}: {cell(r['why'])}" for r in sim["left_out"]), ""]
    return out


def _experts(c: Dict[str, Any]) -> List[str]:
    if not c["risks"]:
        return []
    out = ["## The experts", ""]
    rows = []
    for r in c["risks"]:
        for m, x in r["measures"].items():
            d, v = x["disagreement"], x["combined"]
            rows.append([r["risk"], m, len(x["experts"]), f"{figure(v['low'])} / {figure(v['likely'])} / {figure(v['high'])}",
                         f"{figure(d['min'])} to {figure(d['max'])}", x["method"]])
    out += table(["Risk", "Measure", "Experts", "Combined low / middle / high", "Their middle values", "Combined by"], rows)
    agree = [[m, a["experts"], a["risks"], figure(a["krippendorff_alpha"]), figure(a["kendall_w"] and a["kendall_w"]["w"])]
             for m, a in c["agreement"].items()]
    out += table(["Measure", "Experts", "Risks", "Krippendorff's alpha", "Kendall's W"], agree)
    if c["method"] == "calibrated" and c["weights"]["why"]:
        out += [f"Equal weights are used: {cell(c['weights']['why'])}.", ""]
    out += ["What each estimate rests on. The parts are not added up: a good one does not make up for a weak one.", ""]
    out += table(["Risk", *BASIS.values(), "Look first at"],
                 [[r["risk"], *(f"{r['basis'][k]['state']}: {r['basis'][k]['fact']}" for k in BASIS),
                   ", ".join(BASIS[k] for k in r["basis"]["weakest"]) or "-"] for r in c["risks"]])
    return out


def _history(h: Dict[str, Any], currency: str) -> List[str]:
    if not h["units"]:
        return []
    out = ["## Losses of the past", ""]
    out += table(["Unit", "Losses", "Median", "MAD", "Q1 to Q3", "Trimmed mean", "Mean", "Largest", "A year", "Months covered"],
                 [[u, x["n"], *(money(x.get(k)) for k in ("median", "mad")), f"{money(x.get('q1'))} to {money(x.get('q3'))}",
                   *(money(x.get(k)) for k in ("trimmed_mean", "mean", "max")), figure(x["losses_a_year"]), x["coverage_flag"]]
                  for u, x in h["units"].items()])
    if h["in_quarantine"]:
        out.append(f"- {h['in_quarantine']} rows with losses are in quarantine, so the losses a year are probably too low.")
    for u, x in h["units"].items():
        for f in x["far_out"]:
            out.append(f"- {cell(u)}: {money(f['amount'])} on {f['occurred_on']} is far above the others. It is kept in every figure.")
        for g in x["possible_duplicates"]:
            out.append(f"- {cell(u)}: perhaps the same loss {len(g)} times ({cell(g[0]['file'])}, rows {', '.join(str(r['row']) for r in g)}). All count.")
        for c in x["changes"]["losses_a_month"]:
            out.append(f"- {cell(u)}: losses a month changed about {c['month']} ({c['earliest']} to {c['latest']}), from {figure(c['before'])} to {figure(c['after'])}.")
        for c in x["changes"]["typical_loss"]:
            out.append(f"- {cell(u)}: a typical loss changed about {c['date']} ({c['earliest']} to {c['latest']}), from {money(c['before'])} to {money(c['after'])}.")
        if x["gaps"]:
            out.append(f"- {cell(u)}: {len(x['gaps'])} months are not covered ({x['gaps'][0]} to {x['gaps'][-1]}), and are not counted as months without losses.")
    return [*out, ""]


def _graph(g: Dict[str, Any]) -> List[str]:
    if not g["links"]:
        return []
    out = ["## What depends on what", ""]
    out += table(["What", "Alone enough to touch it", "Two or three together"],
                 [[p["target"], ", ".join(p["single"]) or "-", "; ".join(" and ".join(s) for s in p["together"][:10]) or "-"]
                  for p in g["single_points"]])
    if any(p["searched_up_to"] < 3 for p in g["single_points"]):
        out += ["For the largest networks only sets of one or two were looked for.", ""]
    if g["cascade"]:
        c = g["cascade"]
        out += table(["Failed or not proven today", "Why"], [[t["name"], "; ".join(t["why"])] for t in g["triggers"]])
        out += ["If every link passes it on, it reaches: " + (", ".join(cell(x["name"]) for x in c["furthest"]) or "nothing") + ".", ""]
        if c["chances"]:
            out += ["With the chances stated on the links (a judgement, not a measurement):", ""]
            out += table(["What", "Touched in"], [[n, f"{p:.0%} of the trials"] for n, p in sorted(c["chances"].items(), key=lambda x: -x[1])])
        elif c["links_without_a_chance"]:
            out += [f"How likely that is cannot be said: {len(c['links_without_a_chance'])} links have no chance stated.", ""]
    return out + [f"- {cell(n)}" for n in g["notes"]] + [""] * bool(g["notes"])


def tables(data: Dataset, evaluation: Dict[str, Any], simulation: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The CSV files, safe to open in a spreadsheet."""
    out = {"quarantine.csv": csv_text([vars(q) for q in data.quarantine], ("file", "sheet", "row", "column", "raw_value", "reason")),
           "flags.csv": csv_text([{**f, "facts": "; ".join(f["facts"]), **{f"override_{k}": v for k, v in (f["override"] or {}).items()}}
                                  for f in plain(evaluation["flags"])],
                                 ("rule", "subject", "what", "facts", "needs_review", "override_reason", "override_approved_by",
                                  "override_valid_until", "override_refused"))}
    if simulation:
        out["risks.csv"] = csv_text(simulation["risks"], ("risk", "name", "unit", "mean", "p5", "p25", "p50", "p75", "p90", "p95",
                                                          "p99", "cvar95", "cvar99", "min", "max", "prob_any_loss"))
    return out
