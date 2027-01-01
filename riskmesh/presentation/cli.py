"""
Command line interface (local presentation tier).

  py -m riskmesh demo [--dataset NAME]    load an example organisation (demo data, in its own workspace)
  py -m riskmesh tour                     what to look at in the demo data
  py -m riskmesh tree                     show the organisation
  py -m riskmesh risks                    list risks with expected annual loss
  py -m riskmesh simulate [--compare]     Monte Carlo report
  py -m riskmesh export FILE / import FILE
  py -m riskmesh serve [--port 8000]      start the REST API
  py -m riskmesh sandbox create TITLE     a temporary analysis; work in it with -w <workspace>~<sandbox>

The backend is chosen with RISKMESH_BACKEND or --backend (json, sql, neo4j).
"""

import argparse
import getpass
import hashlib
import json
import logging
import os
import sys
import zipfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from coremesh.urls import without_password

from .. import bootstrap
from ..bootstrap import make_service
from ..config import FILE_NAME, load_settings, user_config_dir, write_template
from ..domain import backtest, closing, files, heatmap, insurance, jsonfile, kri, reference, risk_model
from ..domain.decisions import how_often
from ..domain.errors import AuthenticationError, DomainError, NotFoundError, ValidationError
from ..domain.models import AnalysisRun
from ..services import RiskService
from ..services.closing import describe_uncertain
from ..services.datasets import dataset_names
from ..services.datasets import seed as seed_dataset
from ..services.dependencies import ITEM_KINDS

Z90 = 1.645   # a 90% interval is this many standard errors either side


CURRENCY = ""  # the workspace's currency (ISO 4217), shown after every amount; set when the service opens


def money(value: float) -> str:
    return f"{value:>14,.0f}" + (f" {CURRENCY}" if CURRENCY else "")


def _acceptances(args, svc: RiskService) -> int:
    """riskmesh acceptances list | add | withdraw."""
    if args.acceptances_command == "list":
        rows = svc.list_acceptances()
        for a in rows:
            who = a["accepted_by"] + (f" ({a['customer']})" if a["customer"] else "")
            print(f"{a['risk']}  [{a['status'].replace('_', ' ').lower()}]  {a['party'].lower()}: {who}, {a['accepted_on']}"
                  + (f", until {a['valid_until']}" if a["valid_until"] else ""))
            if a["accepted_loss"] is not None:
                print(f"  expected loss a year: {money(a['accepted_loss']).strip()} then, "
                      f"{money(a['loss_now'] or 0).strip()} now")
            if a["accepted_tail"] is not None and a["tail_now"] is not None:
                print(f"  in the worst 1% of years: {money(a['accepted_tail']).strip()} then, "
                      f"{money(a['tail_now']).strip()} now")
            if a["recorded_on"] and a["recorded_on"] != a["accepted_on"]:
                print(f"  recorded {a['recorded_on']}")
            print(f"  {a['justification']}")
            print(f"  id: {a['id']}")
        if not rows:
            print("No acceptances.")
        for r in svc.acceptance_reviews():
            if r["problem"] == "NOT_ACCEPTED":
                print(f"{r['risk']}: the treatment is to accept it, but nobody has.")
        return 0
    if args.acceptances_command == "withdraw":
        with svc.context(reason=args.reason):
            gone = svc.update_acceptance(args.id, withdrawn_on=args.on or date.today().isoformat())
        print(f"Withdrawn from {gone.withdrawn_on}")
        return 0
    risk = _find(svc.list_risks(), args.risk)
    if risk is None:
        print(f"Error: no risk called {args.risk!r}", file=sys.stderr)
        return 1
    fields = {k: v for k in ("accepted_by", "party", "accepted_on", "valid_until", "scope", "reference")
              if (v := getattr(args, k)) is not None}
    if args.customer:
        customer = _find(svc.list_customers(), args.customer)
        if customer is None:
            print(f"Error: no customer called {args.customer!r}", file=sys.stderr)
            return 1
        fields["customer_id"] = customer.id
    made = svc.create_acceptance(risk.id, args.justification, **fields)
    print(f"{risk.name}: accepted by {made.accepted_by}, expected loss a year {money(made.accepted_loss or 0).strip()}")
    return 0


DECISION_LOOK = {
    "DECIDE_AGAIN": "to be decided again", "SIGNAL_RED": "a signal has turned red",
    "LOSS_HIGHER": "the expected loss has risen", "TAIL_HIGHER": "the worst 1% of years have become worse",
    "REVIEW_DUE": "to be looked at since", "OVERDUE": "to be decided by"}


def _print_decision(d: Dict[str, Any], full: bool) -> None:
    print(f"{d['name']}  [{d['status'].replace('_', ' ').lower()}]" + (f"  {d['owner']}" if d["owner"] else ""))
    if d["chosen"]:
        print(f"  chosen: {d['chosen']}, by {d['decided_by']} on {d['decided_on']}; look again on {d['review_on']}")
    for x in d["look"]:
        where = f": {x['item']}" if x["item"] else ""
        figures = (f", {money(x['then']).strip()} then, {money(x['now']).strip()} now" if x["code"].endswith("HIGHER")
                   else f" {x['then']}" if not x["item"] else "")
        print(f"  ! {DECISION_LOOK[x['code']]}{where}{figures}")
    if full:
        for o in d["options"]:
            print(f"  option: {o['name']}" + (f", {money(o['cost']).strip()} a year" if o["cost"] is not None else "")
                  + (f" - {o['note']}" if o["note"] else ""))
        for label, text in (("why", d["reason"]), ("could go wrong", d["premortem"]), ("written down", d["reference"]),
                            ("replaces", d["replaces"]), ("replaced by", d["replaced_by"])):
            if text:
                print(f"  {label}: {text}")
        for a in d["assumptions"]:
            print(f"  assumes: {a}")
        for kind, names in d["about"].items():
            if names:
                print(f"  {kind[:-4].replace('kri', 'KRI')}s: {', '.join(names)}")
        for r in d["reviews"]:
            print(f"  {r['on']} {r['by']}: {r['outcome'].replace('_', ' ').lower()}. {r['note']}")
    print(f"  id: {d['id']}")


def _decision_log(args, svc: RiskService) -> int:
    """riskmesh decision-log list | show | add | decide | review | withdraw."""
    command = args.log_command
    if command == "list":
        rows = svc.decision_reviews() if args.look else svc.list_decisions()
        for d in rows:
            _print_decision(d, False)
        if not rows:
            print("Nothing to look at." if args.look else "No decisions.")
        return 0

    def person(name: Optional[str], key: str) -> Dict[str, Any]:
        found = _find(svc.list_persons(), name) if name else None
        return {f"{key}_id": found.id} if found else {key: name} if name else {}
    if command == "add":
        fields: Dict[str, Any] = {k: v for k in ("description", "due_on", "premortem", "reference")
                                  if (v := getattr(args, k)) is not None}
        for key, items, names in (("risk_ids", svc.list_risks, args.risk), ("control_ids", svc.list_controls, args.control),
                                  ("supplier_ids", svc.list_suppliers, args.supplier),
                                  ("objective_ids", svc.list_objectives, args.objective),
                                  ("kri_ids", svc.list_kris, args.kri),
                                  ("owner_id", svc.list_persons, [args.owner] if args.owner else [])):
            for name in names:
                hit = _find(items(), name)
                if hit is None:
                    print(f"Error: nothing called {name!r} for --{key.split('_')[0]}", file=sys.stderr)
                    return 1
                if key == "owner_id":
                    fields[key] = hit.id
                else:
                    fields.setdefault(key, []).append(hit.id)
        options = []
        for text in args.option:
            name, _, cost = text.rpartition("=")
            try:
                options.append({"name": name, "cost": float(cost)} if name else {"name": text})
            except ValueError:
                options.append({"name": text})
        made = svc.create_decision(args.name, options=options, assumptions=args.assume, **fields)
        print(f"Open: {made.name}\n  id: {made.id}")
        return 0
    known = _find(svc.list_decision_entities(), args.decision)
    if known is None:
        print(f"Error: no decision called {args.decision!r}", file=sys.stderr)
        return 1
    with svc.context(reason=getattr(args, "reason_now", None)):
        if command == "decide":
            svc.decide_decision(known.id, args.option, args.reason, args.review_on, decided_on=args.decided_on,
                                reference=args.reference, **person(args.by, "decided_by"))
        elif command == "review":
            svc.review_decision(known.id, "DECIDE_AGAIN" if args.again else "STANDS", args.note, args.review_on, args.by)
        elif command == "withdraw":
            svc.update_decision(known.id, withdrawn_on=date.today().isoformat())
    _print_decision(next(d for d in svc.list_decisions() if d["id"] == known.id), True)
    return 0


def _shared_weaknesses(args, svc: RiskService) -> int:
    """riskmesh shared-weaknesses: controls that tend to fail together, and what that does to the figures."""
    if args.delete:
        svc.delete_shared_weakness(_named(svc.list_shared_weaknesses(), args.delete, "shared weakness"))
    if args.add:
        if (args.degree is None and args.chance is None) or not args.because:
            raise ValidationError("Give --degree (above 0, at most 1), --chance (above 0, below 1) or both, and --because "
                                  "(why they fail together).")
        svc.create_shared_weakness(
            args.add, [_named(svc.list_controls(), c, "control") for c in args.control], args.degree or 0.0, args.because,
            chance=args.chance,
            supplier_id=_named(svc.list_suppliers(), args.supplier, "supplier") if args.supplier else None)
    r = svc.shared_weakness_report()
    for w in r["weaknesses"]:
        print(f"{w['name']}: degree {w['degree']:g}" + (f", all fail in {w['chance']:.1%} of years" if w["chance"] else "") + (f", supplier {w['supplier']}" if w["supplier"] else ""))
        print(f"  controls: {', '.join(c['name'] for c in w['controls'])}\n  because: {w['reason']}")
        for x in w["risks"]:
            print(f"  {x['name'][:40]:<41} {money(x['loss']).strip()} a year; independent "
                  f"{money(x['loss_independent']).strip()}, always together {money(x['loss_together']).strip()}"
                  + (f" ({x['note']})" if x["note"] else ""))
        if not w["risks"] and w["degree"]:
            print("  No risk has two of these controls with an effect: no figure changes.")
    if not r["weaknesses"]:
        print("No shared weaknesses: the controls are taken to fail independently of each other.")
        return 0
    if r["total"]:
        print(f"\n{'All risks':<22}{'Mean':>16}{'P90':>16}{'P99':>16}")
        for key, text in (("stated", "as stated"), ("independent", "independent"), ("together", "always together")):
            t = r["total"][key]
            print(f"{text:<22}{money(t['mean']).strip():>16}{money(t['p90']).strip():>16}{money(t['p99']).strip():>16}")
    print(f"\n{r['note']}")
    _print_common_failures(svc.common_failure_report())
    return 0


DEPENDENCY_ATTENTION = {
    "TEST_FAILED": "the latest test failed", "TEST_PARTIAL": "the latest test passed in part",
    "NOT_IMPLEMENTED": "not implemented", "SERIOUS_FINDING": "an open high or critical finding",
    "REPORT_OPINION": "an assurance report without a clean opinion", "OPEN": "open"}


def _dependencies(args, svc: RiskService) -> int:
    """riskmesh dependencies [ITEM]: what an item is linked to; without one, what failed and what it touches."""
    def why(codes) -> str:
        return ", ".join(DEPENDENCY_ATTENTION[c] for c in codes)
    if not args.item:
        d = svc.dependency_troubles()
        for t in d["troubles"]:
            print(f"{t['name']} ({t['kind']}): {why(t['attention'])}")
            print(f"  linked to {t['risks']} risks, {t['services']} services, {t['customers']} customers; "
                  f"expected loss a year of those risks {money(t['expected_annual_loss']).strip()}")
        if not d["troubles"]:
            print("No control or supplier is known to have failed.")
        if d["risks_without_control"]:
            print("\nRisks that no implemented control reduces:")
            for r in d["risks_without_control"]:
                print(f"  {r['name']}: {money(r['expected_annual_loss']).strip()} a year")
        return 0
    hits = [i for i in svc.dependency_items(args.kind) if args.item == i["id"]
            or args.item.lower() == i["name"].lower()]
    if not hits:
        print(f"Error: nothing called {args.item!r} to follow links from", file=sys.stderr)
        return 1
    if len(hits) > 1:
        print(f"Error: {len(hits)} items are called {args.item!r}: give --kind or the id", file=sys.stderr)
        for i in hits:
            print(f"  {i['kind']}  {i['id']}", file=sys.stderr)
        return 1
    d = svc.dependencies(hits[0]["id"], 1 if args.direct else None)
    item = d["item"]
    print(f"{item['name']} ({item['kind']})" + (f": {why(item['attention'])}" if item["attention"] else ""))
    for side, title in (("affects", "It touches"), ("behind", "Behind it")):
        print(f"\n{title}:" + ("" if d[side] else " nothing"))
        for r in d[side]:
            notes = why(r["attention"]) + ("; " if r["attention"] and r["backed_up"] else "") + \
                ("covered by a backup supplier" if r["backed_up"] else "")
            print(f"  {r['distance']}  {r['name']} ({r['kind']})" + (f"  [{notes}]" if notes else ""))
            if not r["direct"]:
                print("       " + "; ".join(f"{s['from']} {s['words']} {s['to']}" for s in r["path"]))
    print(f"\n{d['note']}")
    return 0


def _insurance(args, svc: RiskService) -> int:
    """riskmesh insurance list | values | add | update | remove (docs/MODEL.md, risk transfer)."""
    cmd = args.insurance_command
    if cmd == "list":
        policies = svc.list_policies()
        risks = {r.id: r.name for r in svc.list_risks()}
        for p in policies:
            print(f"{p.name}  [{p.status.replace('_', ' ').lower()}]" + (f"  {p.insurer}" if p.insurer else ""))
            print(f"  {insurance.describe(p.to_dict(), lambda v: money(v).strip())}; premium {money(p.premium).strip()}")
            print(f"  covers: {', '.join(risks.get(r, r) for r in p.risk_ids)}")
        if not policies:
            print("No policies.")
            return 0
        report = svc.simulation_report(engine="analytic")
        if report.get("insurance"):
            print_insurance(report["insurance"])
        return 0
    if cmd == "values":
        print_insurance_values(svc.insurance_values())
        return 0
    if cmd in ("update", "remove"):
        policy = _find(svc.list_policies(), args.name)
        if policy is None:
            print(f"Error: no policy called {args.name!r}", file=sys.stderr)
            return 1
        if cmd == "remove":
            svc.delete_policy(policy.id)
            print(f"Deleted {policy.name}")
            return 0
    fields: Dict[str, Any] = {}
    if args.risks:
        ids = []
        for name in args.risks:
            risk = _find(svc.list_risks(), name)
            if risk is None:
                print(f"Error: no risk called {name!r}", file=sys.stderr)
                return 1
            ids.append(risk.id)
        fields["risk_ids"] = ids
    for key in ("deductible", "aggregate_deductible", "premium", "insurer"):
        if getattr(args, key) is not None:
            fields[key] = getattr(args, key)
    for key in ("limit", "aggregate_limit"):
        if getattr(args, key) is not None:
            fields[key] = getattr(args, key) or None   # 0: no limit
    if args.status:
        fields["status"] = args.status.upper()
    if cmd == "add":
        p = svc.create_policy(args.name, fields.pop("risk_ids"), **fields)
    else:
        p = svc.update_policy(policy.id, **fields)
    print(f"{p.name}: {insurance.describe(p.to_dict(), lambda v: money(v).strip())}; premium {money(p.premium).strip()}")
    return 0


def _sheet(args, svc: RiskService) -> int:
    """An organisation's own assessment sheet (docs/SHEET_IMPORT.md)."""
    cmd = args.sheet_command
    unit_id = None
    if getattr(args, "unit", None):
        bu = _find(svc.list_business_units(), args.unit)
        if bu is None:
            print(f"Error: no business unit called {args.unit!r}", file=sys.stderr)
            return 1
        unit_id = bu.id
    if cmd == "template":
        if not args.out.lower().endswith(".xlsx"):
            print("Error: the file must end in .xlsx", file=sys.stderr)
            return 1
        Path(args.out).write_bytes(svc.assessment_template(unit_id))
        print(f"Written to {args.out}. Send it out, and import it again with: riskmesh sheet import {args.out}")
        return 0
    if cmd == "drafts":
        rows = svc.sheet_drafts()
        for d in rows:
            print(f"{_plain(d['name'] or '?'):<40} {_plain(d['unit'] or '?'):<20} {d['score'] or d['colour'] or '':<8} "
                  f"{_plain(d['filename'])} row {d['row']}")
        print(f"{len(rows)} rows to assess." if rows else "No drafts.")
        return 0
    if cmd == "mappings":
        for m in svc.sheet_mappings():
            print(f"{_plain(m['name'])}: " + ", ".join(f"{f}={_plain(h)}" for f, h in m["columns"].items())
                  + f" (last used {m['last_used']})")
        return 0
    columns = {}
    for c in args.column:
        field, sep, header = c.partition("=")
        if not sep or not field.strip():
            print(f"Error: --column needs FIELD=HEADER (got {c!r})", file=sys.stderr)
            return 1
        columns[field.strip()] = header.strip()
    content = files.read_at_most(args.file, files.MAX_UPLOAD_BYTES)
    name = Path(args.file).name
    p = svc.preview_sheet(content, name, args.sheet, columns or None, args.mapping, unit_id)
    print(f"Sheet '{_plain(p['sheet'])}', header in row {p['header_row']}: "
          + ", ".join(f"{f}={_plain(h)}" for f, h in p["columns"].items()))
    for r in p["rows"]:
        print(f"  row {r['row']:<5}{r['action']:<10}{_plain(r['name'] or '?')[:40]:<41}{_plain(r['unit'] or '')[:20]}")
        for text in r["problems"] + r["warnings"]:
            print(f"             {_plain(text)}")
    print(", ".join(f"{n} {a}" for a, n in p["counts"].items()))
    if p["needs_scale_confirmation"]:
        print("\nLevels 1-5 are converted on the scoring scale:")
        for kind in ("likelihood", "consequence"):
            for x in p["scale"][kind]:
                print(f"  {kind.capitalize()} {x['level']}: {x['text']}")
    if cmd == "preview":
        return 0
    if p["needs_scale_confirmation"] and not args.confirm_scale:
        print("Error: confirm the scale with --confirm-scale to import levels 1-5.", file=sys.stderr)
        return 1
    out = svc.import_sheet(content, name, args.sheet, columns or None, args.mapping, unit_id, args.confirm_scale,
                           args.source)
    print(f"\nImported: {len(out['created'])} new, {len(out['updated'])} updated, {out['unchanged']} unchanged. "
          f"The file is archived (sha256 {out['sha256'][:12]}...).")
    if out["drafts"]:
        print(f"{len(out['drafts'])} rows are drafts to assess: riskmesh sheet drafts")
    return 0


def _assess(args) -> int:
    """A local FAIR analysis of a sheet: its own workspace, a result workbook and a config to open it."""
    from ..domain.errors import ValidationError
    from ..services import assess
    columns = {}
    for c in args.column:
        field, sep, header = c.partition("=")
        if not sep or not field.strip() or not header.strip():
            print(f"Error: --column needs FIELD=HEADER (got {c!r})", file=sys.stderr)
            return 1
        columns[field.strip()] = header.strip()
    out = Path(args.out) if args.out else Path.cwd() / (Path(args.file).stem + "-analysis.xlsx")
    if out.suffix.lower() != ".xlsx":
        print("Error: --out must be an .xlsx file", file=sys.stderr)
        return 1
    if not out.parent.is_dir():
        print(f"Error: the folder {out.parent} does not exist", file=sys.stderr)
        return 1
    workspace, config = out.with_suffix(".json"), out.with_suffix(".toml")
    if not args.replace:
        existing = [str(p) for p in (out, workspace, config) if p.exists()]
        if existing:
            print(f"Error: {', '.join(existing)} already exist(s); use --replace or another --out", file=sys.stderr)
            return 1
    try:
        content = files.read_at_most(args.file, files.MAX_UPLOAD_BYTES)
    except (OSError, ValidationError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    title = args.title or Path(args.file).stem
    try:
        shapes = assess.parse_shapes(args.shapes)
        result = assess.assess(content, args.file, str(workspace), sheet=args.sheet, columns=columns or None,
                               shapes=shapes, title=title, n_trials=args.trials, seed=args.seed, level=args.level,
                               replace=args.replace)
    except ValidationError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    assess.write_workbook(result, str(out))
    config.write_text(assess.config_for(str(workspace), title), encoding="utf-8")

    t, level = result["total"], f"{result['settings']['tail_level']:g}"
    src = result["source"]
    print()
    print(f"=== Local FAIR analysis: {_plain(title)} ===")
    print(f"Sheet '{_plain(src['sheet'])}', header in row {src['header_row']}; {len(result['risks'])} risks, "
          f"{len(result['skipped'])} rows left out. Monte Carlo, {result['settings']['n_trials']:,} years, "
          f"seed {result['settings']['seed']}.")
    shapes = result["settings"]["pert_shapes_by_confidence"]
    if shapes:
        print("PERT shape by confidence 1-5: " + ", ".join(f"{x:g}" for x in shapes))
    for label, key in (("Expected annual loss", "mean"), ("P50", "p50"), ("P90", "p90"), ("P95", "p95"),
                       ("P99", "p99"), (f"TVaR {level}", f"tvar{level}")):
        print(f"{label:<21}: {money(t[key])}")
    print()
    print(f"{'Risk':<40}{'EAL':>14}{'Tail share':>11}")
    for r in result["risks"][:15]:
        name = " ".join(x for x in (r["id"], r["name"]) if x)
        share = f"{r['tail_share']:>11.1%}" if r["tail_share"] is not None else f"{'-':>11}"
        print(f"{_plain(name)[:39]:<40}{money(r['mean'])}{share}")
    if len(result["risks"]) > 15:
        print(f"... and {len(result['risks']) - 15} more in the workbook")
    print()
    print(f"Note: {result['note']}")
    print()
    print(f"Result : {out}")
    print(f"Data   : {workspace}")
    print(f'Open it: riskmesh --config "{config}" tail')
    return 0


def print_bounds(r: dict) -> None:
    """The total with independent risks, as modelled and with full correlation, and the seeds' spread."""
    level = r["level"]
    print(f"The total at P{level} by dependence ({'after' if r.get('residual', True) else 'before'} controls)")
    print(f"{'':28}{'Mean':>16}{f'P{level}':>16}{f'TVaR {level}':>16}{'TVaR/P' + str(level):>12}")
    names = {"independent": "Independent risks", "modelled": "As modelled", "full_correlation": "Full correlation"}
    for key in ("independent", "modelled", "full_correlation"):
        row = r["rows"][key]
        ratio = f"{row['tail_ratio']:.2f}" if row["tail_ratio"] is not None else "-"
        label = names[key] + (" (simulated)" if row.get("source") == "simulation" else "")
        print(f"{label:28}{money(row['mean']):>16}{money(row['var']):>16}{money(row['tvar']):>16}{ratio:>12}")
    print_stronger(r.get("stronger"))
    st = r["stability"]
    print(f"\nSimulation: {st['n_trials']:,} years per seed")
    for s in st["seeds"]:
        print(f"  seed {s['seed']:<6}P{level} {money(s['var']):>16}   TVaR {money(s['tvar']):>16}")
    if "var_spread" in st:
        print(f"  Spread between the seeds: P{level} {st['var_spread']:.1%}, TVaR {st['tvar_spread']:.1%}")
    if "against_exact" in st:
        a = st["against_exact"]
        print("  Against the exact figure: " + ", ".join(
            f"{k} {v:+.1%}" for k, v in ((f"P{level}", a["var"]), ("TVaR", a["tvar"])) if v is not None))
    for note in r["notes"]:
        print(f"Note: {note}")


def print_stronger(r: Optional[dict]) -> None:
    """The total if the risks hang together more than stated."""
    if not r:
        return
    print("\nIf the risks hang together more than stated" + (" (simulated)" if r["source"] == "simulation" else ""))
    print(f"{'Moved towards always together':30}{'P90':>16}{'':>8}{'P99':>16}{'':>8}")
    for s in r["steps"]:
        p90, p99 = ("" if not s["share"] or s[k] is None else f"{s[k]:+.1%}" for k in ("p90_change", "p99_change"))
        label = f"{s['share']:.0%}" if s["share"] else "as stated"
        print(f"{label:30}{money(s['p90']):>16}{p90:>8}{money(s['p99']):>16}{p99:>8}")
    print(f"Note: {r['note']}")


def _print_common_failures(r: dict) -> None:
    """What a year costs when controls fail on several risks at once."""
    if not r["weaknesses"]:
        return
    print("\nYears when the controls fail together" + (" (simulated)" if r["source"] == "simulation" else ""))
    for w in r["weaknesses"]:
        print(f"{w['name']}: about one year in {w['once_in_years']:,.0f}; that year the expected loss is "
              f"{money(w['loss_when_failed']).strip()} higher")
        for x in w["risks"]:
            print(f"  {x['name'][:40]:<41} {money(x['loss']).strip()} in an ordinary year, {money(x['loss_when_failed']).strip()}"
                  + (" (from what happened: it may hold some of this already)" if x["from_data"] else ""))
        if not w["risks"]:
            print("  None of these controls has an effect in a risk's estimate after controls: no figure changes.")
    if r["all"]:
        print(f"\n{'All risks':<22}{'Mean':>16}{'P90':>16}{'P99':>16}")
        for text, row in [("without such years", r["all"]["without"])] + [
                (f"with {w['name']}"[:21], w["with_only"]) for w in r["weaknesses"] if w["with_only"] and len(r["weaknesses"]) > 1
                ] + [("with them", r["all"]["with"])]:
            print(f"{text:<22}{money(row['mean']):>16}{money(row['p90']):>16}{money(row['p99']):>16}")
    print(f"Note: {r['note']}")


def print_sensitivity(r: dict, measure: str = "p99", top: int = 15) -> None:
    """The inputs the total depends on most: the figure with each estimate lower and higher."""
    name = {"p99": "P99", "p80": "P80", "mean": "Expected annual loss"}[measure]
    print(f"Sensitivity of each input: each estimate moved ±{r['swing']:.0%}, {name} of the total "
          f"(base {money(r['base'][measure])})")
    rows = sorted((x for x in r["inputs"] if x.get("scalable")), key=lambda x: abs(x[f"swing_{measure}"]),
                  reverse=True)
    print(f"{'Risk':34}{'Input':11}{'Lower':>16}{'Higher':>16}{'Swing':>16}  Appetite")
    for x in rows[:top]:
        flips = [lo["name"] for lo, hi in zip(x["low"]["appetite"], x["high"]["appetite"])
                 if lo["breached"] != hi["breached"]]
        print(f"{x['risk'][:33]:34}{x['input']:11}{money(x['low'][measure]):>16}{money(x['high'][measure]):>16}"
              f"{money(x[f'swing_{measure}']):>16}  {('decides ' + ', '.join(flips)) if flips else ''}")
    if len(rows) > top:
        print(f"... and {len(rows) - top} more (--top)")
    for note in r["notes"]:
        print(f"Note: {note}")
    print(r["note"])


def print_kri_outlook(o: dict, methods: bool = False) -> None:
    """What a KRI's history says of what comes, and with `methods` how each method did on it."""
    from ..services.kri_outlook import METHOD_NAMES
    print(o["name"])
    for line in o["said"]:
        print(f"  {line}")
    if methods and o["forecast"]["methods"]:
        print(f"  {'Method':22}{'Missed by':>11}{'Closer than the simple guess':>30}")
        for m in o["forecast"]["methods"]:
            if m["tried"]:
                print(f"  {METHOD_NAMES[m['method']]:22}{m['missed_by']:>11.3g}"
                      f"{'' if m['method'] == 'simple' else format(m['gain'], '+.0%'):>30}")
            else:
                print(f"  {METHOD_NAMES[m['method']]:22}{'needs ' + str(m['needs']) + ' measurements':>41}")


def estimate_text(what: str, value: Optional[float]) -> str:
    """The value of an estimate as it is said: how often, an amount per event, or a share."""
    from ..domain.decisions import how_often
    if value is None:
        return "-"
    return how_often(value) if what == "frequency" else f"{value:.0%}" if what == "effect" else money(value).strip()


def print_time_to_close(o: dict) -> None:
    print(f"How long the {o['kind']} stay open, {o['as_of']}")
    print(f"{'':12}{'Number':>8}{'Open':>7}{'Half within':>13}" + "".join(f"{f'{d:g} days':>24}" for d in o["days"]))
    for g in o["groups"]:
        cells = []
        for w in g["within"]:
            cells.append("too few that long" if w["closed"] is None else f"{w['closed']:.0%}" + (
                f" ({w['low']:.0%}-{w['high']:.0%})" if w["low"] is not None else ""))
        half = f"{g['median']:.0f} days" if g["median"] is not None else "-"
        print(f"{g['name']:12}{g['items']:>8}{g['open']:>7}" + (f"{half:>13}" + "".join(f"{c:>24}" for c in cells)
                                                                 if g["enough"] else f"  needs {g['needs']}"))
    for line in o["said"]:
        print(line)


def print_compare_rates(o: dict) -> None:
    if o["rows"]:
        print(f"{'':40}{'Events':>8}{'Years':>8}{'Its own':>10}{'Shared':>10}{'90% interval':>18}{'Own weight':>12}")
    for r in o["rows"]:
        interval = f"{r['low']:.2f} to {r['high']:.2f}"
        print(f"{r['name'][:39]:40}{r['events']:>8}{r['years']:>8.1f}{r['own']:>10.2f}{r['shared']:>10.2f}{interval:>18}"
              f"{r['own_weight']:>12.0%}")
    for line in o["said"]:
        print(line)


def print_best_sets(o: dict) -> None:
    if len(o["sets"]) < 2:
        print("No planned control saves more a year than it costs.")
        return
    print(f"{'First year':>14}{'Net a year':>14}{'Must deliver':>14}{'Appetites':>11}  Controls")
    for s in o["sets"][1:]:
        print(f"{money(s['first_year_cost']).strip():>14}{money(s['net_benefit']).strip():>14}{s['break_even']:>14.0%}"
              f"{'kept' if s['keeps_appetites'] else 'breached':>11}  {', '.join(s['names'])}")
    print("In how many of these sets:")
    for c in o["controls"]:
        print(f"  {c['in_sets']} of {c['of']}  {c['name']}")
    if not o["complete"]:
        print(f"{o['considered']} controls are too many to try every set, so a better one may be missing.")
    print(o["note"])


def print_reverse_stress(o: dict) -> None:
    """How the limit is reached, and how much worse things must be."""
    print(f"A year that costs {money(o['limit'])} or more" + (f" (appetite: {o['appetite']})" if o["appetite"] else ""))
    print("\n".join(o["said"]))
    if o["stories"]:
        print(f"\n{'Share':>7}{'A year':>9}  What reaches it together")
        for s in o["stories"]:
            print(f"{s['share']:>7.1%}{s['chance']:>9.2%}  {' + '.join(s['risks'])}")
    print(f"\n{'Risk':46}{'Part of it':>12}{'Needed':>9}{'Alone':>9}{'Times as large':>16}")
    for r in o["risks"]:
        times = "never" if r["factor"] is None else f"{r['factor']:.1f}"
        print(f"{r['name'][:45]:46}{r['share_of_loss']:>12.1%}{r['decisive']:>9.1%}{r['chance_alone']:>9.2%}{times:>16}")
    print(o["note"])


def print_weak_links(o: dict, top: int = 15) -> None:
    print("\n".join(o["said"]))
    rows = [r for r in o["rows"] if r["services"]][:top]
    if rows:
        print(f"\n{'Supplier or asset':40}{'Services':>10}{'Through others':>16}{'Critical':>10}{'Customers':>11}{'Backed up':>11}")
    for r in rows:
        print(f"{r['name'][:39]:40}{r['services']:>10}{r['through_others']:>16}{r['critical_services']:>10}"
              f"{r['customers']:>11}{r['backed_up']:>11}")
    for p in o["pairs"][:top]:
        print(f"Only together: {' + '.join(p['names'])}: {', '.join(p['service_names'])}")
    for b in o["between"][:5]:
        print(f"{b['share']:>6.0%} of the ways to a customer pass through {b['name']}")


def print_late(o: dict) -> None:
    print("\n".join(o["said"]) or "There are no vulnerability scans.")
    for s in o["shares"]:
        print(f"  {s['severity']:10}{s['late']:>6} of {s['known']:<6} late ({s['share']:.0%})")
    if o["open"]:
        print(f"\n{'Late':>6}{'Open':>6}{'Left':>6}  {'Machine':28}Vulnerability")
    for v in o["open"]:
        print(f"{v['chance']:>6.0%}{v['days_open']:>6}{v['days_left']:>6}  {v['host'][:27]:28}{v['title'][:70]}")


def print_common_causes(o: dict) -> None:
    print("\n".join(o["said"]))
    asked = o["chance_of_what_was_seen"] is not None
    print(f"\n{'Risk':46}{'Usual':>8}{'Now':>14}  Causes")
    for r in o["risks"]:
        now = r["seen"].replace("_", " ").lower() if r["seen"] else f"{r['after']:.1%}" if asked else ""
        print(f"{r['name'][:45]:46}{r['before']:>8.1%}{now:>14}  {', '.join(r['driver_names'])}")
    if o["drivers"]:
        print(f"\n{'Cause: chance of a bad year':46}{'Usual':>8}{'Now':>14}")
    for d in o["drivers"]:
        now = f"{d['after']:.1%}" if asked else ""
        print(f"{d['name'][:45]:46}{d['before']:>8.1%}{now:>14}")
    print(o["note"])


def print_expert_weights(o: dict) -> None:
    print("\n".join(o["said"]))
    print(f"\n{'Expert':36}{'Weight':>8}{'Held':>10}{'Fits':>8}{'Narrowness':>12}")
    for e in o["experts"]:
        held = f"{e['within']}/{o['known']}"
        print(f"{e['name'][:35]:36}{e['weight']:>8.0%}{held:>10}{e['calibration']:>8.3f}{e['information']:>12.2f}")
    print(f"\n{'Low':>12}{'Middle':>12}{'High':>12}{'Equal weights':>15}  Question")
    for q in o["questions"]:
        if q["answer"] is None:
            print("".join(f"{v:>12.4g}" for v in q["combined"]) + f"{q['even'][1]:>15.4g}  {q['question']}")


def print_value_of_information(r: dict, top: int = 10) -> None:
    """The estimates worth improving first, and how sure the choice of each planned control is."""
    if not r["decisions"]:
        print("There is no planned control with a cost and an effect to decide on.")
    else:
        print("What it is worth to know an estimate better, by the planned controls it could change the choice of")
        print(f"{'Estimate':46}{'Today':>18}{'Turns at':>18}{'Half as uncertain':>19}{'Known exactly':>15}  Control")
        names = {"frequency": "how often", "loss": "loss per event", "effect": "its effect"}
        rows = [e for e in r["estimates"] if e["worth_knowing"] >= 1]
        for e in rows[:top]:
            first = e["controls"][0]
            print(f"{e['name'][:29] + ': ' + names[e['what']]:46}{estimate_text(e['what'], e['estimate']):>18}"
                  f"{estimate_text(e['what'], first['turns_at_value']):>18}{money(e['worth_improving']):>19}"
                  f"{money(e['worth_knowing']):>15}  {first['name']}")
        if not rows:
            print("No estimate is worth improving for these choices: they stand whatever it turns out to be.")
        if len(rows) > top:
            print(f"... and {len(rows) - top} more (--top)")
        print()
        print(f"{'Planned control':46}{'Net a year':>18}{'On average':>18}{'Chance it is wrong':>20}  Choice on average")
        for d in r["decisions"]:
            print(f"{d['name'][:45]:46}{money(d['net_at_estimates']):>18}{money(d['net_on_average']):>18}"
                  f"{d['chance_wrong']:>20.0%}  {'pays' if d['choice'] == 'FUND' else 'does not pay'}")
    for note in r["notes"]:
        print(f"Note: {note}")
    print(r["note"])


def _question(svc: Any, args: Any) -> int:
    """The five questions of services/questions.py."""
    if args.command == "reverse-stress":
        result = svc.reverse_stress_test(args.limit, args.chance, svc.find_unit(args.unit) if args.unit else None)
        print_reverse_stress(result)
    elif args.command == "weak-links":
        result = svc.weak_links()
        print_weak_links(result, args.top)
    elif args.command == "late-fixes":
        result = svc.late_vulnerabilities(args.days, args.top)
        print_late(result)
    elif args.command == "common-causes":
        risks, drivers = svc.list_risks(), svc.list_drivers()
        result = svc.common_causes([_named(risks, n, "risk") for n in args.happened],
                                   [_named(risks, n, "risk") for n in args.not_happened],
                                   [_named(drivers, n, "driver") for n in args.bad_year],
                                   [_named(drivers, n, "driver") for n in args.good_year])
        print_common_causes(result)
    elif args.template:
        with open(args.template, "x", encoding="utf-8-sig", newline="") as f:
            f.write(svc.expert_template())
        print(f"Template written to {args.template}")
        return 0
    elif not args.file:
        raise ValidationError("Give the file with the answers, or --template FILE for an empty one.")
    else:
        result = svc.expert_weights(files.read_at_most(args.file, files.MAX_UPLOAD_BYTES), os.path.basename(args.file))
        print_expert_weights(result)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        print(f"Result written to {args.json}")
    return 0


def _named(items: Any, text: str, what: str) -> str:
    """The id of the item with this id or name."""
    found = [i.id for i in items if i.id == text] or [i.id for i in items if i.name.lower() == text.strip().lower()]
    if len(found) != 1:
        raise ValidationError(f"There is no {what} '{text}'." if not found else
                              f"There are {len(found)} {what}s named '{text}': use the id.")
    return str(found[0])


def _assurance(svc: Any, args: Any) -> int:
    from ..services.assurance import draft_text
    if args.assurance_command == "extract":
        draft = svc.extract_assurance_report(files.read_at_most(args.pdf, files.MAX_UPLOAD_BYTES),
                                             os.path.basename(args.pdf))
        with open(args.out, "w", encoding="utf-8", newline="\n") as out:
            out.write(draft_text(draft))
        print(f"{draft['standard'] or '?'} type {draft['type'] or '?'}, {draft['period_start'] or '?'} to "
              f"{draft['period_end'] or '?'}, opinion {draft['opinion'] or '?'}, auditor {draft['auditor'] or '?'}")
        print(f"{len(draft['controls'])} tested controls "
              f"({sum(1 for c in draft['controls'] if c['deviations'])} with deviations), {len(draft['cuecs'])} CUECs")
        for note in draft["notes"]:
            print(f"  To check: {note}")
        unsure = [f for f, v in draft["found"].items() if not v["sure"]]
        if unsure:
            print(f"  Not sure of: {', '.join(unsure)} (see 'found' for the pages)")
        print(f"Review and correct {args.out}, then: riskmesh assurance import {args.out} --pdf {args.pdf}")
        return 0
    if args.assurance_command == "import":
        text = files.read_at_most(args.draft, files.MAX_UPLOAD_BYTES)
        shown = svc.preview_assurance_report(text)
        r = shown["report"]
        if r:
            print(f"{r['name']}: {r['standard'] or '?'} type {r['type'] or '?'}, {r['period_start'] or '?'} to "
                  f"{r['period_end'] or '?'}, opinion {r['opinion'] or '?'}")
            rate = shown["deviation_rate"]
            print(f"{shown['tested']} tested controls, {shown['with_deviations']} with deviations"
                  + (f" ({rate:.1%} of the items tested)" if rate is not None else "")
                  + ("; it replaces the stored report" if shown["replaces"] else ""))
        for w in shown["warnings"]:
            print(f"  Warning: {w}")
        for e in shown["errors"]:
            print(f"  Error: {e}", file=sys.stderr)
        if args.check or shown["errors"]:
            return 1 if shown["errors"] else 0
        pdf = files.read_at_most(args.pdf, files.MAX_UPLOAD_BYTES) if args.pdf else None
        stored = svc.import_assurance_report(text, pdf, os.path.basename(args.pdf or "report.pdf"), shown["sha256"])
        print(f"Stored. {shown['findings']} tested controls with deviations are findings on the supplier."
              + (" The PDF is archived." if stored.import_file_id and pdf else ""))
        return 0
    o = svc.assurance_overview()
    for row in o["reports"]:
        rate = row["deviation_rate"]
        print(f"{row['supplier'] or '?'}: {row['name']} ({row['standard'] or '?'} type {row['type'] or '?'}, "
              f"{row['period_end'] or '?'}, {row['opinion'] or '?'}"
              + (f", deviations {rate:.1%}" if rate is not None else "") + ")")
        for issue in row["issues"]:
            print(f"    {issue}")
    for s in o["suppliers_without_current_report"]:
        print(f"No current report: {s['name']} ({s['tier'].lower()})")
    if not o["reports"]:
        print("No assurance reports yet.")
    return 0


def print_impact_tolerance(t) -> None:
    """Per service with a tolerance: how likely an outage beyond it is in a year."""
    if not t["services"]:
        print("No service has a tolerance in hours yet (tolerance_hours on the service).")
        return
    print(f"Impact tolerance ({'after' if t['residual'] else 'before'} controls)")
    print(f"{'Service':<32}{'Tolerance':>10}{'Chance/yr':>11}{'Accepted':>10}{'Once in':>10}  Status")
    for s in t["services"]:
        accepted = "-" if s["accepted"] is None else f"{s['accepted']:.1%}"
        once = "-" if s["once_in_years"] is None else f"{s['once_in_years']:.0f} yrs"
        status = {"breached": "BEYOND", "within": "within", "not_assessed": "not assessed"}.get(s["status"] or "", "-")
        print(f"{s['name'][:31]:<32}{s['tolerance_hours']:>8g} h{s['probability']:>11.1%}{accepted:>10}{once:>10}  {status}")
        if s["probability_beyond_rto"] is not None:
            print(f"  beyond its RTO of {s['rto_hours']:g} h: {s['probability_beyond_rto']:.1%} a year")
        for r in s["risks"][:5]:
            fo = f", fails over in {r['failover_hours']:g} h" if r["failover_hours"] else ""
            if r["failover_failure"]:
                fo += f", the failover fails in {r['failover_failure']:.0%}"
            print(f"  {r['name'][:40]:<41}{r['events_a_year']:.2f} events/yr, {r['share_beyond']:.0%} of them "
                  f"beyond{fo}")
        if s["not_assessable"]:
            print(f"  not in the figures (no outage hours): {', '.join(s['not_assessable'])}")
    if t["without_tolerance"]:
        print("Without a tolerance: " + ", ".join(t["without_tolerance"]))
    print(t["note"])


def print_supplier_concentration(r: Dict[str, Any]) -> None:
    """What each supplier puts at stake."""
    print(f"What each supplier puts at stake (an outage of {r['hours']:g} hours)")
    print(f"{'Supplier':28}{'Services':>9}{'Customers':>10}{'Share':>7}{'Own exp. loss':>16}{'Outage cost':>16}")
    for x in r["suppliers"]:
        share = f"{x['share_of_contract_value']:.0%}" if x["share_of_contract_value"] is not None else "-"
        print(f"{x['name'][:27]:28}{len(x['services_hit']):>9}{x['customer_count']:>10}{share:>7}"
              f"{money(x['own_expected_loss']):>16}{money(x['outage_cost']):>16}"
              + ("" if x["direct"] else "  (fourth party)")
              + (f"  saved by backup: {', '.join(x['saved_by_redundancy'])}" if x["saved_by_redundancy"] else ""))
    for p in r["single_points_of_failure"]:
        print(f"Single point of failure: {p['name']}: {'; '.join(p['why'])}")
    for m in r["tier_mismatches"]:
        print(f"Tier: {m['name']} is {m['note']}")
    for s in r["shared_subcontractors"]:
        print(f"Shared subcontractor: {s['service']} is backed up by {' and '.join(s['backups'])}, but all depend "
              f"on {s['subcontractor']}")
    for x in r["suppliers"]:
        if x["p99_of_its_risks"] is not None or x["exit_scenario"]:
            print(f"{x['name']}: " + "; ".join(t for t in (
                f"P99 {money(x['p99_of_its_risks']).strip()} a year of the {len(x['risks'])} risks that start at it or hit "
                "what it carries" if x["p99_of_its_risks"] is not None else "",
                f"lost for good, until the exit is done ({x['exit_scenario']['hours'] / 168:g} weeks): up to "
                f"{money(x['exit_scenario']['total']).strip()}" if x["exit_scenario"] else "") if t))
    for field, rows in (("parent_company", r["by_parent_company"]), ("country", r["by_country"])):
        for x in rows:
            share = f", {x['share_of_contract_value']:.0%} of the contract value" \
                if x["share_of_contract_value"] is not None else ""
            print(f"One {'group' if field == 'parent_company' else 'country'}: {x[field]}: {', '.join(x['suppliers'])}; "
                  f"{len(x['services_hit'])} services{share}")
    for note in r["notes"]:
        print(f"Note: {note}")


def print_uncertainty(r: dict, factors: bool = False) -> None:
    """The figures as ranges from the uncertainty of the estimates."""
    print(f"The figures as ranges from the uncertainty of the estimates ({r['draws']} draws, seed {r['seed']})")
    names = {"mean": "Expected annual loss", "p50": "Median (P50)", "p80": "P80", "p90": "P90", "p99": "P99", "tvar99": "TVaR 99"}
    print(f"{'':24}{'Today':>16}{'Low (5%)':>16}{'Middle':>16}{'High (95%)':>16}")
    for key, v in r["figures"].items():
        print(f"{names[key]:24}{money(v['today']):>16}{money(v['p5']):>16}{money(v['p50']):>16}{money(v['p95']):>16}")
    for a in r["appetite"]:
        print(f"Appetite '{a['name']}': {'breached' if a['breached_today'] else 'kept'} today, breached in "
              f"{a['share_breached']:.0%} of the draws")
    if factors:
        print(f"\n{'Risk':34}{'Frequency ×':>12}  {'from':34}{'Loss ×':>8}  {'from':34}Basis")
        for x in r["risks"]:
            print(f"{x['name'][:33]:34}{x['frequency']:>12.2f}  {x['frequency_from'][:33]:34}{x['loss']:>8.2f}  "
                  f"{x['loss_from'][:33]:34}{x.get('basis') or '-'}")
    for note in r["notes"]:
        print(f"Note: {note}")
    print(r["note"])


def print_tail(result: Dict[str, Any]) -> None:
    level = f"{result['level']:g}"
    print(f"\n=== Who causes the bad years: TVaR {level} split over the risks "
          f"({'after' if result['residual'] else 'before'} controls) ===")
    if result.get("engine") == "analytic":
        print(f"Exact (no simulation); the tail is the years with a total >= P{level} = {result['var']:,.0f}")
    else:
        print(f"Monte Carlo, {result['n_trials']:,} simulated years, seed {result['seed']}; "
              f"{result['tail_years']:,} of them in the tail (total >= P{level} = {result['var']:,.0f}); "
              "+/- is the standard error")
    print(f"TVaR {level:<16}: {money(result['tvar'])}")
    if result.get("note"):
        print(f"Note: {result['note']}")

    def pct(share: Any) -> str:
        return f"{share:>8.1%}" if share is not None else f"{'-':>8}"

    print(f"\n{'Risk':<32}{'Contribution':>14}{'+/-':>12}{'Share':>8}{'EAL':>14}")
    for r in result["risks"]:
        err = f"{r['std_error']:>12,.0f}" if r["std_error"] is not None else f"{'-':>12}"
        print(f"{_plain(r['name'])[:31]:<32}{money(r['contribution'])}{err}{pct(r['share'])}{money(r['mean'])}")
    print(f"\n{'Category':<32}{'Contribution':>14}{'Share':>8}{'Risks':>7}")
    for c in result["categories"]:
        print(f"{_plain(c['category'] or '(none)')[:31]:<32}{money(c['contribution'])}{pct(c['share'])}"
              f"{c['risk_count']:>7}")
    print(f"\n{'Business unit (incl. children)':<32}{'Contribution':>14}{'Share':>8}{'Risks':>7}")
    for u in result["business_units"]:
        ru = u["rolled_up"]
        print(f"{_plain(u['name'])[:31]:<32}{money(ru['contribution'])}{pct(ru['share'])}{ru['risk_count']:>7}")
    print("\nThe contributions of the risks add up to the TVaR. A unit's figure includes the units below it.")
    print_concentration(result.get("concentration"))


def print_concentration(c: Optional[Dict[str, Any]]) -> None:
    """How concentrated the bad years and the expected loss are (see domain/concentration.py)."""
    if not c:
        return
    print(f"\n{'Concentration':<32}{'Parts':>7}{'HHI':>7}{'Effective':>11}{'Largest':>9}{'Top 3':>8}{'Half in':>9}")
    for label, m in (("Bad years (TVaR): risks", c["tail"]["risks"]),
                     ("Bad years (TVaR): categories", c["tail"]["categories"]),
                     ("Bad years (TVaR): units (own)", c["tail"]["business_units"]),
                     ("Expected loss: risks", c["expected_loss"]["risks"]),
                     ("Expected loss: categories", c["expected_loss"]["categories"])):
        if m:
            print(f"{label:<32}{m['count']:>7}{m['hhi']:>7.2f}{m['effective_number']:>11.1f}"
                  f"{m['largest_share']:>9.0%}{m['top3_share']:>8.0%}{m['half_count']:>9}")
    print("Effective: as many equal parts would be as concentrated. Half in: the fewest parts that make half.")


def print_report(report: Dict[str, Any], title: str) -> None:
    t = report["total"]
    if report.get("engine") == "analytic":
        method = f"analytic, grid step {t['grid_step']:,.0f}"
    else:
        method = f"Monte Carlo, {report['n_trials']:,} simulated years"
    print(f"\n=== {title} ({method}) ===")
    se = report.get("total_std_errors") or {}

    def margin(key: str) -> str:   # the 90% interval of a simulated figure
        return f"  +/- {Z90 * se[key]:,.0f}" if se.get(key) else ""
    print(f"Expected annual loss : {money(t['mean'])}{margin('mean')}")
    print(f"Typical year (P50)   : {money(t['p50'])}{margin('p50')}")
    print(f"1 year in 5 (P80)    : {money(t['p80'])}{margin('p80')}" if "p80" in t else "")
    print(f"P90                  : {money(t['p90'])}{margin('p90')}")
    print(f"VaR 99 (P99)         : {money(t['p99'])}{margin('p99')}")
    print(f"TVaR 99              : {money(t['tvar99'])}{margin('tvar99')}")
    if se:
        print("+/- is the 90% interval from the simulation alone (not the uncertainty of the inputs).")
    print(f"Diversification P99  : {money(report['diversification_benefit_p99'])}")

    print(f"\n{'Risk':<32}{'EAL':>14}{'P90':>14}{'P99':>14}{'P(loss)':>9}")
    for r in report["risks"]:
        print(f"{r['name'][:31]:<32}{money(r['mean'])}{money(r['p90'])}{money(r['p99'])}"
              f"{r['prob_any_loss']:>9.1%}")

    print(f"\n{'Business unit (incl. children)':<32}{'EAL':>14}{'P90':>14}{'P99':>14}")
    for u in sorted(report["business_units"], key=lambda u: u["rolled_up"]["mean"], reverse=True):
        ru = u["rolled_up"]
        if ru["mean"] > 0:
            print(f"{u['name'][:31]:<32}{money(ru['mean'])}{money(ru['p90'])}{money(ru['p99'])}")

    cons = report.get("consequences")
    if cons:
        print(f"\n{'Outage consequences':<32}{'EAL':>14}{'P90':>14}{'P99':>14}  (included above)")
        for kind, label in (("customers", "penalty"), ("services", "own cost")):
            for c in cons[kind]:
                print(f"{(label + ' ' + c['name'])[:31]:<32}{money(c['mean'])}{money(c['p90'])}{money(c['p99'])}")
                if c.get("capped"):
                    k = c["capped"]
                    print(f"{'  capped at ' + format(c['annual_cap'], ',.0f') + ' a year':<32}{money(k['mean'])}"
                          f"{money(k['p90'])}{money(k['p99'])}")
        if cons.get("annual_caps"):
            print(cons["annual_caps"]["note"])

    corr = report.get("correlation")
    if corr and not corr["applied"]:
        print(f"\nNote: {corr['pair_count']} correlations are not applied. {corr['note']}")
    elif corr:
        print(f"\n{len(corr['pairs'])} correlations applied" +
              (" (the pairs did not fit together and were adjusted to the nearest valid set)" if corr["adjusted"] else "")
              + (f", joined by a {corr['copula']['name']}" if corr.get("copula") else ""))

    if report.get("non_monetary"):
        print_non_monetary(report["non_monetary"])

    if report.get("insurance"):
        print_insurance(report["insurance"])

    for a in report.get("appetite", []):
        print(f"\nAppetite: {a['name']} - {'OUTSIDE' if a['breached'] else 'within'}")
        print(f"  {'Loss above':>16}{'Accepted':>10}{'Actual':>10}")
        for pt in a["points"]:
            print(f"  {money(pt['loss']):>16}{pt['tolerance']:>10.2%}{pt['actual']:>10.2%}"
                  f"{'  exceeded' if pt['breached'] else ''}")


TAIL_BASIS = (("assumed", "assumed by the chosen distribution"), ("entered", "entered by hand"),
              ("fitted", "fitted to losses"), ("bounded", "none, the loss has a highest value"))


def print_checks(checks: Dict[str, Any]) -> None:
    """What the tail figures can bear (services/soundness.py)."""
    if checks.get("tail"):
        by = checks["tail"]["by_basis"]
        print("\nWhat P99 and TVaR 99 rest on: the losses above what was estimated")
        for key, label in TAIL_BASIS:
            if by[key]["risks"]:
                print(f"  {label:<40}{by[key]['risks']:>4} risks{by[key]['share_of_expected_loss']:>7.0%} of the expected loss")
    if checks["warnings"]:
        print("\nTo look at before the figures are used:")
        for w in checks["warnings"]:
            print(f"  - {w['text']}")


def print_insurance(block: Dict[str, Any]) -> None:
    """Gross, net and premium: the insurance in force (domain/insurance.py)."""
    t = block["total"]
    print(f"\n{'Insurance':<32}{'EAL':>14}{'P90':>14}{'P99':>14}{'TVaR 99':>14}")
    for label, x in (("Gross (before insurance)", t["gross"]), ("Net (after insurance)", t["net"]),
                     ("Net plus premium", t["net_with_premium"])):
        print(f"{label:<32}{money(x['mean'])}{money(x['p90'])}{money(x['p99'])}{money(x['tvar99'])}")
    print(f"{'Premium':<32}{money(t['premium'])}")
    for p in block["policies"]:
        ratio = f", expected loss ratio {p['expected_loss_ratio']:.0%}" if p["expected_loss_ratio"] is not None else ""
        print(f"  {p['name']}: {p['terms']}; recovers {money(p['recovered']['mean']).strip()} a year on average, "
              f"P99 {money(p['recovered']['p99']).strip()}{ratio}")
    for a in block.get("appetite", []):
        print(f"  Appetite on the net loss: {a['name']} - {'OUTSIDE' if a['breached'] else 'within'}")
    if block.get("note"):
        print(f"  {block['note']}")


def print_insurance_values(v: Dict[str, Any]) -> None:
    """The policies as alternatives to the controls."""
    print(f"\n{'Insurance':<30}{'Status':<10}{'Premium':>12}{'Recovers':>12}{'Net':>12}{'P99 effect':>13}"
          f"{'Cost/P99':>10}")
    for p in v["policies"]:
        per = f"{p['cost_per_p99_reduction']:>10.3f}" if p["cost_per_p99_reduction"] is not None else f"{'-':>10}"
        print(f"{p['name'][:29]:<30}{p['status'].replace('_', ' ').lower():<10}{money(p['premium'])[-12:]:>12}"
              f"{money(p['expected_recovery'])[-12:]:>12}{money(p['net_benefit'])[-12:]:>12}"
              f"{money(p['p99_reduction'])[-13:]:>13}{per}")
        if p["replaces"]:
            print(f"    replaces {', '.join(p['replaces'])}")
    print("Cost/P99: what each krone off the total's P99 costs a year, net of what it recovers on average.")


def print_tree(nodes: List[Dict[str, Any]], indent: int = 0) -> None:
    for n in nodes:
        print("  " * indent + f"- {n['name']}  ({n.get('number') or n['id'][:8]})")
        print_tree(n["children"], indent + 1)


def _resolve_run(svc: RiskService, ref: str) -> str:
    """Accepts a run number ("17" or "#17") or an id."""
    ref = ref.lstrip("#")
    if ref.isdigit():
        for r in svc.list_runs(limit=100_000):
            if r["number"] == int(ref):
                return r["id"]
        raise NotFoundError(f"Run #{ref} not found.")
    return ref


TOKEN_VARIABLE = "RISKMESH_TOKEN"


def _sign_in(args, settings, svc: RiskService) -> None:
    """
    With login turned on ([auth] mode), the command line asks who it is, as the API does: with an API token in
    RISKMESH_TOKEN, or a user name (--user) and its password. The audit log then records that user alone, and the
    user's role decides what can be changed. Only while there is no administrator can the first one be made, or a
    backup be restored, without a login. `svc` is the workspace's own service, where its users are.
    """
    first = (args.command == "restore" or (args.command == "users" and args.users_command == "create-admin"))
    if settings.auth_mode == "none" or (first and not svc.has_admin()):
        return
    token = os.environ.get(TOKEN_VARIABLE)
    if token:
        user = svc.resolve_token(token)
        if user is None:
            raise AuthenticationError(f"The API token in {TOKEN_VARIABLE} is not valid (any more).")
        if args.user and args.user != user.username:
            raise AuthenticationError(f"The API token in {TOKEN_VARIABLE} belongs to '{user.username}', not to "
                                      f"'{args.user}'.")
    elif not settings.local_login:
        raise AuthenticationError(f"Login is on with single sign-on only: put an API token in {TOKEN_VARIABLE} (an "
                                  "administrator makes one).")
    elif not _terminal():
        raise AuthenticationError(f"Login is on: put an API token in {TOKEN_VARIABLE}, or run this in a terminal, "
                                  "where the password can be asked for.")
    else:
        name = args.user or bootstrap.default_user(settings)
        try:
            user = svc.authenticate(name, getpass.getpass(f"Password for {name}: "))
        except AuthenticationError as e:
            logging.getLogger("riskmesh.security").warning("Sign-in failed on the command line: user=%r", name[:100])
            raise AuthenticationError(f"{e} (Signing in as '{name}'; --user chooses another user.)") from e
    svc.act_as(user)
    own_password = args.command == "users" and args.users_command == "password" and args.username == user.username
    if own_password and token:
        svc.authenticate(user.username, getpass.getpass("Your current password: "))
    if own_password:
        svc.role = "admin"  # a user's own password is the user's to change
    elif args.command in ("users", "backup", "restore") or (
            args.command == "reference" and args.reference_command == "fetch"):
        svc.need_role("admin")


def _terminal() -> bool:
    return bool(sys.stdin and sys.stdin.isatty())


def _open(args, settings) -> RiskService:
    """The service of the workspace or sandbox, signed in when login is on."""
    parent = make_service(replace(settings, sandbox=None), actor=args.user, source="cli")
    try:
        _sign_in(args, settings, parent)
        if not settings.sandbox:
            return parent
        svc = bootstrap.open_sandbox(parent, settings, settings.sandbox, args.user, "cli")
    except BaseException:
        parent.repo.close()
        raise
    parent.repo.close()
    return svc


def _ask_password() -> str:
    first = getpass.getpass("Password (at least 10 characters): ")
    if getpass.getpass("Repeat password: ") != first:
        raise ValidationError("The passwords do not match.")
    return first


def _user_by_name(svc: RiskService, username: str):
    found = [u for u in svc.list_users() if u.username == username]
    if not found:
        raise NotFoundError(f"No user '{username}'.")
    return found[0]


def print_approximation(result: Dict[str, Any]) -> None:
    when = "after controls" if result["residual"] else "before controls"
    print(f"=== The total annual loss ({when}), {len(result['risks'])} risks: approximated from its mean and "
          "variance ===")
    cols = ("mean", "p50", "p90", "p95", "p99", "tvar99")
    print(f"{'':<14}" + "".join(f"{c.upper().replace('TVAR99', 'TVaR 99'):>14}" for c in cols))
    total = result["total"]
    rows = [("Lognormal", {**total["lognormal"], "mean": total["mean"]}),
            ("Gamma", {**total["gamma"], "mean": total["mean"]})]
    if result.get("monte_carlo"):
        rows.append(("Monte Carlo", result["monte_carlo"]))
    for label, row in rows:
        print(f"{label:<14}" + "".join(f"{row[c]:>14,.0f}" for c in cols))
    print(f"Standard deviation: {total['std']:,.0f}")
    print()
    print(f"{'Category':<24}{'Risks':>6}{'Mean':>14}{'P90 logn.':>14}{'P90 gamma':>14}{'P99 logn.':>14}"
          f"{'P99 gamma':>14}")
    for key, g in sorted(result.get("groups", {}).items(), key=lambda kv: -kv[1]["mean"]):
        print(f"{_plain(key)[:23]:<24}{g['risk_count']:>6}{g['mean']:>14,.0f}{g['lognormal']['p90']:>14,.0f}"
              f"{g['gamma']['p90']:>14,.0f}{g['lognormal']['p99']:>14,.0f}{g['gamma']['p99']:>14,.0f}")
    for note in result.get("notes", []):
        print(f"Note: {note}")


def print_heatmap(result: Dict[str, Any]) -> None:
    tail = result.get("tail")
    print(f"\n=== Quantitative heat map ({'after' if result['residual'] else 'before'} controls), "
          f"{len(result['points'])} risks ===")
    head = f"{'Risk':<32}{'Category':<18}{'Events/yr':>11}{'Per event':>13}{'Mean/event':>13}{'EAL':>13}"
    if tail:
        head += f"{'TVaR ' + format(tail['level'], 'g'):>13}"
    print(head)
    for p in result["points"]:
        row = (f"{_plain(p['name'])[:31]:<32}{_plain(p['category'] or '-')[:17]:<18}{p['events_per_year']:>11.3g}"
               f"{p['typical_event_loss']:>13,.0f}{p['mean_event_loss']:>13,.0f}{p['expected_annual_loss']:>13,.0f}")
        if tail:
            row += f"{p['tail_contribution']:>13,.0f}"
            if p.get("tail_std_error") is not None:
                row += f" +/- {p['tail_std_error']:,.0f}"
        print(row + ("" if p["on_map"] else "  (not on the map)"))
    if result["iso_lines"]:
        print("Lines of equal expected annual loss: "
              + ", ".join(heatmap.short_amount(line["value"]) for line in result["iso_lines"]))
    if tail:
        how = ("exact" if tail.get("engine") == "analytic"
               else f"Monte Carlo, {tail['n_trials']:,} years, seed {tail['seed']}")
        print(f"TVaR {tail['level']:g} of the total: {tail['tvar']:,.0f} ({how})")
        if tail.get("note"):
            print(f"Note: {tail['note']}")
    print("Per event = the median loss of one event; EAL = expected annual loss.")


def _overlap(args, svc) -> int:
    """riskmesh overlap: risks that may count twice, and giving a risk its scenarios."""
    if args.risk or args.scenarios:
        risk = _find(svc.list_risks(), args.risk) if args.risk else None
        if risk is None or not args.scenarios:
            print("Error: give an existing --risk and its --scenarios", file=sys.stderr)
            return 1
        svc.update_risk(risk.id, scenario_ids=[] if args.scenarios == ["-"] else args.scenarios)
        print(f"{_plain(risk.name)}: scenarios {', '.join(svc.get_risk(risk.id).scenario_ids) or '-'}")
    o = svc.scenario_overlap()

    def names(rows: List[Dict[str, Any]]) -> str:
        return "; ".join(f"{_plain(r['name'])} ({', '.join(_plain(s['id']) for s in r['scenarios'])})" for r in rows)

    for x in o["same_scenario"]:
        print(f"Same scenario {_plain(x['scenario']['id'])}: {names(x['risks'])}")
    for g in o["groups"]:
        keep = f", keep {_plain(g['keep'])}" if g["keep"] else ", no scenario to keep chosen"
        print(f"Group {_plain(g['group'])} ({_plain(g['label'])}{keep}): {names(g['risks'])}")
    for r in o["unknown"]:
        print(f"Not in any reference data: {names([r])}")
    if not o["same_scenario"] and not o["groups"]:
        print(f"No risks may describe the same loss ({o['linked_risks']} risks have scenarios"
              + ("" if o["reference_data"] else "; there is no reference data with scenarios") + ").")
    return 0


def _plain(text: Any) -> str:
    """Text from a file without control characters, which a terminal could act on."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def _print_reference(d: Dict[str, Any]) -> None:
    print(_plain(f"{d['name']}: {d['type_label']}, data from {d['date']}"
                 + (f", version {d['version']}" if d["version"] else "")))
    for item in d["summary"]:
        print(_plain(f"  {item['label']}: {item['value']}"))
    for title, messages, more in (("ERROR", d["errors"], d["more_errors"]), ("Warning", d["warnings"], d["more_warnings"]),
                                  ("Note", d["notes"], 0)):
        for text in messages:
            print(_plain(f"{title}: {text}"))
        if more:
            print(f"{title}: and {more} more")
    if d["changes"]:
        before = d["changes"]["compared_with"]
        print(f"Compared with no. {before['number']} ({before['date']}):")
        for what in ("added", "removed", "changed"):
            part = d["changes"][what]
            names = ", ".join(part["names"][:10]) + (" ..." if part["count"] > 10 else "")
            print(_plain(f"  {part['count']} {what}" + (f": {names}" if names else "")))


def _excel(args, svc: RiskService) -> int:
    import hashlib
    if args.excel_command == "export":
        customer_id = None
        if getattr(args, "customer", None):
            cust = _find(svc.list_customers(), args.customer)
            if not cust:
                print(f"Error: no customer called {args.customer!r}", file=sys.stderr)
                return 1
            customer_id = cust.id
        if args.internal_analysis and not customer_id:
            print("Error: --internal-analysis needs --customer", file=sys.stderr)
            return 1
        if customer_id and not args.internal_analysis:
            content, what = svc.export_customer_workbook(customer_id), " (for the customer; read it before you send it)"
        else:
            content = svc.export_excel(internal_analysis_for=customer_id)
            what = " (INTERNAL: do not send it to the customer)" if customer_id else ""
        with open(args.file, "wb") as f:
            f.write(content)
        print(f"Workbook written to {args.file}{what}")
        return 0
    content = files.read_at_most(args.file, files.MAX_UPLOAD_BYTES)
    preview = svc.import_excel(content, replace=args.replace, dry_run=True)
    print(f"{'Sheet':<16}{'new':>6}{'changed':>9}{'same':>7}{'removed':>9}")
    for kind, c in preview["changes"].items():
        print(f"{kind.replace('_', ' '):<16}{c['created']:>6}{c['updated']:>9}{c['unchanged']:>7}{c['removed']:>9}")
    total = sum(c["created"] + c["updated"] + c["removed"] for c in preview["changes"].values())
    if args.dry_run or not total:
        print("Nothing changed." if not total else "Dry run: nothing stored.")
        return 0
    if not args.yes and input(f"Store these {total} changes? [y/N] ").strip().lower() not in ("y", "yes", "j", "ja"):
        print("Cancelled.")
        return 1
    with svc.context(source=f"excel:sha256:{hashlib.sha256(content).hexdigest()}"):
        svc.import_excel(content, replace=args.replace)
    print("Stored (recorded in the audit log).")
    return 0


def _customer_release(args, svc: RiskService, cust) -> int:
    releases = svc.customer_releases(cust.id)
    newest = releases[0] if releases else None
    if args.action == "list":
        for r in releases:
            print(f"{r.number:>3}  {r.status:<10} prepared {(r.created_at or '')[:16]} by {r.prepared_by}"
                  + (f", released {r.released_at[:16]} by {r.released_by}" if r.released_at else "")
                  + (f", withdrawn: {r.reason}" if r.reason else ""))
        if not releases:
            print(f"Nothing has been prepared for {cust.name}.")
        return 0
    if args.action == "prepare":
        r = svc.prepare_customer_release(cust.id, args.leave_out or ())
        print(f"Draft {r.number} for {cust.name} is stored. Read it before you publish it:  riskmesh third-party "
              f"release read \"{cust.name}\" --file report.docx")
        return 0
    if newest is None:
        print(f"Error: nothing has been prepared for {cust.name}", file=sys.stderr)
        return 1
    if args.action == "read":
        suffix = os.path.splitext(args.file or "")[1].lower()
        if suffix not in (".docx", ".html", ".htm"):
            print("Error: --file must end in .docx (Word) or .html (a page to print)", file=sys.stderr)
            return 1
        content = (svc.customer_release_docx(newest.id, args.language) if suffix == ".docx" else
                   svc.customer_release_html(newest.id, args.language).encode("utf-8"))
        with open(args.file, "wb") as f:
            f.write(content)
        print(f"Report {newest.number} ({newest.status}) for {cust.name} written to {args.file}")
    elif args.action == "publish":
        r = svc.release_customer_report(newest.id)
        print(f"{cust.name} can fetch report {r.number} with its token.")
    else:
        current = svc.current_customer_release(cust.id)
        if current is None:
            print(f"Error: {cust.name} can fetch nothing now", file=sys.stderr)
            return 1
        svc.withdraw_customer_release(current.id, args.reason or "")
        print(f"Report {current.number} is withdrawn: {cust.name} can fetch nothing until another is published.")
    return 0


def _customer_token(args, svc: RiskService, cust) -> int:
    svc.need_role("admin")
    tokens = svc.customer_tokens(cust.id)
    if args.action == "create":
        token, record = svc.issue_customer_token(cust.id, args.name, args.days)
        print(f"Token for {cust.name} ('{record.name}', expires {(record.expires_at or '')[:10]}):")
        print(token)
        print("Store it now - it cannot be shown again. It only opens /api/customer-report, .html and .docx, and "
              "only when RiskMesh runs with a login. Send it as:  Authorization: Bearer <token>")
    elif args.action == "list":
        for t in tokens:
            print(f"{t.name:<30} {'revoked' if t.revoked else 'expires ' + (t.expires_at or '')[:10]:<20} "
                  f"last used {(t.last_used_at or 'never')[:16]}")
        if not tokens:
            print(f"{cust.name} has no tokens.")
    else:
        hits = [t for t in tokens if not t.revoked and (not args.name or t.name == args.name)]
        if not hits or (len(hits) > 1 and not args.name):
            print("Error: " + ("no working token to revoke" if not hits else
                               "the customer has several tokens: say which with --name"), file=sys.stderr)
            return 1
        for t in hits:
            svc.revoke_customer_token(t.id)
        print(f"{len(hits)} token(s) revoked.")
    return 0


def _find(items, name: str):
    hits = [x for x in items if x.id == name or x.name.lower() == name.lower()]
    return hits[0] if hits else None


def print_non_monetary(nm: Dict[str, Any]) -> None:
    """The amounts to avoid consequences that are not money: always apart from the economic loss."""
    print(f"\nNot money: willingness to pay to avoid it, {'after' if nm.get('residual', True) else 'before'} controls")
    if "economic_expected_annual" in nm:
        print(f"  Economic expected annual loss   {money(nm['economic_expected_annual'])}")
    print(f"  Not money, expected per year    {money(nm['expected_annual'])}")
    if "total_expected_annual" in nm:
        print(f"  Total including not money       {money(nm['total_expected_annual'])}")
    for x in nm["by_scale"]:
        print(f"    {_plain(x['name'])[:28]:<30}{money(x['expected_annual'])}")
    for r in nm["by_risk"]:
        print(f"    {_plain(r['name'])[:28]:<30}{money(r['expected_annual'])}  "
              + "; ".join(f"{_plain(c['scale'])} level {c['level']} @ {c['probability']:.0%}"
                          for c in r["consequences"]))
    print(f"  {nm['note']}")


def _accountability(args, svc: RiskService) -> int:
    """riskmesh owners / scales / non-monetary."""
    if args.command == "non-monetary":
        print_non_monetary(svc.non_monetary_report(residual=not args.inherent))
        return 0
    if args.command == "scales":
        if args.add:
            if not args.levels or args.base is None or args.factor is None:
                print("Error: --add needs --levels, --base and --factor", file=sys.stderr)
                return 1
            svc.create_consequence_scale(args.add, args.levels, args.base, args.factor)
        for sc in svc.list_consequence_scales():
            print(f"\n{_plain(sc.name)} (level 1: {money(sc.base_amount).strip()}, x{sc.factor:g} per level)")
            for x in svc.scale_view(sc)["amounts"]:
                print(f"  {x['level']:>2}  {money(x['amount'])}  {_plain(x['description'])}")
        return 0
    if args.risk:
        risk = _find(svc.list_risks(), args.risk)
        if risk is None:
            print(f"Error: no risk called {args.risk!r}", file=sys.stderr)
            return 1
        if args.set:
            dim = _find(svc.list_org_dimensions(), args.set[0])
            person = _find(svc.list_persons(), args.set[1]) if args.set[1] != "-" else None
            if dim is None or (person is None and args.set[1] != "-"):
                print("Error: no such dimension or person", file=sys.stderr)
                return 1
            svc.set_structure_owner(risk.id, dim.id, person.id if person else None)
        for o in svc.risk_owners(risk.id)["owners"]:
            if o["person"]:
                who = o["person"]
            elif o["candidates"]:
                who = ", ".join(str(c["name"]) for c in o["candidates"]) + " (owned twice)"
            else:
                who = "(no owner)"
            via = {"risk": "named on the risk", "unit": f"risk owner of {o['via']}",
                   "value": f"owner of {o['via']}"}.get(o["source"] or "", "")
            print(f"{_plain(o['structure'])[:23]:<24}{_plain(who)[:39]:<40}{_plain(via)}")
        return 0
    overview = svc.accountability_overview()
    for row in overview["structures"]:
        print(f"\n{_plain(row['structure'])}: {row['owned']} of {row['risks']} risks have one owner")
        for r in row["without_owner"]:
            print(f"  no owner     {_plain(r['name'])}")
        for r in row["owned_twice"]:
            print(f"  owned twice  {_plain(r['name'])}: " + ", ".join(_plain(p["name"]) for p in r["owners"]))
    if overview["complete"]:
        print("\nEvery risk has exactly one owner in each structure.")
    return 0 if overview["complete"] else 2


def _organisation(args, svc: RiskService) -> int:
    cmd = args.org_command
    if cmd == "show":
        view = svc.organisation_as_of(args.date)
        if not view["complete"]:
            print(f"Nothing is known before {view['known_since']}, when the history was started, "
                  "about units that are older than that.")
        print_tree(view["tree"])
    elif cmd == "history":
        if args.unit:
            h = svc.unit_history(args.unit)
            state = " (deleted)" if h["deleted"] else f" (closed {h['closed_on']})" if h["closed_on"] else ""
            print(f"{h['number']}  {h['name']}{state}")
            for label, units in (("Came from", h["came_from"]), ("Became", h["became"])):
                if units:
                    print(f"  {label}: " + ", ".join(f"{u['number']} {u['name']}" for u in units))
            history = h["events"]
        else:
            history = svc.organisation_history()
        for e in history:
            if e["successors"]:
                text = " + ".join(str(u["name"]) for u in e["predecessors"]) + " -> " + \
                    " + ".join(str(u["name"]) for u in e["successors"])
            else:
                text = ", ".join(f"{u['before']} -> {u['name']}" if u["before"] and u["before"] != u["name"]
                                 else str(u["name"]) for u in e["units"])
            print(f"{e['effective_date']}  {e['event_type'].lower():<12}{text}"
                  + (f"  ({e['note']})" if e["note"] else ""))
    elif cmd == "close":
        unit = svc.close_business_unit(svc.find_unit(args.unit), args.date, args.note)
        print(f"{unit.number} {unit.name} is closed from {unit.closed_on}.")
    elif cmd == "plan":
        ids = [svc.find_unit(u) for u in args.units]
        plan = svc.plan_reorganisation(ids)
        template = {
            "_help": "Fill in successors: an existing unit {\"id\": ...} or a new one {\"key\": \"a\", \"name\": ..., "
                     "\"parent_id\": ...}, each with \"risk_owner_id\" and \"delegate_ids\" (null and [] for nobody), "
                     "and \"dimension_node_ids\" if a unit belongs to the matrix. "
                     "Give every item a successor (its id or key) in assignments, or set default for the rest.",
            "_units": plan["units"], "_items": plan["items"], "predecessor_ids": ids, "successors": [],
            "assignments": {x["id"]: None for x in plan["items"]}, "default": None}
        with open(args.out, "x", encoding="utf-8") as plan_file:
            json.dump(template, plan_file, indent=2, ensure_ascii=False)
        print(f"Wrote {args.out} with {len(plan['items'])} items to place. "
              f"Fill it in and run: riskmesh org reorganise {args.out}")
    elif cmd == "reorganise":
        with open(args.file, encoding="utf-8") as plan_file:
            filled = json.load(plan_file)
        done = svc.reorganise(filled["predecessor_ids"], filled["successors"],
                              {i: t for i, t in (filled.get("assignments") or {}).items() if t},
                              filled.get("default"), args.date, args.note)
        ev = done["event"]
        print(f"{ev['event_type'].lower()} from {ev['effective_date']}: "
              + " + ".join(f"{u['number']} {u['name']}" for u in ev["predecessors"]) + " -> "
              + " + ".join(f"{u['number']} {u['name']}" for u in ev["successors"])
              + f". {len(done['moved'])} items moved.")
    elif cmd == "place":
        risk = _find(svc.list_risks(), args.risk)
        if risk is None:
            print(f"Error: no risk called {args.risk!r}", file=sys.stderr)
            return 1
        by_id = {d.id: d for d in svc.list_org_dimensions()}
        if args.remove:
            dim = _find(list(by_id.values()), args.remove)
            if dim is None:
                print(f"Error: no dimension called {args.remove!r}", file=sys.stderr)
                return 1
            keep = [n.id for n in svc.list_org_nodes() if n.id in risk.dimension_node_ids and n.dimension_id != dim.id]
            svc.update_risk(risk.id, dimension_node_ids=keep)
            print(f"'{_plain(risk.name)}' now follows its unit in {_plain(dim.name)}.")
            return 0
        if not args.value:
            print("Error: give a value, or --remove DIMENSION", file=sys.stderr)
            return 1
        wanted = args.value.split("/", 1)
        hits = [n for n in svc.list_org_nodes() if n.name.lower() == wanted[-1].strip().lower()
                and (len(wanted) == 1 or by_id[n.dimension_id].name.lower() == wanted[0].strip().lower())]
        if len(hits) != 1:
            print(f"Error: {'no' if not hits else 'more than one'} value called {args.value!r}"
                  + ("; write it as DIMENSION/VALUE" if hits else ""), file=sys.stderr)
            return 1
        node = hits[0]
        others = {n.id: n for n in svc.list_org_nodes()}
        keep = [i for i in risk.dimension_node_ids if i in others and others[i].dimension_id != node.dimension_id]
        svc.update_risk(risk.id, dimension_node_ids=[*keep, node.id])
        print(f"'{_plain(risk.name)}' is placed in {_plain(by_id[node.dimension_id].name)}: {_plain(node.name)}.")
    else:
        dims = svc.list_org_dimensions()
        if args.dimension:
            hit = _find(dims, args.dimension)
            if hit is None:
                print(f"Error: no dimension called {args.dimension!r}", file=sys.stderr)
                return 1
            dims = [hit]
        for dim in dims:
            o = svc.dimension_overview(dim.id, dependence=getattr(args, "dependence", "auto"))
            print(f"\n{o['name']:<32}{'Risks':>6}{'Expected':>15}{'P80':>15}{'P99':>15}  (with everything below)")
            for n in o["nodes"]:
                f = n["rolled_up"]
                print(f"{n['name'][:31]:<32}{f['risk_count']:>6} {money(f['mean'])} {money(f['p80'])} {money(f['p99'])}")
                if n["placed_risks"]:
                    print("    placed here: " + ", ".join(_plain(r["name"]) for r in n["placed_risks"]))
            for label, f in (("Not assigned", o["unassigned"]), ("Total", o["total"])):
                print(f"{label:<32}{f['risk_count']:>6} {money(f['mean'])} {money(f['p80'])} {money(f['p99'])}")
            print(o["note"])
            if o["shared_risks"]:
                print(f"{o['shared_risks']} risks are shared by several values; each counts once in the total.")
        if not dims:
            print("No dimensions yet.")
    return 0


def _lost_effects(args, svc: RiskService) -> int:
    choice = args.add or args.included
    if choice:
        control, risk = _find(svc.list_controls(), choice[0]), _find(svc.list_risks(), choice[1])
        if control is None or risk is None:
            print(f"Error: no {'control' if control is None else 'risk'} called "
                  f"{choice[0] if control is None else choice[1]!r}", file=sys.stderr)
            return 1
        svc.resolve_lost_effect(control.id, risk.id, apply=bool(args.add))
        print("Recorded in the audit log.")
        return 0
    rows = svc.lost_control_effects()
    if not rows:
        print("No lost effects found in the audit log.")
        return 0
    print("These controls were marked as implemented, but their effect on the risk was lost. Nothing changes "
          "until you decide each one.")
    print(f"\n{'Control -> risk (own loss after controls)':<58}{'Now':>14} ->{'with effect':>14}")
    for row in rows:
        with_effect = money(row["expected_loss_with_effect"]) if not row["problem"] else f"{'-':>14}"
        print(f"{(row['control'] + ' -> ' + row['risk'])[:57]:<58}{money(row['expected_loss_now'])} ->{with_effect}")
        if row["problem"]:
            print(f"    {row['problem']}")
        if row["reassessed_since"]:
            print("    The risk was assessed again since, so the control may already be included.")
    print('\nriskmesh lost-effects --add "<control>" "<risk>"        add the effect\n'
          'riskmesh lost-effects --included "<control>" "<risk>"   the assessment already includes it')
    return 0


def _residual_check(args, svc: RiskService) -> int:
    if args.explain:
        name, why = args.explain
        risk = _find(svc.list_risks(), name)
        if risk is None:
            print(f"Error: no risk called {name!r}", file=sys.stderr)
            return 1
        svc.explain_residual(risk.id, why)
        print(f"Explained: '{risk.name}'. The figures are unchanged; the explanation holds while they are.")
        return 0
    for name, before in ((args.before, True), (args.included, False)):
        if name:
            risk = _find(svc.list_risks(), name)
            if risk is None:
                print(f"Error: no risk called {name!r}", file=sys.stderr)
                return 1
            if before:
                controls: List[Dict[str, Any]] = next((r["controls"] for r in svc.uncounted_controls() if r["risk_id"] == risk.id), [])
                svc.count_controls(risk.id)
                waiting = [c["name"] for c in controls if not c["counts"]]
                if len(waiting) < len(controls):
                    print(f"The controls' effect is built into the estimate after controls of '{risk.name}'.")
                else:
                    print(f"Noted: the estimate of '{risk.name}' is from before its controls. No figure changed.")
                if waiting:
                    print(f"Not counted until AssuranceMesh concludes that they work: {', '.join(waiting)}.")
            else:
                svc.controls_in_estimate(risk.id)
                print(f"Noted: the estimate of '{risk.name}' was made with its controls in place. No figure changed.")
            return 0
    rows = svc.residual_consistency(args.tolerance)
    uncounted = [r for r in svc.uncounted_controls() if not r["said"]]
    if uncounted:
        print_uncounted(uncounted)
        print('  riskmesh residual-check --before "<risk>"     the estimate is the loss before the controls: count them'
              '\n  riskmesh residual-check --included "<risk>"   it was made with the controls in place\n')
        if not rows:
            return 0
    if not rows:
        print("The estimates after controls agree with the implemented controls.")
        return 0
    print("These risks' estimates after controls do not match their implemented controls. Nothing changes: "
          "assess them again, or correct the controls.")
    print(f"\n{'Risk':<40}{'Before':>14}{'After':>14}{'Controls imply':>16}")
    for row in rows:
        print(f"{row['risk'][:39]:<40}{money(row['before_controls'])}{money(row['after_controls'])}"
              f"{money(row['implied_by_controls'])}  ")
        print(f"    {row['explanation']}")
        if row["explained"]:
            print(f"    Explained by {row['explained']['by']} on {row['explained']['date']}: "
                  f"{row['explained']['reason']}")
    print('\nriskmesh residual-check --explain "<risk>" "<why>"   when the estimate stands')
    return 0


def print_uncounted(rows: List[Dict[str, Any]]) -> None:
    """Risks where the same figure before and after does not mean that the controls remove nothing."""
    if not rows:
        return
    print("NOT COUNTED: these risks have one estimate, and nobody has said whether it is from before or after their "
          "controls. Until then the effect of the controls is not in the figures.")
    for r in rows[:20]:
        print(f"  {r['risk'][:40]:<41}{money(r['estimate'])}  with the controls counted {money(r['with_controls']).strip()}"
              f"  ({', '.join(c['name'] for c in r['controls'])})")
    if len(rows) > 20:
        print(f"  and {len(rows) - 20} more")


def _unproven_effects(args, svc: RiskService) -> int:
    """The implemented controls that are not concluded effective, and overrides (services/effectiveness.py)."""
    from ..services.effectiveness import DOUBT, STATE
    named = args.override or args.withdraw
    if named:
        found = [c for c in svc.list_controls() if named in (c.id, c.name)]
        if len(found) != 1:
            raise ValidationError(f"{'No' if not found else 'More than one'} control is called {named!r}.")
        if args.override:
            done = svc.set_assurance_override(found[0].id, args.reason or "", args.until or "")
            print(f"The effect of '{_plain(done.name)}' counts until {done.assurance_override['expires']}.")
        else:
            svc.withdraw_assurance_override(found[0].id)
            print(f"The effect of '{_plain(found[0].name)}' counts 0% again.")
        return 0
    if args.apply:
        for x in svc.follow_assurance():
            print(f"{_plain(x['name'])}: {STATE[x['state']].lower() if x['state'] else 'no longer in place'}, counts "
                  f"{x['factor'] or 0:.0%}")
    found_ = svc.unproven_effects(svc.find_unit(args.unit) if args.unit else None)
    if args.json:
        print(json.dumps(found_, indent=2, ensure_ascii=False))
        return 0

    def remarks(c: Dict[str, Any]) -> List[str]:
        places = [f"not assessed in {', '.join(c['not_assessed_in'])}"] if c["not_assessed_in"] else []
        return [DOUBT.get(d, d.replace("_", " ").lower()) for d in dict.fromkeys([*c["why"], *c["doubts"]])] + places
    for c in found_["controls"]:
        about = " ".join(x for x in (c["assessed_on"], f"in {c['place']}" if c["place"] else None) if x)
        print(f"{_plain(c['name'])}: {STATE[c['state']].lower()}" + (f" ({_plain(about)})" if about else "")
              + ("" if c["counts"] else ", counts 0%"))
        for text in remarks(c):
            print(f"  {_plain(text)}")
        if "PROOF_OLD" in c["why"]:
            print(f"  the last proof that it ran is from {c['proven_until'] or 'an unknown day'}")
        if c["taken_out"]:
            print(f"  taken out of: {_plain(', '.join(c['taken_out']))}")
        if c["driver_taken_back"]:
            print(f"  the driver is as it was without it: {_plain(c['driver_taken_back'])}")
        o = c["override"]
        if o:
            print(f"  counts until {o['expires']}: {_plain(o['reason'])} ({_plain(o['by'])}, {o['date']})")
        for r in c["risks"]:
            print(f"  {_plain(r['name'])[:40]:<41}{money(r['eal'])}  without the effect {money(r['eal_without']).strip()}"
                  + ("" if o else "  (still in the estimate: assess the risk again)"))
        if c["driver"] and not o:
            print(f"  still in the level of the driver '{_plain(c['driver']['name'])}', which was set since: set it by hand")
    work = found_["if_they_work"]
    if work:
        print("\nIf those that count 0% did work, the expected loss a year would be lower by:")
        for x in work["by_state"]:
            print(f"  {STATE[x['state']]:<20}{len(x['controls']):>4} controls{money(x['lower'])}")
        print(f"  {'All together':<20}{'':>13}{money(work['lower'])}")
    t = found_["total"]
    if t:
        print(f"\nAll the risks: expected loss a year {money(t['eal']).strip()}, without the effects still in it "
              f"{money(t['eal_without']).strip()}. P99 {money(t['p99']).strip()}, without {money(t['p99_without']).strip()}.")
        print(found_["note"])
    if not found_["controls"]:
        print("Every control whose effect counts in the figures is concluded effective, or no conclusions are known.")
    for c in found_["in_doubt"]:
        print(f"Look again: {_plain(c['name'])} counts, but " + "; ".join(map(_plain, remarks(c))) + ".")
    if found_["not_known"]:
        print(f"Their conclusions have not been read, so they count as before: {_plain(', '.join(found_['not_known']))}.")
    if found_["due"]:
        print(f"Out of date since the figures were made: {_plain(', '.join(x['name'] for x in found_['due']))}. Bring the "
              "figures up to date with `riskmesh sync` or `riskmesh unproven-effects --apply`.")
    return 0


def print_contradicted(rows: List[Dict[str, Any]]) -> None:
    """The estimates after controls that the figures just shown rest on although the controls contradict them."""
    if not rows:
        return
    names = ", ".join(r["risk"] for r in rows[:5]) + (f" and {len(rows) - 5} more" if len(rows) > 5 else "")
    print(f"NOTE: the implemented controls contradict the estimate after controls of {names}, and nobody has "
          "explained it. The figures above rest on it (riskmesh residual-check).")


def _third_party(args, svc: RiskService) -> int:
    cmd = args.tp_command
    if cmd == "overview":
        o = svc.third_party_overview()
        t = o["totals"]
        print(f"{t['suppliers']} suppliers, {t['services']} services, {t['customers']} customers "
              f"({t['regulated_customers']} regulated, {t['critical_function_customers']} with a critical function)")
        print(f"\n{'Supplier':<28}{'Tier':<11}{'Services':>9}{'Customers':>10}{'Contract value':>16}  Regulations")
        for x in o["suppliers"]:
            regs = ", ".join(f"{k} {v}" for k, v in x["by_regulation"].items())
            print(f"{x['name'][:27]:<28}{x['tier']:<11}{x['service_count']:>9}{x['customer_count']:>10}"
                  f"{money(x['contract_value'])}  {regs}")
        print(f"\n{'Service':<28}{'Criticality':<12}{'Suppliers':>10}{'Customers':>10}{'Contract value':>16}  Notify within")
        for x in o["services"]:
            h = x["shortest_notification_hours"]
            print(f"{x['name'][:27]:<28}{x['criticality']:<12}{x['supplier_count']:>10}{x['customer_count']:>10}"
                  f"{money(x['contract_value'])}  {'' if h is None else f'{h:g} h'}")
    elif cmd == "report":
        cust = _find(svc.list_customers(), args.customer)
        if not cust:
            print(f"Error: no customer called {args.customer!r}", file=sys.stderr)
            return 1
        suffix = os.path.splitext(args.file)[1].lower()
        if suffix not in (".docx", ".html", ".htm"):
            print("Error: the file must end in .docx (Word) or .html (a page to print)", file=sys.stderr)
            return 1
        content = (svc.customer_report_docx(cust.id, args.language) if suffix == ".docx" else
                   svc.customer_report_html(cust.id, args.language).encode("utf-8"))
        with open(args.file, "wb") as f:
            f.write(content)
        print(f"Assurance report for {cust.name} written to {args.file} (read it before you send it)")
    elif cmd in ("release", "token"):
        cust = _find(svc.list_customers(), args.customer)
        if not cust:
            print(f"Error: no customer called {args.customer!r}", file=sys.stderr)
            return 1
        return _customer_release(args, svc, cust) if cmd == "release" else _customer_token(args, svc, cust)
    elif cmd == "dora":
        cust = _find(svc.list_customers(), args.customer)
        if not cust:
            print(f"Error: no customer called {args.customer!r}", file=sys.stderr)
            return 1
        x = svc.dora_extract(cust.id)
        p = x["provider"]
        print(f"DORA register information for {cust.name} - provider {p['name']} (LEI {p['lei'] or 'missing'})")
        print(f"\n{'Rank':<6}{'Provider':<28}{'LEI / company no.':<24}{'Country':<9}Serves")
        for r in x["supply_chain"]:
            prov: Dict[str, Any] = next((q for q in x["providers"] if q["name"] == r["provider"]), {})
            ident = r["lei"] or prov.get("company_number") or "-"
            print(f"{r['rank']:<6}{r['provider'][:27]:<28}{ident:<24}{prov.get('country') or '-':<9}"
                  f"{r['recipient']}  ({r['service']})")
        if x["gaps"]:
            print("\nStill missing:")
            for gap in x["gaps"]:
                print(f"  - {gap}")
        if args.xlsx:
            with open(args.xlsx, "wb") as out_file:
                out_file.write(svc.export_dora_extract(cust.id))
            print(f"\nWorkbook written to {args.xlsx}")
    elif cmd == "findings":
        for finding in svc.third_party_findings():
            print(f"{finding['severity'].upper():<7}{finding['entity_type']:<10}{finding['name'][:30]:<31}"
                  f"{finding['finding']}")
    elif cmd == "exposure":
        sup, ser = _find(svc.list_suppliers(), args.name), _find(svc.list_services(), args.name)
        if not sup and not ser:
            print(f"Error: no supplier or service called {args.name!r}", file=sys.stderr)
            return 1
        e = svc.supplier_exposure(sup.id) if sup else svc.service_exposure(ser.id)
        print(f"If {(sup or ser).name} fails: {e['customer_count']} customers, contract value"
              f"{money(e['contract_value'])}, {e['critical_function_customers']} with a critical function")
        if e["shortest_notification_hours"] is not None:
            print(f"Shortest notification deadline: {e['shortest_notification_hours']:g} hours")
        for x in e.get("via_suppliers", []):
            print(f"  via supplier   {x['name']} ({'subcontractor' if x['distance'] == 1 else 'further up the chain'})")
        for x in e.get("services", []):
            print(f"  service        {x['name']} ({x['criticality']})")
        for x in e.get("suppliers", []):
            level = "direct" if x["depth"] == 1 else f"level {x['depth']}"
            print(f"  depends on     {x['name']} ({x['tier']}, {level})")
        for c in e["customers"]:
            print(f"  customer       {c['name']} {', '.join(c['regulations'])}")
    elif cmd == "stress":
        sup, ser = _find(svc.list_suppliers(), args.name), _find(svc.list_services(), args.name)
        if not sup and not ser:
            print(f"Error: no supplier or service called {args.name!r}", file=sys.stderr)
            return 1
        st = svc.stress_test(args.hours, supplier_id=sup.id if sup else None, service_id=ser.id if ser else None)
        print(f"{st['source']['name']} down for {args.hours:g} hours: total{money(st['total'])}")
        for row in st["costs"]:
            what = "own cost" if row["kind"] == "service" else "penalty"
            print(f"  {what:<9} {row['name'][:30]:<31}{money(row['loss'])}")
        for x in st.get("failing_over", []):
            print(f"  fails over {x['name']} (down {x['failover_hours']:g} hours while it switches)")
        if st["total_if_failover_fails"] is not None:
            print(f"  if no failover works:{money(st['total_if_failover_fails'])}")
        if st["notify_within"]:
            print("  To be told, from when we find out: "
                  + ", ".join(f"{x['customer']} within {x['hours']:g} hours" for x in st["notify_within"]))
        if st["customers_without_penalty_terms"]:
            print("  No penalty terms registered for: " + ", ".join(st["customers_without_penalty_terms"]))
    elif cmd == "concentration":
        print_supplier_concentration(svc.supplier_concentration(args.hours))
    elif cmd == "tolerance":
        print_impact_tolerance(svc.impact_tolerance(residual=not args.inherent))
    elif cmd == "customer":
        c = _find(svc.list_customers(), args.name)
        if not c:
            print(f"Error: no customer called {args.name!r}", file=sys.stderr)
            return 1
        p = svc.customer_profile(c.id)
        print(f"{c.name}  {c.sector or ''}  {', '.join(c.regulations)}"
              + ("  (critical function)" if c.critical_function else ""))
        for x in p["services"]:
            print(f"  service        {x['name']} ({x['criticality']}, RTO {x['rto_hours'] if x['rto_hours'] is not None else '?'} h)")
        for x in p["suppliers"]:
            print(f"  supplier       {x['name']} ({x['tier']}, {'direct' if x['depth'] == 1 else 'fourth party'}, "
                  f"{x['country'] or '?'})")
        for r in p["risks"]:
            print(f"  risk           {r['name']} ({r['level']}, expected loss{money(r['expected_annual_loss'])})")
        for f in p["findings"]:
            print(f"  {f['severity'].upper():<7}        {f['name']}: {f['finding']}")
    return 0


def _period(args, svc: RiskService) -> int:
    cmd = args.period_command
    if cmd == "prepare":
        run = _prepare_closing(svc)
        print(f"Ready: run #{run.number}, {run.report['residual']['n_trials']:,} simulated years before and after "
              "controls; the analytic engine agrees.")
        _print_uncertain(run)
    elif cmd == "close":
        svc.check_period_can_close(args.key)
        if args.reason and args.accept is None:
            print("Error: --reason is only used with --accept", file=sys.stderr)
            return 1
        run = _prepare_closing(svc)
        uncertain = run.report["closing"]["uncertain"]
        accept = None
        if args.accept is not None:
            if args.accept != run.number:
                print(f"Error: run #{args.accept} does not fit the data as it is now; the current one is "
                      f"#{run.number}. Look at its figures first.", file=sys.stderr)
                _print_uncertain(run)
                return 1
            accept = {"run_id": run.id, "figures": [u["id"] for u in uncertain], "reason": args.reason}
        elif uncertain:
            _print_uncertain(run)
            return 1
        p = svc.close_period(args.key, args.note, accept, prepare=False)
        print(f"Closed {p.key} ({p.start} – {p.end}); figures frozen" + (", audit chain anchored" if p.anchor_id else ""))
    elif cmd == "reopen":
        p = svc.reopen_period(args.key, args.reason)
        print(f"Reopened {p.key}; the figures of closing {len(p.versions)} are kept")
    elif cmd == "list":
        details = svc.period_details()
        for p in svc.list_periods():
            d = details.get(p.key, {"method": None, "accepted": [], "uncertain_count": None})
            total = svc.period_facts(p.key, "total")
            eal = money(total[0].eal_residual or 0.0).strip() if total else "–"
            print(f"{p.key:<9} {p.status:<7} {(p.closed_at or '')[:10]}  {p.closed_by or '':<12} expected loss {eal}"
                  + (f"  after insurance {money(total[0].eal_net or 0.0).strip()}" if total and total[0].premium else "")
                  + (f"  [{d['method']}]" if d["method"] else "")
                  + ("  UNCERTAIN FIGURES ACCEPTED" if d["accepted"] else "")
                  + (f"  {d['uncertain_count']} uncertain figures" if d.get("uncertain_count") else "")
                  + ("  (uncertainty not known)" if d["method"] and d.get("uncertain_count") is None else "")
                  + (f"  ({p.note})" if p.note else ""))
            for remark in d.get("remarks", []):
                print(f"          {remark}")
            for a in d["accepted"]:
                print(f"          by {a['by']}: {a['reason']}")
    elif cmd == "compare":
        c = svc.compare_periods(args.a, args.b)
        b = c["bridge"]
        print(f"Expected annual loss (after controls) {c['a']} -> {c['b']}")
        for label, key in (("Start", "start"), ("+ new risks", "new_risks"), ("- removed risks", "removed_risks"),
                           ("+/- changed estimates", "changed_estimates"), ("+/- controls", "controls"),
                           ("End", "end")):
            print(f"  {label:<24}{money(b[key])}")
        p99, split = c["total"]["p99"], c["total"].get("p99_split")
        words = {True: " (uncertain)", False: "", None: " (uncertainty not known)"}
        marks = {s: words[c["total"]["p99_uncertain"][s]] for s in ("a", "b")}
        print(f"\nTotal P99 {c['a']} ({c['method']['a']}) -> {c['b']} ({c['method']['b']}): "
              f"{money(p99['a'] or 0).strip()}{marks['a']} -> {money(p99['b'] or 0).strip()}{marks['b']}")
        net = c["total"]["p99_net"]
        if c["total"]["premium"]["a"] or c["total"]["premium"]["b"]:
            shown = [money(net[s]).strip() if net[s] is not None else "not known" for s in ("a", "b")]
            print(f"  after insurance        {shown[0]} -> {shown[1]}")
        if split:
            print(f"  change in the risk     {money(split['risk'])}\n  change of method       {money(split['method'])}")
        if c["method"]["note"]:
            print(f"  {c['method']['note']}")
        for key, remarks in c["remarks"].items():
            for remark in remarks:
                print(f"  {key}: {remark}")
        print(f"\n{'Risk':<30}{'Status':<10}{c['a']:>14}{c['b']:>14}{'Change':>14}")
        for r in c["risks"]:
            e = r["eal_residual"]
            print(f"{r['name'][:29]:<30}{r['status']:<10}{money(e['a'] or 0)}{money(e['b'] or 0)}{money(e['change'])}")
    elif cmd == "trend":
        for row in svc.trend(args.metric, args.level, args.entity):
            print(f"{row['period']:<9} {money(row['value']) if row['value'] is not None else '–'}"
                  + (f"  (99.9%: {_limits(row['interval'])})" if row.get("interval") else "")
                  + (f"  [{row['method']}]" if row.get("method") else "")
                  + ("  UNCERTAIN" if row.get("uncertain") else
                     "  uncertainty not known" if row.get("uncertain", False) is None else ""))
    elif cmd == "export":
        from ..services.reporting import facts_to_csv
        with open(args.file, "w", encoding="utf-8", newline="") as f:
            facts = svc.period_facts()
            f.write(facts_to_csv(facts, svc.period_details(), svc.facts_certainty(facts), svc.demo_notice(),
                                 svc.sandbox_notice(), svc.currency_code))
        print(f"Period facts written to {args.file}")
    elif cmd == "accuracy":
        _period_accuracy(svc)
    elif cmd == "backtest":
        _period_backtest(svc.backtest(args.key), svc.backtest_all())
    elif cmd == "transitions":
        if (args.type and (args.a or args.b)) or (not args.type and not (args.a and args.b)):
            print("Error: give two periods, or --type", file=sys.stderr)
            return 1
        _period_transitions(svc.transitions(args.a, args.b, args.type, "inherent" if args.inherent else "residual"))
    return 0


def _prepare_closing(svc: RiskService) -> AnalysisRun:
    """Prepares the closing (if needed) and shows how far it is on one line."""
    shown = False

    def progress(done: int, what: str) -> None:
        nonlocal shown
        if sys.stderr.isatty():
            shown = True
            print(f"\r{what}: {done} blocks of {closing.BLOCK_YEARS:,} years   ", end="", file=sys.stderr, flush=True)

    if svc.closing_run() is None:
        print("Calculating the figures. This can take minutes; nothing is closed meanwhile.", file=sys.stderr)
    try:
        return svc.prepare_closing(report_progress=progress)
    finally:
        if shown:
            print(file=sys.stderr)


def _limits(interval) -> str:
    return " to ".join("unknown" if v is None else f"{v:,.0f}" for v in interval)


def _print_uncertain(run: AnalysisRun) -> None:
    uncertain = run.report["closing"]["uncertain"]
    known = {u["id"] for u in uncertain}
    others = [u for u in closing.all_uncertain(run.report) if u["id"] not in known]
    if others:
        print(f"\n{len(others)} other figures are uncertain. They are marked, but do not stop the closing:")
        for u in others[:10]:
            print(f"  {describe_uncertain(u)}")
        if len(others) > 10:
            print(f"  ... and {len(others) - 10} more")
    if not uncertain:
        return
    print("\nThese figures are too uncertain to close a period with, unless they are accepted:")
    for u in uncertain:
        print(f"  {describe_uncertain(u)}")
    print("An administrator can accept exactly these figures:\n"
          f'  riskmesh period close <period> --accept {run.number} --reason "<why>"')


SIGNS = {"accepted": "accepted as uncertain, an average", "jump_at_zero": "next to the jump from 0"}


def _sign(p: Dict[str, Any]) -> str:
    figure = str(p.get("figure", "")).replace("_inherent", "").upper()
    if p["sign"] == "mean":
        text = f"mean {p['error']:+.1%}"
    elif p["sign"] == "driver_and_correlation":
        return "correlated, with the varying driver(s) " + ", ".join(p["drivers"])
    elif p["sign"] == "zero":
        text = f"{figure} rounded to 0"
    elif p["sign"] == "step":
        text = f"{figure} +/-{p['error']:.1%}"
    elif p["sign"] == "blocks":
        text = f"{figure} {p['value']:,.0f}: the blocks differ" + (f" ({p['error']:.1%})" if p["error"] else "")
    elif p["sign"] == "analytic":
        text = f"{figure} {p['value']:,.0f}: the analytic engine gave {p['analytic']:,.0f}"
    else:
        text = f"{figure} {p['value']:,.0f}: {SIGNS[p['sign']]}"
    return text + (" (before controls)" if p["basis"] == "inherent" else "")


VERDICTS = {"as_expected": "as expected", "more_than_expected": "MORE THAN EXPECTED",
            "fewer_than_expected": "FEWER THAN EXPECTED"}


def _period_backtest(b: Dict[str, Any], together: Dict[str, Any]) -> None:
    year = b["test_year"]
    print(f"Forecast of period {b['period']} (run #{b['run_number']}, {b['method']}), after controls, "
          f"against the incidents of {year['start']} to {year['end']}")

    def test(label: str, t: Optional[Dict[str, Any]]) -> None:
        if t is None:
            return
        low, high = t["interval_90"]
        print(f"  {label:<34}{t['observed']:>4} of {t['risks']}   expected {t['expected']:.1f} "
              f"(90%: {low}-{high})   p = {t['p_value']:.2f}   {VERDICTS[t['verdict']]}"
              + ("   (too few to find small errors)" if t["power_note"] else ""))

    test("Risks with an incident", b["frequency"])
    test("Risks with a loss over their P90", b["exceedance"]["p90"])
    test("Risks with a loss over their P99", b["exceedance"]["p99"])
    if together["years"] > 1:
        print(f"  {together['years']} test years together ({', '.join(together['periods'])}):")
        test("Risks with an incident", together["frequency"])
        test("Risks with a loss over their P90", together["p90"])
        test("Risks with a loss over their P99", together["p99"])
    if b["brier"] is not None:
        print(f"  Brier score {b['brier']:.3f} (0 is perfect; always guessing 50% gives 0.25)")
    t = b["total"]
    if t["actual_loss"] is not None:
        where = {"below_p50": "below P50", "p50_p90": "between P50 and P90", "p90_p99": "between P90 and P99",
                 "above_p99": "ABOVE P99", None: "so far"}[t["position"]]
        print(f"  Actual total loss {money(t['actual_loss']).strip()} ({where}; "
              f"forecast P50 {money(t['p50'] or 0).strip()}, P99 {money(t['p99'] or 0).strip()})")
    if b["complete"]:
        print(f"\n  {'Forecast chance of an incident':<34}{'Risks':>6}{'Expected':>10}{'Had one':>9}")
        for c in b["calibration"]:
            if c["risks"]:
                print(f"  {c['from']:>4.0%} - {c['to']:<4.0%}{'':<23}{c['risks']:>6}{c['expected']:>10.1f}{c['observed']:>9}")
    print(f"\n{'Risk':<32}{'Chance':>8}{'Incidents':>11}{'Loss':>16}  {'Over':<6}From")
    for r in b["risks"]:
        over = "P99" if r["over_p99"] else "P90" if r["over_p90"] else ""
        loss = money(r["loss"]) if r["loss"] is not None else f"{'-':>14}"
        print(f"{(r['name'] or r['id'])[:31]:<32}{r['prob_any_loss']:>8.0%}{r['events']:>11}{loss}  {over:<6}"
              f"{backtest.sources(r)}".rstrip())
    for r in b["not_forecast"]:
        print(f"{(r['name'] or r['id'])[:31]:<32}{'not in forecast':>19}{r['events']:>3}"
              f"{'':<24}{backtest.sources(r)}".rstrip())
    for note in b["notes"]:
        print(f"Note: {note}")
    print("The tests assume independent risks; correlated risks make clusters of incidents more likely.")


def _print_outage_backtest(o) -> None:
    """The observed outages against what the model says an outage of that length costs."""
    if not o:
        return
    bt = o["backtest"]
    if o["duration"]:
        d, cur = o["duration"], o["current"]
        print(f"{o['field']}: P10-P90 {cur['p10']:g}-{cur['p90']:g} hours -> {d['suggested']['p10']:g}-"
              f"{d['suggested']['p90']:g} ({d['observed']['count']} observed outages)")
    elif o["duration_note"]:
        print(o["duration_note"])
    if not o["outages"]:
        print("Outage backtest: no observations with outage hours yet (record the hours of each outage).")
        return
    print(f"\nOutage backtest (mean ordinary loss {o['ordinary_mean']:,.0f} plus {o['terms']} cost(s) per hour)")
    print(f"{'Date':<12}{'Hours':>7}{'Model':>12}{'Actual':>12}{'Penalty, model':>16}{'Paid':>10}")
    for r in o["outages"]:
        actual = "-" if r["observed"] is None else f"{r['observed']:,.0f}"
        paid = "-" if r["penalties_paid"] is None else f"{r['penalties_paid']:,.0f}"
        print(f"{r['date']:<12}{r['hours']:>7g}{r['predicted']:>12,.0f}{actual:>12}"
              f"{r['predicted_penalties']:>16,.0f}{paid:>10}")
    if bt["count"]:
        print(f"All {bt['count']}: model {bt['predicted']:,.0f}, actual {bt['observed']:,.0f} "
              f"(model / actual {bt['ratio']:.2f})" if bt["ratio"] else "")
    if bt["note"]:
        print(bt["note"])
    print(o["loss_note"])


def _print_tail_fit(t: Dict[str, Any]) -> None:
    """The GPD fitted to the largest observed losses per event (domain/calibration.fit_tail)."""
    if t["status"] != "fitted":
        print(f"Loss tail: not fitted ({t['count']} observed losses; at least {t['min_losses']} are needed)")
        return
    low, high = t["xi_interval"] or (None, None)
    interval = f" (90% {low:.2f} to {high:.2f})" if low is not None else ""
    print(f"Loss tail: GPD over {t['threshold']:,.0f} fitted to the largest {t['exceedances']} of {t['count']} "
          f"losses: xi {t['xi']:.2f}{interval}, scale {t['sigma']:,.0f}")
    for q in ("p99", "p99.9"):
        g, cur = t["gpd"].get(q), (t["current"] or {}).get(q)
        print(f"  {q.upper():<6} per event: fitted {g:,.0f}" if g is not None else f"  {q.upper():<6} per event: -",
              end="")
        print(f", current estimate {cur:,.0f}" if cur is not None else "")
    u = t["tail_uncertainty"]
    print(f"  P99    per event, 90% interval: {u['p99_low']:,.0f} "
          + (f"to {u['p99_high']:,.0f}" if u["p99_high"] is not None else "or more, with no upper end"))
    if t["verdict"]:
        print(f"  The observed tail is {t['verdict']} than the current estimate"
              + ("." if t["verdict"] == "similar" or not t["ratio_p99"] else f" (P99 x {t['ratio_p99']:.2f}).")
              if t["verdict"] != "undecided" else
              f"  The fitted P99 is {t['ratio_p99']:.2f} times the estimate's, but {t['count']} losses are too few to "
              "tell that from chance.")
    for w in t["warnings"]:
        print(f"  Warning: {w}")
    if t["suggested"]:
        print("  --apply --tail uses the calibrated lognormal below the threshold and this tail above it.")


def _period_transitions(t: Dict[str, Any]) -> None:
    basis = "after" if t["basis"] == "residual" else "before"
    print(f"Moves between the levels of the 5x5 heat map ({basis} controls), periods {', '.join(t['periods'])}")
    short = {"Very Low": "V.Low", "Low": "Low", "Medium": "Medium", "High": "High", "Very High": "V.High",
             "new": "New", "removed": "Removed"}
    corner = "From \\ to"
    print(f"\n{corner:<10}" + "".join(f"{short[c]:>9}" for c in t["columns"]))
    for r in t["rows"]:
        print(f"{short[r]:<10}" + "".join(f"{t['counts'][r][c] or '.':>9}" for c in t["columns"]))
    s = t["summary"]
    print(f"\n{s['moves']} moves: {s['worse']} worse, {s['better']} better, {s['same']} on the same level "
          f"({s['same_estimate']} with exactly the same estimate); {s['new']} new, {s['removed']} removed")
    for pair in t["pairs"]:
        for m in pair["moves"]:
            print(f"  {pair['from']} -> {pair['to']}  {(m['name'] or m['id'])[:40]:<41}"
                  f"{m['from'] or 'new'} -> {m['to'] or 'removed'}")
    if t["unchanged_throughout"]:
        print("\nThe same estimate in every period (were they reviewed?):")
        for u in t["unchanged_throughout"]:
            print(f"  {(u['name'] or u['id'])[:50]:<51}{u['level']:<10} {u['periods']} periods")


def _period_accuracy(svc: RiskService) -> None:
    rows = svc.period_accuracy()
    if not rows:
        print("No closed periods were calculated with closing-1, with closing-2 and correlated risks with a varying "
              "driver, or with an earlier version of the analytic engine.")
        return
    print("This only reads, and nothing is changed. Do not reopen a period because of it: that sets its frozen "
          "figures aside as an earlier version, and closing it again uses today's data.")
    for kind, text in (
            ("grid", "P50-P99 and TVaR of these periods come from an earlier version of the analytic engine. Expected "
                     "losses and scores are only affected for risks with outage consequences."),
            ("closing-1", "P50-P99 and TVaR of these periods come from closing-1. At a jump or where the curve is "
                          "flat, its percentiles can be averages of two different amounts."),
            ("driver", "In these periods, risks with a varying driver were also correlated with other risks. "
                       "Percentiles of sums with them may be too low.")):
        mine = [r for r in rows if r["kind"] == kind]
        if mine:
            print(f"\n{text}")
        for row in mine:
            if not row["run_found"]:
                print(f"\n{row['period']}: its run is not stored, so this cannot be checked.")
                continue
            if kind == "driver":
                found = (f"{len(row['affected'])} correlated risk(s) with a varying driver"
                         + ("" if row["decided"] else " today"))
                print(f"\n{row['period']} (run #{row['run_number']}, {row['engine_version']}): "
                      + (found if row["affected"] else
                         "no correlated risk has a varying driver today, but the drivers have changed since"))
                if row.get("note"):
                    print(f"  {row['note']}")
            else:
                print(f"\n{row['period']} (run #{row['run_number']}, {row['engine_version']}): "
                      + (f"{len(row['affected'])} with signs of error" if row["affected"] else "no signs of error"))
            if row["outages"]:
                print("  Has outage consequences: check these risks' expected loss and 1-5 scores too "
                      "(not visible here).")
            for a in row["affected"]:
                print(f"  {a['level']:<6}{(a['name'] or '')[:31]:<32}{'; '.join(_sign(p) for p in a['problems'])}")
        if mine and mine[0]["undecided"]:
            print(f"\n{mine[0]['undecided']}")


def _users(args, svc: RiskService) -> int:
    cmd = args.users_command
    if cmd == "list":
        for u in svc.list_users():
            print(f"{u.username:<24} {u.role:<7} {'active' if u.active else 'BLOCKED':<8} {u.auth_source:<6} "
                  f"{u.display_name or ''}")
    elif cmd in ("create-admin", "create"):
        role = "admin" if cmd == "create-admin" else args.role
        user = svc.create_user(args.username, role, _ask_password(), getattr(args, "name", None),
                               getattr(args, "email", None))
        print(f"Created {user.role} '{user.username}'.")
    elif cmd == "password":
        left = svc.set_password(_user_by_name(svc, args.username).id, _ask_password(), args.revoke_tokens)
        print("Password changed; existing logins of this user were ended."
              + (f" {left} API token(s) still work; use --revoke-tokens to end them too." if left else ""))
    elif cmd == "role":
        print(f"'{svc.update_user(_user_by_name(svc, args.username).id, role=args.role).username}' is now {args.role}.")
    elif cmd in ("deactivate", "activate"):
        svc.update_user(_user_by_name(svc, args.username).id, active=cmd == "activate")
        print(f"'{args.username}' {'activated' if cmd == 'activate' else 'deactivated; its tokens were revoked'}.")
    elif cmd == "token":
        token, record = svc.issue_token(_user_by_name(svc, args.username).id, "api", args.name,
                                        hours=args.days * 24 if args.days else None)
        print(f"API token for {args.username} ('{record.name}'"
              + (f", expires {record.expires_at[:10]}" if record.expires_at else ", does not expire") + "):")
        print(token)
        print("Store it now - it cannot be shown again. Send it as:  Authorization: Bearer <token>")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="riskmesh", description="RiskMesh - quantitative risk management")
    p.add_argument("--config", metavar="FILE", help="riskmesh.toml to use (default: see `riskmesh config path`)")
    p.add_argument("--backend", choices=["json", "sql", "neo4j", "memory"],
                   help="overrides the configured backend")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--reason", help="why you make this change (recorded in the audit log)")
    p.add_argument("--user", help="name recorded in the audit log (default: [user] name or login name); "
                                  "the login name is always recorded with a name that differs from it. With "
                                  "login turned on: the user to sign in as (or an API token in RISKMESH_TOKEN)")
    p.add_argument("--copula", choices=["gaussian", "t"],
                   help="how correlated risks' bad years are joined (default: analysis.copula in the config)")
    p.add_argument("--df", "--degrees-of-freedom", dest="degrees_of_freedom", type=float, metavar="NU",
                   help="the t-copula's degrees of freedom, 2-100 (default 4); fewer: worst years more together")
    p.add_argument("--tail-stress", type=float, metavar="S",
                   help="0-1: in 10%% of the years every correlation moves this far towards 1 (default 0)")
    p.add_argument("-w", "--workspace", help="which workspace to work in, or <workspace>~<sandbox> "
                                             "(default: RISKMESH_WORKSPACE or default)")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("workspaces", help="the configured workspaces (independent analyses) and where each is stored")

    demo = sub.add_parser("demo", help="load an invented example organisation (only where there is no real data)")
    demo.add_argument("--dataset", choices=dataset_names(), default="demo",
                      help="demo (small, quick), demo-history (2-3 years, closed periods; takes minutes), "
                           "demo-large (about 500 risks), wayland-yatani (subsidiaries) or omin (matrix, "
                           "outsourcing, GDPR chain)")
    sub.add_parser("tour", help="what to look at in the demo data, step by step")

    sb = sub.add_parser("sandbox", help="temporary analyses of the workspace that do not affect its overall risk "
                                        "picture; work in one with -w <workspace>~<sandbox>")
    sbs = sb.add_subparsers(dest="sandbox_command", required=True)
    sb_list = sbs.add_parser("list", help="the workspace's sandboxes and their state")
    sb_list.add_argument("--all", action="store_true", help="include deleted ones")
    sb_new = sbs.add_parser("create", help="a new sandbox: empty, a copy of everything, or of chosen units")
    sb_new.add_argument("title")
    sb_new.add_argument("--purpose")
    sb_new.add_argument("--expires", help="the last day it can be changed (YYYY-MM-DD; default: in 90 days)")
    how = sb_new.add_mutually_exclusive_group()
    how.add_argument("--copy", action="store_true", help="start as a copy of the whole workspace")
    how.add_argument("--unit", action="append", default=[], metavar="UNIT",
                     help="start as a copy of this business unit (name or id) and those below it; repeatable")
    sb_ext = sbs.add_parser("extend", help="a new expiry date (owner or administrator)")
    sb_ext.add_argument("slug")
    sb_ext.add_argument("expires", help="YYYY-MM-DD")
    sb_arc = sbs.add_parser("archive", help="read-only for good; the data is kept")
    sb_arc.add_argument("slug")
    sb_pro = sbs.add_parser("promote", help="move chosen results to the workspace: shows a preview; --apply moves them")
    sb_pro.add_argument("slug")
    sb_pro.add_argument("items", nargs="+", metavar="ITEM", help="risks, controls or other entities in the sandbox "
                                                               "(name or id)")
    sb_pro.add_argument("--map", action="append", default=[], metavar="SANDBOX=MAIN",
                        help="refer to this one in the workspace instead (names or ids); repeatable")
    sb_pro.add_argument("--as-new", action="append", default=[], metavar="ITEM",
                        help="move this one as new, with a new id (e.g. after a conflict); repeatable")
    sb_pro.add_argument("--apply", action="store_true", help="move them (only if the preview has no problems)")
    sb_del = sbs.add_parser("delete", help="delete a sandbox's data for good (the register keeps its fingerprint)")
    sb_del.add_argument("slug")
    sb_del.add_argument("--yes", action="store_true", help="confirm: the data cannot be recovered")

    xl = sub.add_parser("excel", help="download or upload all data as an Excel workbook")
    xl_sub = xl.add_subparsers(dest="excel_command", required=True)
    xle = xl_sub.add_parser("export", help="write all data (or an empty template) to a workbook")
    xle.add_argument("file")
    xle.add_argument("--customer", help="the workbook for this customer (agreement and basic data only)")
    xle.add_argument("--internal-analysis", action="store_true",
                     help="with --customer: the internal data for a separate analysis; not for the customer")
    xli = xl_sub.add_parser("import", help="read a workbook; shows what changes and asks first")
    xli.add_argument("file")
    xli.add_argument("--replace", action="store_true", help="delete stored rows that are missing from a sheet")
    xli.add_argument("--dry-run", action="store_true", help="only show what would change")
    xli.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    tp = sub.add_parser("third-party", help="suppliers, services and customers: concentration and findings")
    tp_sub = tp.add_subparsers(dest="tp_command", required=True)
    tp_sub.add_parser("overview", help="what depends on which supplier and service")
    tp_sub.add_parser("findings", help="what a NIS2/DORA review would ask about")
    tpe = tp_sub.add_parser("exposure", help="who is hit if a supplier or service fails")
    tpe.add_argument("name", help="supplier or service name (or id)")
    tpr = tp_sub.add_parser("report", help="a customer's assurance report, as Word or a page to print")
    tpr.add_argument("customer", help="customer name")
    tpr.add_argument("file", help="the file to write: .docx (Word) or .html (open it and print / save as PDF)")
    tpr.add_argument("--language", choices=["en", "da"], default="en", help="the report's language (default en)")
    tpl = tp_sub.add_parser("release", help="the report a customer can fetch itself: prepare, read, release, withdraw")
    tpl.add_argument("action", choices=["list", "prepare", "read", "publish", "withdraw"],
                     help="prepare: store the report as it is now as a draft; read: write the draft (or the latest) "
                          "to --file; publish: the customer can fetch the draft; withdraw: it no longer can")
    tpl.add_argument("customer", help="customer name")
    tpl.add_argument("--file", help="read: the file to write, .docx (Word) or .html")
    tpl.add_argument("--language", choices=["en", "da"], default="en", help="read: the report's language (default en)")
    tpl.add_argument("--reason", help="withdraw: why (recorded)")
    tpl.add_argument("--leave-out", action="append", choices=["penalties", "open_points", "exit"],
                     help="prepare: leave this out; the report says so (can be given more than once)")
    tpo = tp_sub.add_parser("token", help="a token with which a customer fetches the report released to it, and "
                                          "nothing else")
    tpo.add_argument("action", choices=["list", "create", "revoke"])
    tpo.add_argument("customer", help="customer name")
    tpo.add_argument("--name", help="what to call it (create), or which to revoke")
    tpo.add_argument("--days", type=int, default=365, help="expires after this many days, at most 366 (default 365)")
    tpd = tp_sub.add_parser("dora", help="what a DORA customer's register of information needs from us")
    tpd.add_argument("customer", help="customer name")
    tpd.add_argument("--xlsx", metavar="FILE", help="also write it as an Excel workbook")
    tpc = tp_sub.add_parser("customer", help="what a customer depends on")
    tpc.add_argument("name", help="customer name (or id)")
    tpk = tp_sub.add_parser("concentration", help="what each supplier puts at stake, with redundancy, and the "
                                                  "single points of failure")
    tpk.add_argument("--hours", type=float, default=24.0, help="the outage to cost (default 24)")
    tpt = tp_sub.add_parser("tolerance", help="per service: the chance a year of an outage beyond its tolerance")
    tpt.add_argument("--inherent", action="store_true", help="before controls (default: after)")
    tps = tp_sub.add_parser("stress", help="what an outage of N hours costs (own cost and penalties)")
    tps.add_argument("name", help="supplier or service name (or id)")
    tps.add_argument("hours", type=float)
    sub.add_parser("tree", help="show the organisation hierarchy")
    orgp = sub.add_parser("org", help="the organisation over time: history, dates, splits, mergers and the matrix")
    org_sub = orgp.add_subparsers(dest="org_command", required=True)
    org_sub.add_parser("show", help="the organisation on a date").add_argument("date", help="YYYY-MM-DD")
    orgh = org_sub.add_parser("history", help="what changed and when, for one unit or the whole organisation")
    orgh.add_argument("unit", nargs="?", help="number, name or former name")
    orgc = org_sub.add_parser("close", help="close a unit that nothing belongs to (its number and history are kept)")
    orgp_ = org_sub.add_parser("plan", help="write a file with the decisions a split or merger needs")
    orgp_.add_argument("units", nargs="+", help="the units to split or merge (number or name)")
    orgp_.add_argument("--out", required=True, metavar="FILE", help="JSON file to fill in")
    orgr = org_sub.add_parser("reorganise", help="carry out a filled-in plan (all or nothing)")
    orgr.add_argument("file")
    orgm = org_sub.add_parser("matrix", help="the risk per value of a dimension; a risk counts once in each total")
    orgm.add_argument("dimension", nargs="?")
    orgm.add_argument("--dependence", choices=("auto", "independent", "simulated"), default="auto",
                      help="auto (default): simulate with the correlations and drivers when there are any; "
                           "independent: exact, risks independent")
    orgpl = org_sub.add_parser("place", help="give a risk its own place in a dimension, e.g. where line and "
                                             "project meet (otherwise it follows its unit)")
    orgpl.add_argument("risk", help="risk name")
    orgpl.add_argument("value", nargs="?", help="the value, or DIMENSION/VALUE if the name is not unique")
    orgpl.add_argument("--remove", metavar="DIMENSION", help="let the risk follow its unit in this dimension again")
    orgc.add_argument("unit", help="number or name")
    for q in (orgc, orgr):
        q.add_argument("--date", help="when it took effect (default today)")
        q.add_argument("--note")
    sub.add_parser("portfolio", help="correlations between risks and the risk appetite")
    sigp = sub.add_parser("significance", help="NIS2: how often a single incident would be significant")
    sigp.add_argument("--loss", type=float, help="threshold per incident (default: from the configuration)")
    sigp.add_argument("--hours", type=float, help="also count outages longer than this")
    sigp.add_argument("--dora", action="store_true", help="DORA: how often an incident would be a major one")
    sigp.add_argument("--perspective", choices=["entity", "provider"],
                      help="with --dora: as the financial entity, or per DORA customer as their ICT provider "
                           "(default: from the configuration)")
    sub.add_parser("response-times", help="the outage hours the controls' times to detect and respond imply")
    rcp = sub.add_parser("residual-check", help="risks whose estimate after controls their controls do not explain")
    rcp.add_argument("--tolerance", type=float, default=0.25, help="how far off before it is listed (default 0.25)")
    rcp.add_argument("--explain", nargs=2, metavar=("RISK", "WHY"),
                     help="say why this risk's estimate after controls stands (kept on the risk and in the audit log)")
    rcp.add_argument("--before", metavar="RISK", help="this risk's one estimate is the loss before its controls: "
                                                      "count the implemented ones")
    rcp.add_argument("--included", metavar="RISK", help="this risk's one estimate was made with its controls in place")
    upe = sub.add_parser("unproven-effects", help="controls that AssuranceMesh does not conclude to work: they count 0%%, "
                                                  "and where their effect is in the figures all the same")
    upx = upe.add_mutually_exclusive_group()
    upx.add_argument("--override", metavar="CONTROL", help="let its effect count for a while, with --reason and --until")
    upx.add_argument("--withdraw", metavar="CONTROL", help="end its override")
    upx.add_argument("--apply", action="store_true", help="move the figures where a conclusion has become too old or an "
                                                          "override has run out, without a sync")
    upe.add_argument("--reason", help="why its effect is to count")
    upe.add_argument("--until", metavar="DATE", help="the last day it counts (YYYY-MM-DD)")
    upe.add_argument("--unit", help="only the risks of this unit and those below it")
    upe.add_argument("--json", action="store_true", help="as JSON")
    lep = sub.add_parser("lost-effects", help="implemented controls whose effect on an ISO 27005 or FAIR risk was lost")
    which = lep.add_mutually_exclusive_group()
    which.add_argument("--add", nargs=2, metavar=("CONTROL", "RISK"), help="add the control's effect to the risk")
    which.add_argument("--included", nargs=2, metavar=("CONTROL", "RISK"),
                       help="the risk's assessment already takes the control into account")
    metp = sub.add_parser("methods", help="the assessment methods available (ISO 27005, FAIR, plugins), and "
                                          "assessments made with a version that was corrected since")
    metp.add_argument("--update", metavar="RISK", help="recalculate this risk with the current version of its method")
    sub.add_parser("incidents", help="open incidents and the reporting / notification deadlines they start")
    sub.add_parser("objectives", help="objectives, the risks that threaten them and the risk to each")
    shp = sub.add_parser("sheet", help="an organisation's own risk assessment sheet: preview, import, template")
    sh_sub = shp.add_subparsers(dest="sheet_command", required=True)
    for name, text in (("preview", "what the sheet would do; nothing is stored"),
                       ("import", "import it as the preview shows (levels 1-5 need --confirm-scale)")):
        x = sh_sub.add_parser(name, help=text)
        x.add_argument("file", help="the workbook (.xlsx)")
        x.add_argument("--sheet", help="the sheet (default: the one with the most risks)")
        x.add_argument("--column", action="append", default=[], metavar="FIELD=HEADER",
                       help="the header of a field if it is not recognised, e.g. likelihood='S (1-5)'")
        x.add_argument("--mapping", help="a name for these column choices (saved with the import, used again)")
        x.add_argument("--unit", help="the department of rows without one")
        if name == "import":
            x.add_argument("--confirm-scale", action="store_true",
                           help="convert levels 1-5 on the scoring scale shown by preview")
            x.add_argument("--source", help="where the sheet came from, e.g. 'HR, annual review 2026'")
    x = sh_sub.add_parser("template", help="a workbook to send out: risks, drop-down lists and the scale")
    x.add_argument("out", help="the file to write (.xlsx)")
    x.add_argument("--unit", help="only this department and those below it")
    sh_sub.add_parser("drafts", help="rows with only a combined score or a colour, still to be assessed")
    sh_sub.add_parser("mappings", help="the saved column choices")
    thp = sub.add_parser("threats", help="threat actors, threats (with their MITRE ATT&CK techniques) and weaknesses, "
                         "and the risks they are linked to")
    thp_sub = thp.add_subparsers(dest="threats_command")
    thc = thp_sub.add_parser("coverage", help="the ATT&CK techniques in use, which controls stop them, and the gaps")
    thc.add_argument("--unit", help="only risks in this business unit and below (name or id)")
    thc.add_argument("--category", help="only risks in this category, e.g. cyber")
    thc.add_argument("--navigator", metavar="FILE", help="also write an ATT&CK Navigator layer to FILE")
    scp = sub.add_parser("scenarios", help="named what-if cases compared with today")
    scp.add_argument("name", nargs="?", help="show one scenario in detail")
    krip = sub.add_parser("kris", help="key risk indicators: values, status, trend and the driver levels they suggest")
    krip.add_argument("--months", type=int, default=6, help="months of trend to show (default 6)")
    krip.add_argument("--apply", metavar="DRIVER", help="set this driver's level to what its KRIs suggest")
    krip.add_argument("--outlook", nargs="?", const="", metavar="KRI",
                      help="the trend, the forecast and whether incidents follow: of this KRI, or of all of them")
    vp = sub.add_parser("vulns", help="vulnerability scans: import (archived as received), list, rebuild")
    vp_sub = vp.add_subparsers(dest="vulns_command", required=True)
    vpi = vp_sub.add_parser("import", help="import a scan export (Qualys, Nessus, OpenVAS or any CSV)")
    vpi.add_argument("file")
    vpi.add_argument("--source", help='e.g. "Qualys"')
    vpi.add_argument("--date", help="scan date (default today)")
    vpi.add_argument("--full", action="store_true",
                     help="the scan covered its hosts completely: what it no longer reports is fixed")
    vpi.add_argument("--unit", help="business unit for hosts that match no asset")
    vpl = vp_sub.add_parser("list", help="open vulnerabilities")
    vpl.add_argument("--severity", default="high", help="this severity or worse (default high)")
    vp_sub.add_parser("rebuild", help="read every archived scan again")
    vpx = vp_sub.add_parser("exploitable", help="open vulnerabilities in CISA KEV or likely to be exploited (EPSS)")
    vpx.add_argument("--limit", type=int, default=30)
    rdp = sub.add_parser("reference", help="reference data (JSON): check, import as a new version, list, show")
    rdp_sub = rdp.add_subparsers(dest="reference_command", required=True)
    for rd_name, rd_help in (("check", "show errors, warnings and changes; nothing is stored"),
                             ("import", "archive a file without errors; no risk or calculation is changed")):
        rd = rdp_sub.add_parser(rd_name, help=rd_help)
        rd.add_argument("file")
        rd.add_argument("--name", help="what the data is called; the same name again makes a new version "
                                       "(default: the file name)")
        rd.add_argument("--date", help="date of the data, when the file does not say (default today)")
        if rd_name == "import":
            rd.add_argument("--source", help="where the file comes from")
    rda = rdp_sub.add_parser("attack", help="a MITRE ATT&CK catalogue: reads MITRE's STIX file (e.g. "
                             "enterprise-attack.json), shows what RiskMesh keeps of it and stores that with --import")
    rda.add_argument("file", help="MITRE's STIX file, or an extract written with --out")
    rda.add_argument("--import", dest="store", action="store_true", help="store it (otherwise it is only checked)")
    rda.add_argument("--out", metavar="FILE", help="also write the extract to FILE (it can be uploaded through the API)")
    rdf = rdp_sub.add_parser("fetch", help="fetch the newest EPSS scores and/or KEV catalogue and store them when "
                                         "they have changed ([reference] in riskmesh.toml says from where)")
    rdf.add_argument("kind", choices=["epss", "kev", "all"])
    rdf.add_argument("--url", help="fetch from this address instead (https)")
    rdp_sub.add_parser("list", help="the reference data and its versions")
    rds = rdp_sub.add_parser("show", help="one version")
    rds.add_argument("id")
    fwp = sub.add_parser("frameworks", help="control frameworks: your catalogue (ISO 27001, CIS, your own) and "
                         "how your controls cover it (docs/FRAMEWORKS.md)")
    fw_sub = fwp.add_subparsers(dest="frameworks_command", required=True)
    fwt = fw_sub.add_parser("template", help="write a catalogue sheet to fill in (ISO/IEC 27001:2022 numbers)")
    fwt.add_argument("file", help="the .xlsx to write")
    fwt.add_argument("--empty", action="store_true", help="only the headers, for another framework")
    fwi = fw_sub.add_parser("import", help="check a catalogue (CSV, .xlsx, JSON, the full SCF or an OSCAL catalogue) "
                            "and store it as a new version")
    fwi.add_argument("file")
    fwi.add_argument("--name", help='e.g. "ISO/IEC 27001:2022"; the same name again makes a new version')
    fwi.add_argument("--check", action="store_true", help="only check it; nothing is stored")
    fwi.add_argument("--map", action="append", metavar="FRAMEWORK=PREFIX",
                     help='full SCF only: a framework whose requirements become equivalents, with its prefix, e.g. '
                          '"EMEA EU GDPR 2016=GDPR ". Repeat it; given at all, it replaces the default (ISO 27002 '
                          '2022 as A., CIS, GDPR, NIS2, DORA and NIST CSF 2.0). See: riskmesh frameworks sources')
    fws = fw_sub.add_parser("sources", help="the frameworks a full SCF file maps to (for --map)")
    fws.add_argument("file")
    fwd = fw_sub.add_parser("decide", help="statement of applicability: whether a catalogue control applies, and why")
    fwd.add_argument("control", help="its number, e.g. A.7.1")
    fwd_how = fwd.add_mutually_exclusive_group(required=True)
    fwd_how.add_argument("--relevant", dest="applicable", action="store_true")
    fwd_how.add_argument("--not-relevant", dest="applicable", action="store_false")
    fwd_how.add_argument("--undecided", action="store_true", help="take the decision back")
    fwd.add_argument("--why", help="the justification in words (required when it does not apply)")
    fwd.add_argument("--risk", action="append", default=[], metavar="RISK",
                     help="an assessed risk it treats, by name or id (why it applies); repeat for several")
    fwd.add_argument("--framework", help="which catalogue (default: the first)")
    fwo = fw_sub.add_parser("soa", help="write the statement of applicability as an Excel workbook")
    fwo.add_argument("file", help="the .xlsx to write")
    fwo.add_argument("--framework", help="which catalogue (default: the first)")
    fwm = fw_sub.add_parser("soa-import", help="read your statement of applicability (CSV or .xlsx): the control's "
                            "number, whether it applies (yes/no, ja/nej, x) and why")
    fwm.add_argument("file")
    fwm.add_argument("--framework", help="which catalogue (default: the first)")
    fw_sub.add_parser("list", help="the stored catalogues")
    fwc = fw_sub.add_parser("coverage", help="each catalogue control: your controls, in place or not, and the gaps")
    fwc.add_argument("name", nargs="?", help="which catalogue (default: the first)")
    fwc.add_argument("--unit", help="only this unit and the units below it")
    fwc.add_argument("--all", action="store_true", help="also the catalogue controls without a control of yours")
    asp = sub.add_parser("assurance", help="suppliers' assurance reports (ISAE 3402, SOC 2): read the PDF into a "
                         "draft, review it, import it")
    asp_sub = asp.add_subparsers(dest="assurance_command", required=True)
    ase = asp_sub.add_parser("extract", help="read a report's PDF into a draft (JSON) to review; nothing is stored")
    ase.add_argument("pdf")
    ase.add_argument("out", help="where to write the draft, e.g. report.json")
    asi = asp_sub.add_parser("import", help="store a reviewed draft (with --pdf, the PDF is archived with it)")
    asi.add_argument("draft")
    asi.add_argument("--pdf", help="the PDF the draft was read from")
    asi.add_argument("--check", action="store_true", help="only show what it gives and what is wrong")
    asp_sub.add_parser("list", help="the reports, and what a review of the suppliers would ask about")
    fp = sub.add_parser("findings", help="audit, ISAE 3402 and penetration test findings")
    fp_sub = fp.add_subparsers(dest="findings_command", required=True)
    fpi = fp_sub.add_parser("import", help="import a findings list (CSV or .xlsx), archived as received")
    fpi.add_argument("file")
    fpi.add_argument("--source", help='e.g. "ISAE 3402 report 2025"')
    fpi.add_argument("--type", default="AUDIT", help="AUDIT, ISAE3402, PENTEST, INTERNAL, SUPPLIER or OTHER")
    fpi.add_argument("--date", help="report date, for rows without a date (and the closing date of grey rows)")
    fpi.add_argument("--report", help="the report the findings are from (default: the title above the headers)")
    fpi.add_argument("--year", type=int, help="the report's year (default: the year in that title)")
    fpi.add_argument("--service", help="the solution (service) the report is about (default: named in the title)")
    fpi.add_argument("--customer", help="the customer the report is for (default: named in the title)")
    fpi.add_argument("--status", help="for rows without a status: open, in progress, closed or accepted")
    fpi.add_argument("--closed-fill", help="the background colour of closed rows, e.g. D9D9D9 (default: any grey)")
    fpi.add_argument("--check", action="store_true", help="only show what the list gives; nothing is stored")
    fp_sub.add_parser("list", help="open findings")
    frp = sub.add_parser("failure-rates", help="how often each control fails, from tests and findings")
    frp.add_argument("--years", type=float, default=3.0)
    frp.add_argument("--apply", metavar="CONTROL", help="store this control's failure rate (weakens its effect)")
    frp.add_argument("--by-reference", action="store_true",
                     help="also count findings without a control by their ISO reference (not for detective controls)")
    drvp = sub.add_parser("drivers", help="common causes behind risks, and what changing them would do")
    drvp.add_argument("--what-if", nargs="+", metavar="NAME=LEVEL",
                      help='try driver levels, e.g. --what-if "Patch and access hygiene=0.6"')
    decp = sub.add_parser("decisions", help="what each control is worth, and what to fund within a budget")
    decp.add_argument("--budget", type=float, help="show the investment plan for this first-year budget")
    decp.add_argument("--for-appetite", action="store_true",
                      help="spend what is left of the budget on keeping the appetite, even at a net cost")
    decp.add_argument("--must-happen", type=float, nargs="+", metavar=("COST", "LOSS"),
                      help="how often an event must happen before a cost a year pays for itself: the cost a year, the "
                           "loss of one event and, optionally, the share of it that is removed (0-1)")
    decp.add_argument("--insurance", action="store_true",
                      help="let the plan choose proposed insurance too; savings and appetites are then net of insurance")
    insp = sub.add_parser("insurance", help="insurance policies on the risks: gross, net and premium")
    ins_sub = insp.add_subparsers(dest="insurance_command", required=True)
    ins_sub.add_parser("list", help="the policies and what they do to the total")
    ins_sub.add_parser("values", help="each policy as an alternative to a control")
    for name, text in (("add", "add a policy"), ("update", "change a policy")):
        x = ins_sub.add_parser(name, help=text)
        x.add_argument("name", help="the policy's name" + (" (or id)" if name == "update" else ""))
        x.add_argument("--risks", nargs="+", metavar="RISK", required=name == "add", help="the risks it covers")
        x.add_argument("--deductible", type=float, help="per event")
        x.add_argument("--limit", type=float, help="per event (0: no limit)")
        x.add_argument("--aggregate-deductible", type=float, help="per year")
        x.add_argument("--aggregate-limit", type=float, help="per year (0: no limit)")
        x.add_argument("--premium", type=float, help="per year")
        x.add_argument("--insurer")
        x.add_argument("--status", choices=["in_force", "proposed"],
                       help="proposed: an alternative, valued in the decisions (default for add: in_force)")
    x = ins_sub.add_parser("remove", help="delete a policy")
    x.add_argument("name", help="the policy's name (or id)")
    depp = sub.add_parser("dependencies", help="what a control, supplier, customer, risk ... is linked to, and how")
    depp.add_argument("item", nargs="?", help="its name (or id); without it: what failed, and what that touches")
    depp.add_argument("--kind", choices=ITEM_KINDS, help="when several items have the name")
    depp.add_argument("--direct", action="store_true", help="only the direct links")
    accp = sub.add_parser("acceptances", help="who has accepted which risks, and until when")
    acc_sub = accp.add_subparsers(dest="acceptances_command", required=True)
    acc_sub.add_parser("list", help="the acceptances, and whether each still holds")
    x = acc_sub.add_parser("add", help="record that someone accepted a risk")
    x.add_argument("risk", help="the risk's name (or id)")
    x.add_argument("--by", dest="accepted_by", required=True, help="who accepted it")
    x.add_argument("--justification", required=True)
    x.add_argument("--party", type=str.upper, choices=["INTERNAL", "CUSTOMER", "REGULATOR"], help="default: internal")
    x.add_argument("--customer", help="whose acceptance, for a customer's")
    x.add_argument("--on", dest="accepted_on", metavar="DATE", help="default: today")
    x.add_argument("--until", dest="valid_until", metavar="DATE", required=True, help="to be decided again after it")
    x.add_argument("--scope", help="what of the risk is accepted, and on which conditions")
    x.add_argument("--reference", required=True, help="where the decision is written down, e.g. the minutes")
    x = acc_sub.add_parser("withdraw", help="an acceptance that no longer holds")
    x.add_argument("id")
    x.add_argument("--reason", required=True, help="kept in the audit log")
    x.add_argument("--on", metavar="DATE", help="default: today")
    x = sub.add_parser("shared-weaknesses", help="controls that tend to fail together, and what that does to the figures")
    x.add_argument("--add", metavar="NAME", help="state one, with --control twice or more, --degree and --because")
    x.add_argument("--control", action="append", default=[], metavar="NAME", help="a control it joins; repeat it")
    x.add_argument("--degree", type=float, help="above 0 and at most 1: 1 is that they always fail together")
    x.add_argument("--chance", type=float, metavar="SHARE", help="the chance that all of them fail for a whole year, on "
                                                                 "every risk at once, e.g. 0.05 (then one control is enough)")
    x.add_argument("--because", metavar="WHY", help="why they fail together, and what the degree rests on")
    x.add_argument("--supplier", help="the supplier they all rest on")
    x.add_argument("--delete", metavar="NAME")
    logp = sub.add_parser("decision-log", help="what was decided, why, and whether it still stands")
    log_sub = logp.add_subparsers(dest="log_command", required=True)
    x = log_sub.add_parser("list", help="the decisions, those to look at first")
    x.add_argument("--look", action="store_true", help="only those someone must look at")
    x = log_sub.add_parser("show", help="one decision with its options, assumptions and reviews")
    x.add_argument("decision", help="its name (or id)")
    x = log_sub.add_parser("add", help="something to decide")
    x.add_argument("name", help="the question, e.g. \"How do we protect the backups?\"")
    x.add_argument("--option", action="append", default=[], metavar="NAME[=COST]",
                   help="an option and its cost a year; repeat it, at least two before deciding")
    x.add_argument("--assume", action="append", default=[], metavar="TEXT", help="an assumption; repeat it")
    x.add_argument("--could-go-wrong", dest="premortem", metavar="TEXT", help="the likeliest cause if it goes wrong")
    for kind, text in (("risk", "a risk it is about"), ("control", "a control that carries it out"),
                       ("supplier", "a supplier it is about"), ("objective", "an objective it is taken for"),
                       ("kri", "a KRI to watch as an early signal")):
        x.add_argument(f"--{kind}", action="append", default=[], metavar="NAME", help=f"{text}; repeat it")
    x.add_argument("--owner", help="the person who follows it up")
    x.add_argument("--by-date", dest="due_on", metavar="DATE", help="when it must be decided")
    x.add_argument("--description")
    x.add_argument("--reference", help="where it is written down")
    x = log_sub.add_parser("decide", help="record what somebody decided; it is locked afterwards")
    x.add_argument("decision", help="its name (or id)")
    x.add_argument("--option", required=True, help="the option that was chosen")
    x.add_argument("--by", required=True, help="who decided")
    x.add_argument("--reason", required=True, help="why")
    x.add_argument("--review-on", required=True, metavar="DATE", help="when to look at it again")
    x.add_argument("--on", dest="decided_on", metavar="DATE", help="default: today")
    x.add_argument("--reference", help="where it is written down, e.g. the minutes")
    x.add_argument("--why-now", dest="reason_now", help="for one more than a month old: why it is recorded now")
    x = log_sub.add_parser("review", help="look back at a decision: it stands, or it is to be decided again")
    x.add_argument("decision", help="its name (or id)")
    x.add_argument("--note", required=True, help="how the assumptions held")
    x.add_argument("--by", help="who looked; default: you")
    way = x.add_mutually_exclusive_group(required=True)
    way.add_argument("--review-on", metavar="DATE", help="it stands: when to look at it next")
    way.add_argument("--again", action="store_true", help="it is to be decided again")
    x = log_sub.add_parser("withdraw", help="a decision that no longer holds")
    x.add_argument("decision", help="its name (or id)")
    x.add_argument("--reason", dest="reason_now", required=True, help="kept in the audit log")
    calp = sub.add_parser("calibrate", help="what observed events and benchmarks say about the estimates")
    calp.add_argument("risk", nargs="?", help="risk name: show the details (and --apply)")
    calp.add_argument("--expert-years", type=float, default=2.0, help="weight of the estimate in years of data")
    calp.add_argument("--apply", action="store_true", help="replace the risk's estimate with the suggestion")
    calp.add_argument("--tail", action="store_true", help="with --apply: the loss gets the fitted GPD tail "
                                                         "(needs at least 50 observed losses)")
    calp.add_argument("--outage", action="store_true",
                      help="with --apply: also the outage duration calibrated from the observed outages' hours")
    calp.add_argument("--reason", help="with --apply: why (recorded in the audit log)")
    calp.add_argument("--keep", metavar="REASON",
                      help="seen, kept: the estimate stays for this reason, off the review list until new events")
    calp.add_argument("--review", action="store_true",
                      help="the review list: risks whose observed events disagree with their estimate")
    calp.add_argument("--all", action="store_true", help="with --review: also those decided since their last event")
    sub.add_parser("risks", help="list risks with analytical expected annual loss")

    sim = sub.add_parser("simulate", help="run a Monte Carlo simulation")
    sim.add_argument("--engine", choices=["analytic", "monte_carlo"],
                     help="analytic: exact via FFT; monte_carlo: simulation (default: from config)")
    sim.add_argument("--trials", type=int, help="Monte Carlo only (default: from config)")
    sim.add_argument("--seed", type=int, help="Monte Carlo only (default: from config)")
    sim.add_argument("--inherent", action="store_true", help="ignore controls (residual specs)")
    sim.add_argument("--customer", help="only the risks to this customer's services")
    sim.add_argument("--their-loss", action="store_true", help="with --customer: the customer's own loss")
    sim.add_argument("--compare", action="store_true", help="show inherent and residual")
    sim.add_argument("--json", metavar="FILE", help="also write the full report to FILE")
    sim.add_argument("--label", help="name the run, e.g. 'Board meeting 2026-12-01'")
    sim.add_argument("--no-cache", action="store_true", help="recalculate even if a stored run matches")

    anp = sub.add_parser("anonymise", aliases=["anonymize"],
                         help="make real data anonymous before it is shared: a data export (.json) or an "
                              "assessment sheet (.xlsx) (docs/ANONYMISE.md)")
    anp.add_argument("file", help="the data export (.json, File > Export data) or a sheet (.xlsx)")
    anp.add_argument("out", help="the anonymous file to write (the same kind)")
    anp.add_argument("--danish-excel", action="store_true", help="the key opens in columns in a Danish Excel")
    anp.add_argument("--key", metavar="FILE", help="also write which pseudonym was which (CSV); keep it yourself, "
                                                   "never share it")
    anp.add_argument("--keep-amounts", action="store_true", help="leave the amounts as they are")
    anp.add_argument("--factor", type=float, help="multiply the amounts by this (default: a random factor that is "
                                                  "not shown)")

    asp = sub.add_parser("assess", help="a local FAIR analysis of a sheet with three-point estimates, in a workspace "
                                        "of its own (the main analysis is not touched)")
    asp.add_argument("file", help="the workbook (.xlsx)")
    asp.add_argument("--sheet", help="the sheet (default: the first with the right columns)")
    asp.add_argument("--column", action="append", default=[], metavar="FIELD=HEADER",
                     help="the header of a field if it is not recognised, e.g. freq_min='Hyppighed min'")
    asp.add_argument("--out", help="the result workbook (default: <file>-analysis.xlsx here)")
    asp.add_argument("--title", help="a name for the analysis (default: the file name)")
    asp.add_argument("--shapes", metavar="S1,S2,S3,S4,S5",
                     help="the PERT shape for confidence 1-5, e.g. 2,3,4,5,6 (default: 4 for all, classic PERT)")
    asp.add_argument("--trials", type=int, default=100_000, help="simulated years (default 100,000)")
    asp.add_argument("--seed", type=int, default=42, help="seed (default 42)")
    asp.add_argument("--level", type=float, default=95, help="the tail: TVaR at this percentile (default 95)")
    asp.add_argument("--replace", action="store_true", help="replace an earlier analysis with the same name")
    tail = sub.add_parser("tail", help="which risks, units and categories cause the bad years (TVaR split)")
    tail.add_argument("--level", type=float, default=99, help="the tail: TVaR at this percentile (default 99)")
    tail.add_argument("--trials", type=int, default=100_000, help="simulated years (default 100,000)")
    tail.add_argument("--seed", type=int, default=42, help="seed (default 42)")
    tail.add_argument("--inherent", action="store_true", help="before controls")
    tail.add_argument("--engine", choices=("auto", "analytic", "independent", "monte_carlo"), default="auto",
                      help="auto: exact where the risks are independent, else Monte Carlo (default); independent: "
                           "exact, leaving correlations and the drivers' variation out")
    tail.add_argument("--json", metavar="FILE", help="also write the full result to FILE")

    sens = sub.add_parser("sensitivity", help="which estimates the total depends on most: each risk's frequency "
                                              "and loss moved down and up, exactly")
    sens.add_argument("--swing", type=float, default=0.2, help="how far each estimate is moved (default 0.2: ±20%%)")
    sens.add_argument("--measure", choices=("p99", "p80", "mean"), default="p99", help="the figure (default p99)")
    sens.add_argument("--top", type=int, default=15, help="how many inputs to list (default 15)")
    sens.add_argument("--json", metavar="FILE", help="also write the full result to FILE")

    ttc = sub.add_parser("time-to-close", help="how long vulnerabilities or findings stay open, with those still open "
                                               "counted")
    ttc.add_argument("--findings", action="store_true", help="the findings (default: the vulnerabilities)")
    ttc.add_argument("--days", type=float, nargs="+", default=[14, 30, 90], help="default 14 30 90")
    cmp_ = sub.add_parser("compare", help="how often something happens at each supplier, sharing what is known of them all")
    cmp_.add_argument("--units", action="store_true", help="the units instead of the suppliers")
    cmp_.add_argument("--category", help="only the observations of this category")
    cmp_.add_argument("--since", metavar="DATE", help="when recording began (default: the first observation)")
    bst = sub.add_parser("best-sets", help="the sets of planned controls that no other set beats, by first-year cost")
    bst.add_argument("--insurance", action="store_true", help="the proposed policies can be chosen too")

    voi = sub.add_parser("worth-knowing", help="which estimate is worth improving, because it could change whether a "
                                               "planned control pays for itself (value of information)")
    voi.add_argument("--effect-factor", type=float, default=2.0,
                     help="how uncertain the controls' effects are: their odds divided by and times this (default 2)")
    voi.add_argument("--remaining", type=float, default=0.5,
                     help="the part of an estimate's uncertainty that a study leaves (default 0.5: half)")
    voi.add_argument("--top", type=int, default=10, help="how many estimates to list (default 10)")
    voi.add_argument("--json", metavar="FILE", help="also write the full result to FILE")

    rst = sub.add_parser("reverse-stress", help="what breaks a limit: which risks reach it together, and how much worse than "
                                                "estimated it takes")
    rst.add_argument("--limit", type=float, help="the loss a year that must not be reached (default: from the appetite)")
    rst.add_argument("--chance", type=float, help="the share of the years it is accepted in (default: the appetite's, or 0.01)")
    rst.add_argument("--unit", help="only this unit's risks: its name or id")
    weak = sub.add_parser("weak-links", help="which supplier, subcontractor or asset takes most services down with it")
    weak.add_argument("--top", type=int, default=15, help="how many to list (default 15)")
    lat = sub.add_parser("late-fixes", help="which open vulnerabilities will probably not be fixed in time")
    lat.add_argument("--days", type=int, default=30, help="in time is within this many days (default 30)")
    lat.add_argument("--top", type=int, default=20, help="how many to list (default 20)")
    cau = sub.add_parser("common-causes", help="how often risks with a common cause happen together, and what one says about "
                                               "the others")
    for name, what in (("happened", "a risk that happened this year"), ("not-happened", "a risk that did not"),
                       ("bad-year", "a driver having a 1-in-10 bad year"), ("good-year", "a driver that is not")):
        cau.add_argument(f"--{name}", action="append", default=[], metavar="NAME", help=f"{what}: its name or id (repeatable)")
    exp = sub.add_parser("expert-weights", help="whose estimates should weigh most, from questions with a known answer (Cooke)")
    exp.add_argument("file", nargs="?", help="the answers (.csv or .xlsx)")
    exp.add_argument("--template", metavar="FILE", help="write a template to FILE instead")
    for one in (rst, weak, lat, cau, exp):
        one.add_argument("--json", metavar="FILE", help="also write the full result to FILE")

    card = sub.add_parser("model-card", help="what the figures rest on, how far they are checked, and the "
                                             "conditions for using them (Markdown)")
    card.add_argument("--run", metavar="ID", help="the card of an analysis run (its id)")
    card.add_argument("--period", metavar="KEY", help="the card kept with a closed period, as it was at closing")
    card.add_argument("--checks", action="store_true", help="also the dependence bounds and the ranges (slower)")
    card.add_argument("--out", metavar="FILE", help="write the Markdown to FILE instead of printing it")
    card.add_argument("--json", metavar="FILE", help="also write the full card to FILE")

    mrep = sub.add_parser("report", help="the report for management and the board, as Word or PowerPoint "
                                         "(docs/MANAGEMENT_REPORT.md)")
    mrep.add_argument("out", help="the file to write: .docx (Word) or .pptx (PowerPoint)")
    mrep.add_argument("--unit", metavar="ID", help="only this business unit (with the units below it)")
    mrep.add_argument("--language", choices=["en", "da"], default="en", help="the report's language (default en)")

    reg = sub.add_parser("register", help="the risk register for reading, as Excel or CSV (docs/RISK_REGISTER.md)")
    reg.add_argument("out", help="the file to write: .xlsx (Excel) or .csv (the same figures, for a reporting tool)")
    reg.add_argument("--unit", help="only this unit and those below it: its name, number or id")
    reg.add_argument("--risk", action="append", metavar="NAME", help="only this risk (name or id; can be repeated)")
    reg.add_argument("--language", choices=["en", "da"], default="en", help="the workbook's language (default en)")
    reg.add_argument("--danish-excel", action="store_true", help="CSV that opens in columns in a Danish Excel: "
                                                                 "separated with ; and with 1234,5")

    unc = sub.add_parser("uncertainty", help="the figures as ranges from the uncertainty of the estimates (by "
                                             "their source, calibration or the risk's own factors)")
    unc.add_argument("--draws", type=int, default=100, help="draws of the estimates (default 100)")
    unc.add_argument("--seed", type=int, default=42, help="seed (default 42)")
    unc.add_argument("--factors", action="store_true", help="also list each risk's factors and where they come from")
    unc.add_argument("--common", type=float, help="the share of an estimate's error all estimates share (default 0.25)")
    unc.add_argument("--shared", type=float, help="the share estimates of the same basis share (default 0.5)")
    unc.add_argument("--json", metavar="FILE", help="also write the full result to FILE")

    bnd = sub.add_parser("bounds", help="the total with independent risks, as modelled and with full correlation, "
                                        "and how steady the simulation is across seeds")
    bnd.add_argument("--trials", type=int, default=50_000, help="simulated years per seed (default 50,000)")
    bnd.add_argument("--seeds", type=int, default=5, help="how many seeds, 1, 2, ... (default 5)")
    bnd.add_argument("--inherent", action="store_true", help="before controls")
    bnd.add_argument("--json", metavar="FILE", help="also write the full result to FILE")

    apx = sub.add_parser("approx", help="the total as a lognormal and a gamma with its exact mean and variance, "
                                        "per category too, beside Monte Carlo")
    apx.add_argument("--trials", type=int, default=100_000, help="simulated years for the comparison (default 100,000)")
    apx.add_argument("--seed", type=int, default=42, help="seed (default 42)")
    apx.add_argument("--inherent", action="store_true", help="before controls")
    apx.add_argument("--no-compare", action="store_true", help="only the approximation, no simulation")

    hm = sub.add_parser("heatmap", help="the quantitative heat map: each risk by events a year and loss per event "
                                        "(log scales), with lines of equal expected annual loss")
    hm.add_argument("--svg", metavar="FILE", help="write the map as an SVG picture")
    hm.add_argument("--tail", type=float, metavar="LEVEL",
                    help="also each risk's contribution to TVaR at LEVEL (e.g. 99): exact where the risks are "
                         "independent, else by Monte Carlo (see --engine); with --svg "
                         "a second picture FILE-tail.svg has it as y")
    hm.add_argument("--trials", type=int, default=100_000, help="simulated years for --tail (default 100,000)")
    hm.add_argument("--engine", choices=("auto", "analytic", "independent", "monte_carlo"), default="auto",
                    help="for --tail, as in 'riskmesh tail'")
    hm.add_argument("--seed", type=int, default=42, help="seed for --tail (default 42)")
    hm.add_argument("--inherent", action="store_true", help="before controls")
    hm.add_argument("--json", metavar="FILE", help="also write the full result to FILE")
    own = sub.add_parser("owners", help="risks without an owner, or owned twice, in the line and each structure "
                                        "that places accountability")
    own.add_argument("--risk", help="show (or with --set change) one risk's owners")
    own.add_argument("--set", nargs=2, metavar=("DIMENSION", "PERSON"),
                     help="name the risk's owner in a structure; PERSON '-' removes it")
    ovl = sub.add_parser("overlap", help="risks that may describe the same loss (from their scenarios and the "
                                         "scenario overlap reference data), so may count twice")
    ovl.add_argument("--risk", help="with --scenarios: the risk to give scenarios")
    ovl.add_argument("--scenarios", nargs="+", metavar="ID", help="the risk's scenario ids; '-' removes them")
    scl = sub.add_parser("scales", help="scales for consequences that are not money (safety, reputation ...)")
    scl.add_argument("--add", metavar="NAME", help="add a scale")
    scl.add_argument("--levels", nargs="+", help="a description of each level, lowest first")
    scl.add_argument("--base", type=float, help="what avoiding level 1 is worth")
    scl.add_argument("--factor", type=float, help="the amount rises by this factor per level")
    nmo = sub.add_parser("non-monetary", help="the expected annual amount to avoid consequences that are not money, "
                                              "beside the economic loss")
    nmo.add_argument("--inherent", action="store_true", help="before controls")

    runs = sub.add_parser("runs", help="stored analysis runs")
    runs_sub = runs.add_subparsers(dest="runs_command", required=True)
    runs_sub.add_parser("list", help="list runs, newest first")
    for name, text in (("show", "print a stored report"), ("reproduce", "recalculate and compare")):
        rp = runs_sub.add_parser(name, help=text)
        rp.add_argument("run", help="run number (e.g. 17) or id")
    lb = runs_sub.add_parser("label", help="name a run")
    lb.add_argument("run")
    lb.add_argument("label")

    bk = sub.add_parser("backup", help="complete backup incl. audit trail, runs and users (JSON)")
    bk.add_argument("file")
    rs = sub.add_parser("restore", help="restore a backup into empty storage; refused unless its audit chain verifies")
    rs.add_argument("file")
    rs.add_argument("--force", action="store_true", help="delete existing data first")
    rs.add_argument("--accept-failed-verification", action="store_true",
                    help="restore a backup whose audit chain or data do not verify (to recover a damaged system)")
    rs.add_argument("--accept-lost-anchors", action="store_true",
                    help="restore a backup that lacks anchors the storage has (it is older than they are)")

    syn = sub.add_parser("sync", help="bring in what ContractMesh and AssuranceMesh own ([integration] in the config)")
    syn.add_argument("--remove-missing", action="store_true",
                     help="delete here what the application that owns it no longer has (without it, it is listed)")
    syn.add_argument("--take-out-effects", action="store_true",
                     help="also take the built-in effect of controls that are no longer implemented out of their risks")
    syn.add_argument("--preview", action="store_true", help="show what it would change, also in the figures, and change "
                                                            "nothing")
    syn.add_argument("--unit", help="the unit to put new services and controls in: its name, number or id (can be "
                                       "changed afterwards)")
    syn.add_argument("--last", action="store_true", help="only show when each application was last synced")
    exp = sub.add_parser("export", help="export all data to a JSON file")
    exp.add_argument("file")
    imp = sub.add_parser("import", help="import a JSON export (replaces data)")
    imp.add_argument("file")
    imp.add_argument("--merge", action="store_true", help="keep existing data")

    aud = sub.add_parser("audit", help="show or verify the audit log")
    aud_sub = aud.add_subparsers(dest="audit_command", required=True)
    ver = aud_sub.add_parser("verify", help="check the hash chain and the data against it")
    ver.add_argument("--chain-only", action="store_true", help="do not compare the stored data")
    ver.add_argument("--against", metavar="FILE",
                     help="a copy of the anchors kept elsewhere (audit anchors --export): the log must contain them")
    kg = aud_sub.add_parser("keygen", help="create a key for signing anchors (Ed25519 and ML-DSA-65)")
    kg.add_argument("path", nargs="?", default="riskmesh-audit-key.pem")
    kg.add_argument("--force", action="store_true")
    an = aud_sub.add_parser("anchor", help="sign and/or time-stamp the current chain head")
    an.add_argument("--reason")
    al = aud_sub.add_parser("anchors", help="list anchors")
    al.add_argument("--export", metavar="FILE", help="write them to a file, to keep away from the database")
    log_ = aud_sub.add_parser("log", help="show the newest audit entries")
    log_.add_argument("--limit", type=int, default=20)
    log_.add_argument("--entity", help="history of one entity id")
    log_.add_argument("--by", metavar="USER", help="only this user's (part of the name is enough)")
    log_.add_argument("--action", type=str.upper, help="only this action, e.g. DELETE, IMPORT, RESTORE")
    log_.add_argument("--since", metavar="DATE", help="from this day (YYYY-MM-DD, UTC)")
    log_.add_argument("--until", metavar="DATE", help="to and including this day (YYYY-MM-DD, UTC)")

    srv = sub.add_parser("serve", help="start the REST API")
    srv.add_argument("--host", help="default: [api] host")
    srv.add_argument("--port", type=int, help="default: [api] port")
    srv.add_argument("--reload", action="store_true")
    srv.add_argument("--workers", type=int, default=1, help="worker processes (needs the SQL or Neo4j backend)")

    sub.add_parser("gui", help="start the desktop application")

    per = sub.add_parser("period", help="close reporting periods and compare them")
    per_sub = per.add_subparsers(dest="period_command", required=True)
    pc = per_sub.add_parser("close", help="freeze the figures of a period: 2026, 2026-Q4 or 2026-11")
    pc.add_argument("key")
    pc.add_argument("--note")
    pc.add_argument("--accept", type=int, metavar="RUN", help="accept the uncertain figures of this run number")
    pc.add_argument("--reason", help="why they are accepted (recorded in the audit log)")
    per_sub.add_parser("prepare", help="calculate the figures for the next closing (close does it if needed)")
    pro = per_sub.add_parser("reopen", help="unfreeze a closed period (its figures are kept as an earlier version)")
    pro.add_argument("key")
    pro.add_argument("--reason", required=True, help="why it is reopened (recorded in the audit log)")
    per_sub.add_parser("list", help="closed periods")
    pcmp = per_sub.add_parser("compare", help="compare two closed periods")
    pcmp.add_argument("a")
    pcmp.add_argument("b")
    ptr = per_sub.add_parser("trend", help="a figure over all closed periods")
    ptr.add_argument("--metric", default="eal_residual")
    ptr.add_argument("--level", default="total", choices=["total", "unit", "category", "risk"])
    ptr.add_argument("--entity", help="unit id, category or risk id")
    per_sub.add_parser("export", help="all period facts as CSV").add_argument("file")
    ptn = per_sub.add_parser("transitions", help="how the risks moved between heat-map levels: two periods, "
                                                  "or --type for every consecutive pair")
    ptn.add_argument("a", nargs="?")
    ptn.add_argument("b", nargs="?")
    ptn.add_argument("--type", choices=["year", "quarter", "month"])
    ptn.add_argument("--inherent", action="store_true", help="the scores before controls")
    per_sub.add_parser("backtest", help="test a closed period's forecast against the incidents of the year after "
                                        "it").add_argument("key")
    per_sub.add_parser("accuracy", help="closed figures that may be inaccurate (before analytic-3, closing-1, "
                                        "or drivers with correlations before closing-3); only shows them")

    usr = sub.add_parser("users", help="manage users who log in to the API / web app")
    usr_sub = usr.add_subparsers(dest="users_command", required=True)
    usr_sub.add_parser("list", help="list users")
    ca = usr_sub.add_parser("create-admin", help="create an administrator (asks for the password)")
    ca.add_argument("username")
    cu = usr_sub.add_parser("create", help="create a user (asks for the password)")
    cu.add_argument("username")
    cu.add_argument("--role", choices=["viewer", "editor", "admin"], default="viewer")
    cu.add_argument("--name", help="display name")
    cu.add_argument("--email")
    pw = usr_sub.add_parser("password", help="set a user's password (asks for it)")
    pw.add_argument("username")
    pw.add_argument("--revoke-tokens", action="store_true", help="also end the user's API tokens")
    rl = usr_sub.add_parser("role", help="change a user's role")
    rl.add_argument("username")
    rl.add_argument("role", choices=["viewer", "editor", "admin"])
    for name, text in (("deactivate", "block a user (keeps the history)"), ("activate", "unblock a user")):
        usr_sub.add_parser(name, help=text).add_argument("username")
    tk = usr_sub.add_parser("token", help="create an API token for scripts (shown once)")
    tk.add_argument("username")
    tk.add_argument("--name", default="script")
    tk.add_argument("--days", type=int, default=365, help="expires after this many days (default: 365; 0 = never)")

    cfg = sub.add_parser("config", help="create or show the configuration file")
    cfg_sub = cfg.add_subparsers(dest="config_command", required=True)
    init = cfg_sub.add_parser("init", help="write a commented riskmesh.toml")
    init.add_argument("path", nargs="?", help="where to write it (default: ./riskmesh.toml)")
    init.add_argument("--user-dir", action="store_true", help="write it to your user config folder")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    cfg_sub.add_parser("show", help="print the effective settings (secrets masked)")
    cfg_sub.add_parser("path", help="print which configuration file is used")
    return p


def _loopback(host: str) -> bool:
    """Only this computer can reach a server bound to `host`."""
    import ipaddress
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False   # a name: it may resolve to anything


def _frameworks(svc: Any, args: argparse.Namespace) -> int:
    """riskmesh frameworks template|import|list|coverage"""
    if args.frameworks_command == "template":
        try:
            with open(args.file, "xb") as out_file:
                out_file.write(svc.framework_template(not args.empty))
        except FileExistsError:
            print(f"Error: {args.file} exists already.", file=sys.stderr)
            return 1
        print(f"Wrote {args.file}. Fill in your own titles (the standard's are copyrighted), then: "
              f"riskmesh frameworks import {args.file} --name \"ISO/IEC 27001:2022\"")
        return 0
    if args.frameworks_command == "sources":
        from ..domain import frameworks as fwk
        data = json.loads(files.read_at_most(args.file, fwk.MAX_SOURCE_BYTES).decode("utf-8-sig"))
        if not fwk.is_scf(data):
            print("Error: this is not the full Secure Controls Framework (scf-full-*.json).", file=sys.stderr)
            return 1
        for framework, count in fwk.scf_frameworks(data):
            default = fwk.SCF_DEFAULT.get(framework)
            print(f"{count:>6}  {_plain(framework)}" + (f'   (default, prefix "{default}")' if default is not None else ""))
        return 0
    if args.frameworks_command == "import":
        from ..domain import frameworks as fwk
        maps = None
        if args.map:
            maps = {}
            for m in args.map:
                framework, sep, prefix = m.partition("=")
                if not sep or not framework.strip():
                    print(f"Error: --map {m!r} must be FRAMEWORK=PREFIX.", file=sys.stderr)
                    return 1
                maps[framework.strip()] = prefix.lstrip()
        content = files.read_at_most(args.file, fwk.MAX_SOURCE_BYTES)
        name = os.path.basename(args.file)
        shown = svc.preview_reference_data(content, name, args.name, None, maps)
        if shown["type"] != reference.FRAMEWORK:
            print(f"Error: this is {shown['type_label']}, not a control framework.", file=sys.stderr)
            return 1
        _print_reference(shown)
        if args.check:
            return 1 if shown["errors"] else 0
        if not shown["can_be_stored"]:
            print("Not stored.", file=sys.stderr)
            return 1
        stored = svc.import_reference_data(content, name, args.name, None, None, shown["sha256"], maps)
        print(f"\nStored as {stored['name']} no. {stored['number']}. No risk or calculation was changed.")
        return 0
    if args.frameworks_command == "decide":
        if args.undecided:
            svc.clear_applicability(args.framework or "", args.control)
            print(f"{args.control}: not decided.")
            return 0
        risk_ids = []
        for written in args.risk:
            matches = [r for r in svc.list_risks() if written in (r.id, r.name)
                       or r.name.casefold() == written.strip().casefold()]
            if len({r.id for r in matches}) != 1:
                print(f"Error: {'no' if not matches else 'more than one'} risk called {_plain(written)}.",
                      file=sys.stderr)
                return 1
            risk_ids.append(matches[0].id)
        d = svc.set_applicability(args.framework or "", args.control, args.applicable, args.why,
                                  risk_ids=risk_ids)
        risk_names = {r.id: r.name for r in svc.list_risks()}
        print(f"{d.control} in {d.framework}: {'relevant' if d.applicable else 'not relevant'}"
              + (f", because of {', '.join(_plain(risk_names[r]) for r in d.risk_ids)}" if d.risk_ids else "")
              + (f" ({_plain(d.justification)})" if d.justification else "") + ".")
        return 0
    if args.frameworks_command == "soa":
        try:
            with open(args.file, "xb") as out_file:
                out_file.write(svc.statement_of_applicability(args.framework))
        except FileExistsError:
            print(f"Error: {args.file} exists already.", file=sys.stderr)
            return 1
        print(f"Wrote {args.file}.")
        return 0
    if args.frameworks_command == "soa-import":
        content = files.read_at_most(args.file, files.MAX_UPLOAD_BYTES)
        done = svc.import_applicability(args.framework or "", content, os.path.basename(args.file))
        print(f"{done['framework']}: {done['rows']} decisions read, {done['changed']} stored, "
              f"{done['unchanged']} unchanged.")
        for line in done["skipped"]:
            print(f"  left out: {_plain(line)}")
        return 0
    if args.frameworks_command == "list":
        items = svc.control_frameworks()
        for item in items:
            print(f"{_plain(item['name'])}  {item['controls']} controls  {item['date']}"
                  + (f"  version {_plain(item['version'])}" if item["version"] else ""))
        if not items:
            print("No control framework yet: riskmesh frameworks template FILE.xlsx")
        return 0
    cov = svc.framework_coverage(args.name, args.unit)
    print(f"{_plain(cov['framework']['name'])}: {cov['controls']} controls. Covered {cov['covered']}, partly "
          f"{cov['partly']}, only planned {cov['planned']}, no control of yours {cov['none']}.")
    soa = cov["applicability"]
    print(f"Statement of applicability: {soa['relevant']} relevant ({soa['risk_based']} justified by a risk, "
          f"{soa['relevant_without_reason']} without any reason), {soa['not_relevant']} not relevant, "
          f"{soa['undecided']} not decided; {soa['gaps']} relevant without a control.")
    for t in cov["themes"]:
        print(f"  {_plain(t['theme'] or '-'):<24} covered {t['covered']:>3}  partly {t['partly']:>3}  "
              f"planned {t['planned']:>3}  none {t['none']:>3}")
    print()
    applies = {True: "relevant", False: "not rel.", None: "-"}
    for row in cov["rows"]:
        gap = row["applicable"] is True and row["status"] == "none"
        if row["status"] == "none" and not args.all and not gap:
            continue
        names = ", ".join(_plain(c["name"]) for c in row["controls"]) or ("GAP" if gap else "-")
        print(f"{_plain(row['id']):<12}{applies[row['applicable']]:<10}{row['status']:<9}"
              f"{row['expected_loss']:>14,.0f}  {row['open_findings']} open findings  {names[:70]}")
    if cov["unknown_references"]:
        print("\nReferences of your controls that the catalogue does not have:")
        for u in cov["unknown_references"]:
            print(f"  {_plain(u['reference'])}: {', '.join(_plain(n) for n in u['controls'])}")
    print("\n" + cov["note"])
    return 0


def _anonymise(args: argparse.Namespace) -> int:
    """Without a workspace: it reads one file and writes another."""
    from ..services import anonymize as an
    kind = os.path.splitext(args.file)[1].lower()
    if kind not in (".json", ".xlsx") or os.path.splitext(args.out)[1].lower() != kind:
        print("The file must be a data export (.json) or a sheet (.xlsx), and the result the same kind.",
              file=sys.stderr)
        return 1
    if os.path.abspath(args.out) == os.path.abspath(args.file):
        print("Write the anonymous file next to the original, not over it.", file=sys.stderr)
        return 1
    factor = 1.0 if args.keep_amounts else (args.factor or an.random_factor())
    names = an.Pseudonyms()
    try:
        with open(args.file, "rb") as source:
            content = source.read()
        if kind == ".json":
            result = json.dumps(an.anonymise_export(json.loads(content.decode("utf-8")), factor, names), indent=1)
            with open(args.out, "x", encoding="utf-8") as out_file:
                out_file.write(result)
        else:
            sheet_bytes = an.anonymise_workbook(content, factor, names)
            with open(args.out, "xb") as out_bytes:
                out_bytes.write(sheet_bytes)
    except FileExistsError:
        print(f"{args.out} already exists: choose another name.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
        print(f"Could not read {args.file}: {e}", file=sys.stderr)
        return 1
    print(f"Anonymous copy written to {args.out}: {len(names.by_text)} texts replaced"
          + ("" if args.keep_amounts else ", the amounts multiplied by a factor that is not shown") + ".")
    if args.key:
        with open(args.key, "x", encoding="utf-8-sig", newline="") as key_file:     # with BOM, so Excel shows æøå
            key_file.write(an.key_file(names, args.danish_excel))
        print(f"The key is in {args.key}. Keep it yourself: it undoes the anonymisation.")
    kept = an.kept(names)
    if kept:
        print("Kept as they are (fixed values and single words). Check that none of them identifies you:")
        print("  " + ", ".join(kept))
    print("Open the result and look through it before you share it.")
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.command == "serve":   # a server logs every sign-in, also the ones that succeed
        logging.getLogger("riskmesh.security").setLevel(logging.INFO)
    if args.command == "config" and args.config_command == "init":
        target = Path(args.path) if args.path else (
            user_config_dir() / FILE_NAME if args.user_dir else Path.cwd() / FILE_NAME)
        try:
            print(f"Wrote {write_template(target, overwrite=args.force)}")
        except OSError as e:   # it exists, it is a link or a folder, or it cannot be written
            print(f"Error: {e}", file=sys.stderr)
            return 1
        return 0

    if args.command == "assess":
        return _assess(args)
    if args.command in ("anonymise", "anonymize"):
        return _anonymise(args)

    try:
        settings = load_settings(args.config)
    except (OSError, ValueError) as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        return 1
    if args.workspace:
        try:
            settings = settings.for_workspace(args.workspace)
        except KeyError as e:
            print(f"Configuration error: {e.args[0]}", file=sys.stderr)
            return 1
    if args.backend:
        settings.backend = args.backend

    if args.command == "workspaces":
        for ws in settings.workspace_info():
            here = settings.for_workspace(ws["id"])
            where = {"json": here.json_path, "sql": without_password(here.sql_url), "neo4j": f"{here.neo4j_uri} "
                     f"database {here.neo4j_database}"}.get(here.backend, "in memory")
            mark = "*" if ws["id"] == settings.workspace else " "
            print(f"{mark} {ws['id']:<16} {ws['title']:<32} {here.backend:<6} {where}")
        if not settings.workspaces:
            print("Only the default workspace ([storage]); add [workspaces.<id>] tables to riskmesh.toml for more.")
        return 0

    if args.command == "config":
        if args.config_command == "path":
            print(settings.config_file or "No configuration file found; using defaults and environment variables.")
        else:
            print(f"# file: {settings.config_file or '(none - defaults)'}")
            for key, value in settings.public().items():
                if key != "config_file":
                    print(f"{key:<18} = {value}")
        return 0

    if args.command == "gui":
        from ..gui import main as gui_main
        return gui_main(settings)

    if args.command == "serve":
        import uvicorn
        if settings.config_file:
            os.environ["RISKMESH_CONFIG"] = settings.config_file
        os.environ["RISKMESH_BACKEND"] = settings.backend
        if args.workspace:  # the API's default workspace (requests may pick another with X-Workspace)
            os.environ["RISKMESH_WORKSPACE"] = args.workspace
        if args.workers > 1 and settings.backend in ("json", "memory"):
            print("Error: several workers need the sql or neo4j backend (json/memory are one process).",
                  file=sys.stderr)
            return 1
        host = args.host or settings.api_host
        if settings.auth_mode == "none" and not _loopback(host):
            if not settings.api_key and os.environ.get("RISKMESH_ALLOW_OPEN") != "1":
                print(f"Error: login is off (auth.mode = none) and {host} can be reached from other computers: "
                      "anyone there could read and change everything. Turn login on (RISKMESH_AUTH_MODE=local, "
                      "oidc or local+oidc), set an API key, serve on 127.0.0.1 - or, if a proxy in front does the "
                      "login, set RISKMESH_ALLOW_OPEN=1.", file=sys.stderr)
                return 1
            print("WARNING: login is off (auth.mode = none) and the API can be reached from other computers"
                  + (" by anyone with the API key." if settings.api_key else ": anyone can read and change everything."),
                  file=sys.stderr)
        import shutil
        import tempfile

        from .attempts import PATH_VARIABLE
        folder = tempfile.mkdtemp(prefix="riskmesh-")  # only this user can open it
        os.environ[PATH_VARIABLE] = os.path.join(folder, "attempts.db")  # all workers count together
        try:
            uvicorn.run("riskmesh.presentation.api:create_app", factory=True, workers=args.workers,
                        host=host, port=args.port or settings.api_port, reload=args.reload)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        return 0

    if args.command == "sandbox":
        return _sandbox(args, settings)

    args.integration = (settings.contractmesh_url, settings.assurancemesh_url)
    args.engine = getattr(args, "engine", None) or settings.engine
    args.trials = getattr(args, "trials", None) or settings.n_trials
    if getattr(args, "seed", None) is None:
        args.seed = settings.seed

    try:
        svc = _open(args, settings)
        global CURRENCY
        CURRENCY = svc.currency_code
        with svc.repo:
            svc.reason = args.reason
            if args.copula or args.degrees_of_freedom is not None or args.tail_stress is not None:
                kind = args.copula or ("t" if args.degrees_of_freedom is not None else svc.copula.kind)
                svc.set_copula(kind, args.degrees_of_freedom if args.degrees_of_freedom is not None else
                               svc.copula.degrees_of_freedom,
                               args.tail_stress if args.tail_stress is not None else svc.copula.tail_stress)
            notice = svc.demo_notice()
            if notice and args.command != "demo":
                print(f"*** {notice} ***", file=sys.stderr)  # on stderr: output for other programs is unchanged
            if svc.is_sandbox:
                print(f"*** {svc.sandbox_notice()} ***", file=sys.stderr)
            return run(args, svc)
    except DomainError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _sandbox(args, settings) -> int:
    """riskmesh sandbox ...: the register is in the workspace, so this runs there."""
    if settings.sandbox:
        print(f"Error: run 'riskmesh sandbox' in the workspace (-w {settings.workspace}), not in a sandbox.",
              file=sys.stderr)
        return 1
    try:
        svc = _open(args, settings)
        with svc.repo:
            svc.reason = args.reason
            cmd = args.sandbox_command
            if cmd == "list":
                found = svc.list_sandboxes(include_deleted=args.all)
                if not found:
                    print("No sandboxes. Make one with: riskmesh sandbox create \"<title>\" [--copy | --unit UNIT]")
                for r in found:
                    view = svc.sandbox_view(r)
                    print(f"{settings.workspace}~{r.slug:<24} {view['state']:<9} expires {r.expires_on}  "
                          f"owner {r.owner:<12} {r.title}")
                return 0
            if cmd == "create":
                units = []
                for name in args.unit:
                    unit = _find(svc.list_business_units(), name)
                    if unit is None:
                        raise NotFoundError(f"Business unit '{name}' not found.")
                    units.append(unit.id)
                source = "units" if units else "copy" if args.copy else "empty"
                record = bootstrap.create_sandbox(svc, settings, args.title, args.expires, args.purpose, source, units)
                print(f"Sandbox '{record.title}' made ({source}), expires {record.expires_on}.")
                print(f"Work in it with: riskmesh -w {settings.workspace}~{record.slug} <command>")
            elif cmd == "extend":
                record = bootstrap.extend_sandbox(svc, settings, args.slug, args.expires)
                print(f"Sandbox '{record.slug}' now expires {record.expires_on}.")
            elif cmd == "archive":
                record = bootstrap.archive_sandbox(svc, settings, args.slug)
                print(f"Sandbox '{record.slug}' is archived: read-only, and its data is kept.")
            elif cmd == "promote":
                return _promote(args, svc, settings)
            elif cmd == "delete":
                if not args.yes:
                    print(f"Deleting sandbox '{args.slug}' removes its data for good. Run again with --yes to confirm.",
                          file=sys.stderr)
                    return 1
                record, error = bootstrap.delete_sandbox(svc, settings, args.slug)
                print(f"Sandbox '{record.slug}' deleted. Fingerprint of its last export: {record.deleted_fingerprint}")
                if error:
                    print(f"Warning: its file could not be removed: {error}", file=sys.stderr)
                    return 1
            return 0
    except DomainError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _promote(args, svc: RiskService, settings) -> int:
    from ..services.sandboxes import MOVABLE
    sandbox = bootstrap.open_sandbox(svc, settings, args.slug, args.user, "cli")
    with sandbox.repo:
        def find(where: RiskService, text: str) -> str:
            hits = [e.id for cls in MOVABLE for e in where.repo.list(cls)
                    if text in (e.id, getattr(e, "name", None), getattr(e, "title", None))]
            if len(hits) != 1:
                raise NotFoundError(f"'{text}': {'not found' if not hits else 'more than one has that name; use the id'}.")
            return hits[0]
        ids = [find(sandbox, x) for x in args.items]
        mapping = {}
        for pair in args.map:
            left, _, right = pair.partition("=")
            mapping[find(sandbox, left)] = find(svc, right)
        as_new = [find(sandbox, x) for x in args.as_new]
        ids += [i for i in as_new if i not in ids]
        preview = svc.promotion_preview(sandbox, ids, mapping, as_new)
        for item in preview["items"]:
            detail = item.get("reason") or ", ".join(item.get("changes", {}))
            print(f"  {item['status']:<10} {item['kind']:<14} {item['name']}" + (f"  ({detail})" if detail else ""))
        for gap in preview["missing"]:
            print(f"  missing    {gap['kind']:<14} {gap['name'] or gap['id']}  (needed by {', '.join(gap['needed_by'])}): "
                  "move it too, or --map it to one in the workspace")
        if not preview["ok"]:
            print("Nothing moved: resolve the conflicts and missing references first.", file=sys.stderr)
            return 1
        if not args.apply:
            print("Preview only. Run again with --apply to move them.")
            return 0
        result = svc.promote_from(sandbox, ids, preview["preview_hash"], mapping, as_new)
        print(f"Moved {result['moved']} to workspace '{settings.workspace}' (sandbox export {result['fingerprint'][:16]}).")
        return 0


def run(args, svc: RiskService) -> int:
    if args.command == "demo":
        seed_dataset(svc, args.dataset, progress=lambda text: print(f"  {text} ...", file=sys.stderr, flush=True))
        c = svc.dashboard_summary()["counts"]
        print(f"Example data '{args.dataset}' loaded: {c['business_units']} business units, {c['assets']} assets, "
              f"{c['persons']} persons, {c['risks']} risks.")
        print(f"*** {svc.demo_notice()} ***")
        print("See what to look at: riskmesh tour")

    elif args.command == "tour":
        steps = svc.demo_tour()
        if not steps:
            print("The guided tour is for the demo data: load it with `riskmesh demo --dataset demo-history` "
                  "in a workspace of its own.")
        for n, step in enumerate(steps, 1):
            print(f"{n}. {step['title']}\n   {step['text']}\n   Where: {step['where']}")

    elif args.command == "tree":
        print_tree(svc.organisation_tree())

    elif args.command == "org":
        return _organisation(args, svc)

    elif args.command == "risks":
        units = {u.id: u.name for u in svc.list_business_units()}
        print(f"{'Risk':<28}{'Unit':<22}{'Category':<13}{'EAL (residual)':>15}")
        for r in svc.list_risks():
            eal = svc.risk_scores(r)["residual"]["expected_annual_loss"]  # incl. outage consequences
            print(f"{r.name[:27]:<28}{units.get(r.business_unit_id, '?')[:21]:<22}"
                  f"{(r.category or '')[:12]:<13}{eal:>15,.0f}")
            for e in r.events:  # the kinds of events under the risk, each with its own expected loss
                own = risk_model.expected_annual_loss(e.get("residual_frequency") or e["frequency"],
                                                      e.get("residual_impact") or e["impact"])
                print(f"  - {_plain(e['name'])[:47]:<61}{own:>15,.0f}")

    elif args.command == "simulate":
        scope = None
        if args.customer:
            cust = _find(svc.list_customers(), args.customer)
            if not cust:
                print(f"Error: no customer called {args.customer!r}", file=sys.stderr)
                return 1
            scope = f"{'customer-own' if args.their_loss else 'customer'}:{cust.id}"
            print(f"Scope: {cust.name} - " + ("the customer's own loss" if args.their_loss
                                             else "our loss from the risks to its services"))
        if args.compare:
            result = svc.run_analysis("compare", args.engine, args.trials, args.seed, unit_id=scope,
                                      use_cache=not args.no_cache, label=args.label)
            print_report(result["inherent"], "Inherent risk")
            print_report(result["residual"], "Residual risk (after controls)")
            print(f"\nControls reduce expected annual loss by {result['reduction_in_expected_loss']:,.0f}"
                  f" and P99 by {result['reduction_in_p99']:,.0f}")
        else:
            result = svc.run_analysis("single", args.engine, args.trials, args.seed, residual=not args.inherent,
                                      unit_id=scope, use_cache=not args.no_cache, label=args.label)
            print_report(result, "Inherent risk" if args.inherent else "Residual risk")
        print_checks(result["checks"])
        run = result["run"]
        print(f"\nRun #{run['number']} ({'stored result reused' if run['cached'] else 'calculated now'}), "
              f"fingerprint {run['fingerprint'][:16]}" + (f", '{run['label']}'" if run.get("label") else ""))
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Report written to {args.json}")

    elif args.command == "tail":
        if not 100 <= args.trials <= 1_000_000:
            print("Error: --trials must be between 100 and 1,000,000", file=sys.stderr)
            return 1
        result = svc.tail_contributions(args.trials, args.seed, not args.inherent, level=args.level,
                                        engine=args.engine)
        print_tail(result)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Result written to {args.json}")

    elif args.command == "sensitivity":
        result = svc.input_sensitivity(args.swing)
        print_sensitivity(result, args.measure, args.top)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Result written to {args.json}")

    elif args.command == "time-to-close":
        print_time_to_close(svc.time_to_close("findings" if args.findings else "vulnerabilities", args.days))
    elif args.command == "compare":
        print_compare_rates(svc.compare_rates("unit" if args.units else "supplier", args.category, args.since))
    elif args.command == "best-sets":
        print_best_sets(svc.best_sets(args.insurance))

    elif args.command in ("reverse-stress", "weak-links", "late-fixes", "common-causes", "expert-weights"):
        return _question(svc, args)

    elif args.command == "worth-knowing":
        result = svc.value_of_information(args.effect_factor, args.remaining)
        print_value_of_information(result, args.top)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Result written to {args.json}")

    elif args.command == "model-card":
        result = (svc.period_model_card(args.period) if args.period
                  else svc.model_card(run_id=args.run, checks=args.checks))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(result["markdown"])
            print(f"Model card written to {args.out}")
        else:
            print(result["markdown"])
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Result written to {args.json}")

    elif args.command == "report":
        suffix = os.path.splitext(args.out)[1].lower()
        if suffix not in (".docx", ".pptx"):
            raise ValidationError("The file must end in .docx (Word) or .pptx (PowerPoint).")
        make = svc.management_report_docx if suffix == ".docx" else svc.management_report_pptx
        content = make(args.unit, args.language)
        with open(args.out, "wb") as report_file:
            report_file.write(content)
        print(f"Report written to {args.out}")

    elif args.command == "register":
        suffix = os.path.splitext(args.out)[1].lower()
        if suffix not in (".xlsx", ".csv"):
            raise ValidationError("The file must end in .xlsx (Excel) or .csv.")
        chosen = None
        if args.risk:
            chosen = []
            for name in args.risk:
                risk = _find(svc.list_risks(), name)
                if risk is None:
                    raise ValidationError(f"There is no risk called {name!r}.")
                chosen.append(risk.id)
        content = svc.export_register(suffix[1:], svc.find_unit(args.unit) if args.unit else None, chosen,
                                      args.language, args.danish_excel)
        with open(args.out, "wb") as register_file:
            register_file.write(content)
        print(f"Risk register written to {args.out}")

    elif args.command == "uncertainty":
        result = svc.input_uncertainty(args.draws, args.seed, common=args.common, shared=args.shared)
        print_uncertainty(result, args.factors)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Result written to {args.json}")

    elif args.command == "bounds":
        result = svc.dependence_bounds(not args.inherent, n_trials=args.trials, seeds=range(1, args.seeds + 1))
        print_bounds(result)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Result written to {args.json}")

    elif args.command == "approx":
        result = svc.approximate_total(not args.inherent, compare=not args.no_compare, n_trials=args.trials,
                                       seed=args.seed)
        print_approximation(result)

    elif args.command == "heatmap":
        if args.tail is not None and not 100 <= args.trials <= 1_000_000:
            print("Error: --trials must be between 100 and 1,000,000", file=sys.stderr)
            return 1
        result = svc.heatmap(not args.inherent, tail_level=args.tail, n_trials=args.trials, seed=args.seed,
                             tail_engine=args.engine)
        print_heatmap(result)
        if args.svg:
            pictures = [(args.svg, False)]
            if result.get("tail"):
                stem = args.svg[:-4] if args.svg.lower().endswith(".svg") else args.svg
                pictures.append((f"{stem}-tail.svg", True))
            for name, tail_map in pictures:
                with open(name, "w", encoding="utf-8") as f:
                    f.write(heatmap.to_svg(result, tail=tail_map))
                print(f"Map written to {name}")
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            print(f"Result written to {args.json}")

    elif args.command in ("owners", "scales", "non-monetary"):
        return _accountability(args, svc)

    elif args.command == "overlap":
        return _overlap(args, svc)

    elif args.command == "sync":
        from ..services import integration
        if svc.is_sandbox or not any(args.integration):
            raise ValidationError("Nothing to sync: name ContractMesh or AssuranceMesh under [integration] "
                                  "(a sandbox is not synced).")
        if args.last:
            for row in integration.sync_status(svc, *args.integration):
                print(integration.describe_sync(row) + (f": {row['details']}" if row["details"] else ""))
            return 0
        for app, counts in integration.sync(svc, args.integration[0], args.integration[1], unit_id=args.unit,
                                            remove_missing=args.remove_missing, preview=args.preview).items():
            print(f"{app}: {counts['created']} new, {counts['updated']} changed")
            for x in counts.get("controls", []):
                print(f"  '{x['name']}' {(x['state'] or 'no longer in place').replace('_', ' ')}: its effect "
                      + ("counts" if x["factor"] else "counts 0%"))
            for note in counts.get("notes", []):
                print(f"  {note}.")
            for r in counts.get("moved", []):
                print(f"  '{r['risk']}': expected loss a year {r['before']:,.0f} -> {r['after']:,.0f}")
            for x in counts.get("missing", []):
                print(f"  {x['kind'].replace('_', ' ')} '{x['name']}' is no longer in {app}"
                      + (": deleted here" if x["removed"] else ", and still counts here"))
            if any(not x["removed"] for x in counts.get("missing", [])):
                print("  Delete those here too with `riskmesh sync --remove-missing`.")
        if args.preview:
            print("Only a preview: nothing was changed.")
            return 0
        for owned in integration.describe(svc.owned):
            print(f"  kept there: {owned}")
        left = svc.take_out_effects() if args.take_out_effects else svc.effects_left()
        for c in left:
            where = ", ".join(c["risks"]) or "no risk"
            print(f"Control '{c['name']}' is no longer implemented ({c['status'].lower()}). Its effect "
                  + (f"was taken out of: {where}" if args.take_out_effects else f"is still in the estimates of: {where}"))
            if c["driver"]:
                print(f"  It also moved the driver '{c['driver']}': set its level by hand.")
        if left and not args.take_out_effects:
            print("Take it out with `riskmesh sync --take-out-effects`.")
        unproven = [c["name"] for c in svc.unproven_effects(totals=False)["controls"] if c["risks"]]
        if unproven:
            print(f"Not concluded effective, but still in the figures: {', '.join(unproven)}. "
                  "See `riskmesh unproven-effects`.")

    elif args.command == "export":
        with open(args.file, "w", encoding="utf-8") as f:
            json.dump(svc.export_data(), f, indent=2)
        print(f"Exported to {args.file}")

    elif args.command == "backup":
        data = svc.backup_data()
        # it holds password and token hashes: written whole, readable only by its owner
        files.write_private(args.file, json.dumps(data, ensure_ascii=False).encode("utf-8"), overwrite=True,
                            what="a backup")
        print(f"Backup written to {args.file}: audit head #{data['audit_head_seq']} {data['audit_head_hash'][:16]}…, "
              f"checksum {data['content_sha256'][:16]}…")

    elif args.command == "restore":
        raw = files.read_at_most(args.file, files.MAX_IMPORT_BYTES)
        result = svc.restore_data(jsonfile.loads_object(raw, "The backup file"), force=args.force,
                                  accept_failed_verification=args.accept_failed_verification,
                                  accept_lost_anchors=args.accept_lost_anchors)
        print("Restored:", ", ".join(f"{v} {k}" for k, v in result["restored"].items() if v))
        if result["tokens_not_restored"]:
            print(f"Not restored: {result['tokens_not_restored']} login sessions and API keys. "
                  "Users log in again and create new API keys.")
        v = result["verification"]
        print("Audit chain verified" if v["ok"] else f"VERIFICATION FAILED: {v['chain_errors'] + v['data_errors']}")
        return 0 if v["ok"] else 2

    elif args.command == "import":
        raw = files.read_at_most(args.file, files.MAX_IMPORT_BYTES)
        svc.source = f"import:{os.path.basename(args.file)}:sha256:{hashlib.sha256(raw).hexdigest()}"
        counts = svc.import_data(jsonfile.loads_object(raw), replace=not args.merge)
        print("Imported:", ", ".join(f"{v} {k}" for k, v in counts.items()))

    elif args.command == "users":
        return _users(args, svc)

    elif args.command == "period":
        return _period(args, svc)

    elif args.command == "scenarios":
        if args.name:
            sc = next((x for x in svc.list_scenarios() if x.name.lower() == args.name.lower()), None)
            if not sc:
                print(f"Error: no scenario called {args.name!r}", file=sys.stderr)
                return 1
            res = svc.evaluate_scenario(sc.id)
            b, a = res["before"], res["after"]
            print(f"{sc.name}" + (f" ({sc.likelihood})" if sc.likelihood else ""))
            for d in res["drivers"]:
                print(f"  driver {d['name']}: {d['from']:g} -> {d['to']:g}")
            if res["outage"]:
                o = res["outage"]
                print(f"  outage of {o['source']} for {o['hours']:g} hours: {money(o['cost']).strip()} "
                      f"(own {money(o['own_cost']).strip()}, penalties {money(o['penalties']).strip()})")
            for x in res["risks"]:
                print(f"  {x['name']:<32}{money(x['before'])} ->{money(x['after'])}")
            print(f"  total expected loss {money(b['mean']).strip()} -> {money(a['mean']).strip()}, "
                  f"P99 {money(b['p99']).strip()} -> {money(a['p99']).strip()}")
            for ob, oa in zip(b["objectives"], a["objectives"]):
                if ob["breached"] != oa["breached"]:
                    print(f"  objective '{oa['name']}' {'now outside' if oa['breached'] else 'back within'} tolerance")
            return 0
        o = svc.scenario_overview()
        if o["today"]:
            print(f"{'Today':<34}{money(o['today']['mean'])}{money(o['today']['p99'])}")
        for x in o["scenarios"]:
            change = ", ".join(([f"breaks {len(x['newly_breached'])}"] if x["newly_breached"] else []) +
                               ([f"fixes {len(x['resolved'])}"] if x["resolved"] else []))
            print(f"{x['name'][:33]:<34}{money(x['mean'])}{money(x['p99'])}   {change}")
        print("\nColumns: expected annual loss, P99. Details: riskmesh scenarios \"<name>\"")
    elif args.command == "kris":
        if args.apply:
            drv = _find(svc.list_drivers(), args.apply)
            if drv is None:
                print(f"Error: no driver called {args.apply!r}", file=sys.stderr)
                return 1
            print(f"{drv.name}: level {drv.level:g} -> {svc.apply_kri_suggestion(drv.id).level:g}")
            return 0
        if args.outlook is not None:
            wanted = svc.list_kris()
            if args.outlook:
                one = _find(wanted, args.outlook)
                if one is None:
                    print(f"Error: no KRI called {args.outlook!r}", file=sys.stderr)
                    return 1
                wanted = [one]
            for x in wanted:
                print_kri_outlook(svc.kri_outlook(x.id), methods=bool(args.outlook))
            if not args.outlook:
                print("All KRIs together")
                for line in svc.unusual_kri_months()["said"]:
                    print(f"  {line}")
            return 0
        o = svc.kri_overview(months=args.months)
        if not o["kris"]:
            print("No KRIs yet.")
        for x in o["kris"]:
            unit = x["unit"] or ""
            value = "-" if x["value"] is None else f"{x['value']:.1f}{'%' if unit == '%' else ''}"
            trend = " ".join("." if t["value"] is None else f"{t['value']:.0f}" for t in x["trend"])
            print(f"{x['name'][:40]:<41}{value:>9}  {x['status']:<8} trend {trend}")
            if x["why"]:
                print(f"    {x['why']}")
            if x["driver"] and x["driver"]["suggested"] is not None:
                print(f"    -> {x['driver']['name']}: level {x['driver']['level']:g}, "
                      f"suggested {x['driver']['suggested']:g}")
        v, f = o["vulnerabilities"], o["findings"]
        print(f"\nVulnerabilities open: {v['open']} (" + ", ".join(
            f"{n} {s.lower()}" for s, n in v["open_by_severity"].items() if n) + f") on {v['hosts']} hosts")
        print(f"Findings open: {f['open']}, overdue {f['overdue']}, without a control {f['unmapped']}")
        for sg in o["driver_suggestions"]:
            print(f"Driver {sg['name']}: level {sg['level']:g}, KRIs suggest {sg['suggested']:g} "
                  f"(riskmesh kris --apply \"{sg['name']}\")")
            if sg["note"]:
                print(f"  {sg['note']}")
    elif args.command == "vulns":
        if args.vulns_command == "import":
            unit = None
            if args.unit:
                bu = _find(svc.list_business_units(), args.unit)
                if bu is None:
                    print(f"Error: no business unit called {args.unit!r}", file=sys.stderr)
                    return 1
                unit = bu.id
            content = files.read_at_most(args.file, files.MAX_UPLOAD_BYTES)
            scan = svc.import_scan(content, os.path.basename(args.file), args.source, args.date, args.full, unit)
            print(f"{scan['rows']} rows: {scan['new']} new, {scan['updated']} seen again, {scan['fixed']} fixed, "
                  f"{scan['reopened']} reopened. Archived with SHA-256 {scan['file']['sha256'][:16]}...")
            if scan["other_sources"]:
                print(f"{scan['other_sources']} on these hosts stay open: this scan did not show them, but they were found "
                      "by another source (--source).")
            if scan["unmatched_hosts"]:
                print(f"Hosts that match no asset ({len(scan['unmatched_hosts'])}): "
                      + ", ".join(scan["unmatched_hosts"][:10]))
        elif args.vulns_command == "rebuild":
            rebuilt = svc.rebuild_vulnerabilities()
            print(f"Rebuilt {rebuilt['vulnerabilities']} vulnerabilities from {rebuilt['scans']} archived scans.")
        elif args.vulns_command == "exploitable":
            ex = svc.exploitable_vulnerabilities(args.limit)
            print(f"{ex['open']} open vulnerabilities, {ex['with_cve']} with a CVE: {ex['in_kev']} known to be exploited "
                  f"(CISA KEV {ex['kev_version'] or 'not uploaded'}), {ex['in_kev_ransomware']} of them in ransomware; "
                  f"{ex['expected_exploited_30_days']:.1f} of {ex['cves']} CVEs expected to be exploited somewhere in 30 days "
                  f"(EPSS {ex['epss_date'] or 'not uploaded'}).")
            for vu in ex["vulnerabilities"]:
                mark = ("KEV" + ("+R" if vu["kev_ransomware"] else "")) if vu["kev_added"] else ""
                epss_text = f"{vu['epss']:.1%}" if vu["epss"] is not None else "-"
                print(f"  {mark:<7}{epss_text:>7}  {vu['severity']:<9}{(vu['cve'] or '')[:18]:<19}{vu['host'][:24]:<25}"
                      f"{vu['title'][:40]}")
            for note in ex["notes"]:
                print(f"Note: {note}")
        else:
            vuln_rows = svc.list_vulnerabilities("OPEN", args.severity)
            for vu in vuln_rows[:200]:
                print(f"{vu.severity:<9}{vu.first_found}  {vu.host[:28]:<29}{vu.title[:60]}")
            print(f"{len(vuln_rows)} open")
    elif args.command == "reference":
        if args.reference_command == "list":
            sets = svc.list_reference_data()
            for item in sets:
                print(f"{item['name']} ({item['type_label']})")
                for rv in item["versions"]:
                    print(f"  {'*' if rv['current'] else ' '} {rv['date']}  no. {rv['number']}  {rv['rows']:>6} rows  "
                          f"{_plain(rv['version'] or '-'):<14}{rv['id']}  {_plain(rv['filename'])}")
            print("* = current version" if sets else "No reference data yet.")
            return 0
        if args.reference_command == "fetch":
            if args.url and args.kind == "all":
                print("Error: --url needs epss or kev, not all", file=sys.stderr)
                return 1
            failed = 0
            # KEV first: its versions are independent of the scans, the EPSS scores are kept only for their CVEs
            for kind in (["kev", "epss"] if args.kind == "all" else [args.kind]):
                try:
                    got = svc.fetch_reference_data(kind, args.url)
                except ValidationError as bad:
                    print(f"{kind.upper()}: {bad}", file=sys.stderr)
                    failed += 1
                    continue
                if got["status"] == "unchanged":
                    print(f"{kind.upper()}: unchanged since the last fetch ({got['date']}); nothing stored")
                else:
                    print(f"{kind.upper()}: stored {got['name']} no. {got['number']} of {got['date']} from {got['url']}"
                          + ("" if got["current"] else " (not the current version: an older date)"))
            return 1 if failed else 0
        if args.reference_command == "attack":
            from ..domain import attack as att
            raw = files.read_at_most(args.file, att.MAX_STIX_BYTES)
            stem = os.path.basename(args.file).rsplit(".", 1)[0]
            try:
                content = att.extract_bytes(raw) if att.is_stix(raw) else raw
            except ValueError as bad:
                print(f"Error: {bad}", file=sys.stderr)
                return 1
            if args.out:
                with open(args.out, "wb") as out_file:
                    out_file.write(content)
            filename = stem if stem.endswith("-extract") else f"{stem}-extract"
            shown = svc.preview_reference_data(content, filename + ".json")
            _print_reference(shown)
            if not args.store:
                return 1 if shown["errors"] else 0
            if not shown["can_be_stored"]:
                print("Not stored.", file=sys.stderr)
                return 1
            stored_ref = svc.import_reference_data(content, filename + ".json", None, "MITRE", None, shown["sha256"])
            print(f"\nStored as {stored_ref['name']} no. {stored_ref['number']}. No risk or calculation was changed.")
            return 0
        if args.reference_command == "show":
            shown = svc.get_reference_data(args.id)
        else:
            # a JSON file is held to reference.MAX_BYTES when read; an EPSS or framework sheet is made smaller first
            content = files.read_at_most(args.file, files.MAX_UPLOAD_BYTES)
            shown = svc.preview_reference_data(content, os.path.basename(args.file), args.name, args.date)
        _print_reference(shown)
        if args.reference_command == "import":
            if not shown["can_be_stored"]:
                print("Not stored.", file=sys.stderr)
                return 1
            stored_ref = svc.import_reference_data(content, os.path.basename(args.file), args.name, args.source, args.date,
                                                   shown["sha256"])
            print(f"\nStored as no. {stored_ref['number']} with SHA-256 {stored_ref['sha256'][:16]}... "
                  + ("It is the current version." if stored_ref["current"] else "It is not the current version.")
                  + " No risk or calculation was changed.")
        elif shown["errors"]:
            return 1
    elif args.command == "frameworks":
        return _frameworks(svc, args)
    elif args.command == "assurance":
        return _assurance(svc, args)
    elif args.command == "findings":
        if args.findings_command == "import":
            content = files.read_at_most(args.file, files.MAX_UPLOAD_BYTES)
            service = customer = None
            for flag, items in (("service", svc.list_services()), ("customer", svc.list_customers())):
                name = getattr(args, flag)
                if name:
                    hit = _find(items, name)
                    if hit is None:
                        print(f"Error: no {flag} called {name!r}", file=sys.stderr)
                        return 1
                    service, customer = (hit.id, customer) if flag == "service" else (service, hit.id)
            try:
                status = kri.finding_status(args.status) if args.status else None
            except ValueError as bad:
                print(f"Error: --status: {bad}", file=sys.stderr)
                return 1
            seen = svc.preview_findings(content, os.path.basename(args.file), args.type.upper(), args.date,
                                        args.closed_fill)
            labels: Dict[str, Dict[str, str]] = {"service": {x.id: x.name for x in svc.list_services()},
                     "customer": {x.id: x.name for x in svc.list_customers()}}
            print(f"{seen['rows']} findings, {seen['closed']} closed"
                  + (f" ({seen['closed_by_colour']} by their grey background)" if seen["closed_by_colour"] else ""))
            print(f"  report    {args.report or seen['report_name'] or '-'}")
            print(f"  year      {args.year or seen['report_year'] or '-'}")
            print(f"  solution  {args.service or labels['service'].get(seen['service_id'] or '') or '-'}")
            print(f"  customer  {args.customer or labels['customer'].get(seen['customer_id'] or '') or '-'}")
            for w in seen["warnings"]:
                print(f"  Warning: {w}")
            if args.check:
                return 0
            imported = svc.import_findings(content, os.path.basename(args.file), args.source, args.type.upper(),
                                           args.date, args.report, args.year, service, customer, status,
                                           args.closed_fill)
            print(f"{imported['rows']} findings: {imported['created']} new, {imported['updated']} updated, {imported['unchanged']} unchanged. "
                  f"Archived with SHA-256 {imported['file']['sha256'][:16]}...")
        else:
            open_findings = [x for x in svc.list_findings() if x.status in ("OPEN", "IN_PROGRESS")]
            for fi in open_findings:
                print(f"{fi.severity:<9}{fi.found_at}  {fi.source_type:<9}{(fi.iso_control or '-'):<8}"
                      f"{fi.title[:50]:<51}{('due ' + fi.due_at) if fi.due_at else ''}")
            print(f"{len(open_findings)} open")
    elif args.command == "failure-rates":
        if args.apply:
            ctl = _find(svc.list_controls(), args.apply)
            if ctl is None:
                print(f"Error: no control called {args.apply!r}", file=sys.stderr)
                return 1
            applied = svc.apply_failure_rate(ctl.id, args.years, args.by_reference)
            print(f"{ctl.name}: failure rate {applied.failure_rate:.1%}")
            return 0
        print(f"{'Control':<34}{'Tests':>6}{'Failed':>7}{'Findings':>9}{'Fails':>8}  Effect (frequency)")
        rows = svc.control_failure_rates(args.years, args.by_reference)
        for row in rows:
            eff = "" if row["frequency_reduction"] is None else \
                f"-{row['frequency_reduction']:.0%} -> -{row['effective_frequency_reduction']:.0%}"
            shared = "*" if row["findings_by_reference"] else ("+" if row["unnamed_with_reference"] else " ")
            print(f"{row['name'][:33]:<34}{row['tests']:>6}{row['failed_tests']:>7g}{row['findings']:>8}{shared}"
                  f"{row['failure_rate']:>8.0%}  {eff}")
        if any(r["findings_by_reference"] for r in rows):
            print("* some findings are matched by their ISO reference only and shared with the other controls that "
                  "have it: name the control on the finding.")
        if any(r["unnamed_with_reference"] for r in rows):
            print("+ findings without a control have its ISO reference and are not counted: name the control on "
                  "them" + ("" if args.by_reference else ", or use --by-reference") + ".")
    elif args.command == "drivers":
        o = svc.driver_overview()
        print(f"{'Driver':<32}{'Level':>7}{'Drives EAL':>14}{'EAL +-20%':>13}{'P99 +-20%':>13}")
        for d in o["drivers"]:
            print(f"{d['name'][:31]:<32}{d['level']:>7.2f}{money(d['driven_eal'])[-14:]:>14}"
                  f"{money(d['swing_mean'])[-13:]:>13}{money(d['swing_p99'])[-13:]:>13}")
            for e in d["effects"]:
                print(f"    {e['risk']:<36} frequency x{e['frequency_sensitivity']:g}"
                      + (f", loss x{e['impact_sensitivity']:g}" if e["impact_sensitivity"] else ""))
        if o["risks_without_driver"]:
            print("\nRisks without a driver: " + ", ".join(o["risks_without_driver"]))
        if args.what_if:
            by_name = {d.name.lower(): d for d in svc.list_drivers()}
            levels = {}
            for item in args.what_if:
                name, _, value = item.rpartition("=")
                d = by_name.get(name.strip().lower())
                if not d:
                    print(f"Error: no driver called {name!r}", file=sys.stderr)
                    return 1
                levels[d.id] = float(value.replace(",", "."))
            w = svc.driver_what_if(levels)
            print("\nWhat if " + ", ".join(f"{v['name']} {v['from']:g} -> {v['to']:g}" for v in w["levels"].values()))
            for r in w["risks"]:
                print(f"  {r['name']:<32}{money(r['before'])} ->{money(r['after'])}")
            if "before" in w:
                b, a = w["before"], w["after"]
                print(f"  total expected loss {money(b['mean']).strip()} -> {money(a['mean']).strip()}, "
                      f"P99 {money(b['p99']).strip()} -> {money(a['p99']).strip()}")
                for ob, oa in zip(b["objectives"], a["objectives"]):
                    if ob["breached"] != oa["breached"]:
                        print(f"  objective '{oa['name']}' {'back within' if not oa['breached'] else 'now outside'} tolerance")
    elif args.command == "decisions" and args.must_happen:
        if len(args.must_happen) not in (2, 3):
            print("Error: --must-happen takes the cost a year, the loss of one event and, optionally, the share "
                  "removed.", file=sys.stderr)
            return 1
        need = svc.needed_frequency(*args.must_happen)
        print(f"It pays for itself if the event happens at least {need['text']} (it saves "
              f"{money(need['saved_per_event']).strip()} each time).")
    elif args.command == "decisions":
        v = svc.control_values()
        print(f"{'Control':<38}{'Status':<13}{'Loss removed':>13}{'Cost/yr':>11}{'Net':>12}{'P99 effect':>13}")
        for c in v["controls"]:
            p99 = c.get("p99_without", 0) - c.get("p99_with", 0)
            print(f"{c['name'][:37]:<38}{c['status'].lower():<13}{money(c['benefit'])[-13:]:>13}"
                  f"{money(c['annualised_cost'])[-11:]:>11}{money(c['net_benefit'])[-12:]:>12}{money(p99)[-13:]:>13}")
        paying = [c for c in v["controls"] if c["needed_frequency"]]
        if paying:
            print("\nPays for itself if its risks happen at least:")
            for c in paying:
                print(f"  {c['name'][:37]:<38}{how_often(c['needed_frequency']) if c['priced'] else 'price missing':<24}"
                      f"estimated {how_often(c['frequency_without'])}")
            print()
        for m in v["not_quantified"]:
            print(f"  not quantified: {m['name']} (missing {', '.join(m['missing'])})")
        for c in v["controls"]:
            for note in (c.get("limit_note"), c.get("probability_note")):
                if note:
                    print(f"  {c['name']}: {note}")
            if c["net_benefit"] > 0 >= c["net_after_insurance"]:
                print(f"  {c['name']}: does not pay for itself after the insurance in force "
                      f"({money(c['net_after_insurance']).strip()}/yr net)")
        if v.get("insurance"):
            print_insurance_values(v["insurance"])
        if args.budget is not None:
            p = svc.investment_plan(args.budget, for_appetite=args.for_appetite, include_insurance=args.insurance)
            print(f"\nPlan for a budget of {money(args.budget).strip()} (first-year cost):")
            for s_ in p["chosen"]:
                why = "  (for the appetite)" if s_.get("reason") == "appetite" else ""
                print(f"  + {s_['name']:<40}{money(s_['first_year_cost'])}  saves {money(s_['net_benefit']).strip()}"
                      f"/yr net{why}" + (f", pays for itself at {s_['break_even']:.0%} of its effect"
                                         if s_.get("break_even") else "")
                      + (f", replaces {', '.join(s_['replaces'])}" if s_.get("replaces") else ""))
            if "before" in p:
                b, a = p["before"], p["after"]
                print(f"  expected loss {money(b['mean']).strip()} -> {money(a['mean']).strip()}, "
                      f"P99 {money(b['p99']).strip()} -> {money(a['p99']).strip()}")
                for ob, oa in zip(b["objectives"], a["objectives"]):
                    if ob["breached"] != oa["breached"]:
                        print(f"  objective '{oa['name']}' {'back within' if not oa['breached'] else 'now outside'} tolerance")
            if p.get("half_effect"):
                h = p["half_effect"]
                print(f"  if the controls do only half of what is stated: {money(h['net_benefit']).strip()}/yr net, "
                      f"expected loss {money(h['mean']).strip()}, "
                      + ("within the appetite" if h["within_appetite"] else "outside the appetite")
                      + (f"; no longer paying for themselves: {', '.join(h['no_longer_pays'])}"
                         if h["no_longer_pays"] else ""))
                for u in p["uncertain_after"]:
                    print(f"  kept at the estimates after the plan, but uncertain: {u['name']} (breached in "
                          f"{u['share_breached']:.0%} of what they allow)")
                if p["after"].get("p99_dependent") is not None:
                    print(f"  P99 with the dependence between the risks: {p['before']['p99_dependent']:,.0f} -> "
                          f"{p['after']['p99_dependent']:,.0f}")
                print(("  within the appetite after the plan" + (" at the estimates" if p["uncertain_after"] else ""))
                      if p["within_appetite_after"] else
                      f"  still outside after the plan: {', '.join(p['still_breached'])}")
            if p.get("insurance"):
                i = p["insurance"]
                print(f"  with the insurance in force (premium {money(i['premium']).strip()}): net expected loss "
                      f"{money(i['before']['net']['mean']).strip()} -> {money(i['after']['net']['mean']).strip()}, "
                      f"net P99 {money(i['before']['net']['p99']).strip()} -> {money(i['after']['net']['p99']).strip()}")
                for x in i["alternatives"]:
                    print(f"  alternative: {x['name']} ({x['terms']}) for {money(x['premium']).strip()} a year takes "
                          f"{money(x['p99_reduction']).strip()} off the net P99")
            if p.get("appetite_budget") and not p["within_appetite_after"]:
                least = p["appetite_budget"]
                print(f"  the least that keeps the appetite: {money(least['budget']).strip()} for "
                      f"{', '.join(least['names'])} ({money(least['net_benefit']).strip()}/yr net)")
            if p.get("over_budget_but_worth_it"):
                print(f"  {p['over_budget_but_worth_it']}")
            for x in p["left_out"]:
                print(f"  - {x['name']}: {x['reason']}")
        print_contradicted(v["contradicted_residuals"])
        print_uncounted(v["uncounted"])
    elif args.command == "dependencies":
        return _dependencies(args, svc)
    elif args.command == "decision-log":
        return _decision_log(args, svc)
    elif args.command == "shared-weaknesses":
        return _shared_weaknesses(args, svc)
    elif args.command == "acceptances":
        return _acceptances(args, svc)
    elif args.command == "insurance":
        return _insurance(args, svc)
    elif args.command == "objectives":
        o = svc.objective_overview()
        for x in o["objectives"]:
            fig = x["figures"] or {}
            tol = fig.get("tolerance")
            verdict = "" if not tol else ("  OUTSIDE tolerance" if tol["breached"] else "  within tolerance")
            print(f"\n{x['name']}  [{x['criticality'].replace('_', ' ').lower()}]{verdict}")
            if fig:
                print(f"  expected loss {money(fig['mean']).strip()}/year, P90 {money(fig['p90']).strip()}, "
                      f"P99 {money(fig['p99']).strip()}")
            if tol:
                print(f"  {tol['actual']:.1%} chance of losing more than {money(tol['loss']).strip()} "
                      f"(accepted {tol['probability']:.1%})")
            for t in x["threats"]:
                print(f"  - {t['name']}  ({t['via']})")
        if o["unmapped_risks"]:
            print("\nRisks that threaten no objective: " + ", ".join(r["name"] for r in o["unmapped_risks"]))
        for f in o["findings"]:
            print(f"{f['severity'].upper():<7}{f['objective']}: {f['finding']}")
    elif args.command == "threats" and getattr(args, "threats_command", None) == "coverage":
        unit_id = None
        if args.unit:
            bu = _find(svc.list_business_units(), args.unit)
            if bu is None:
                print(f"Error: no business unit called {args.unit!r}", file=sys.stderr)
                return 1
            unit_id = bu.id
        cov = svc.threat_coverage(unit_id, args.category)
        sm = cov["summary"]
        print(f"{cov['scope']['risks']} risks in scope. {sm['techniques']} ATT&CK techniques used by their threats: "
              f"{sm['covered']} covered, {sm['partly']} partly, {sm['gaps']} gaps "
              f"in {sm['risks_with_gaps']} risks (their whole expected loss {money(sm['gap_expected_loss']).strip()}"
              " a year, not what the gaps cause).")
        cov_label = {"gap": "GAP", "partly": "partly", "covered": "covered"}
        for tac in cov["tactics"]:
            print(f"\n{tac['name']}")
            for tid in tac["techniques"]:
                row = next(r for r in cov["techniques"] if r["id"] == tid)
                name = f" {row['name']}" if row["name"] else ""
                ctl = ", ".join(c["name"] + ("" if c["stops"] >= 1 else f" (stops {c['stops']:.0%})")
                                for c in row["controls"]) or "no control"
                print(f"  {cov_label[row['coverage']]:<8}{tid}{name[:40]:<41}{money(row['expected_loss'])[-14:]:>14}  {ctl}")
        if cov["idle_controls"]:
            print("\nControls whose ATT&CK techniques no threat in scope uses: "
                  + ", ".join(c["name"] for c in cov["idle_controls"]))
        for g in cov["group_techniques"]:
            print(f"\n{g['actor']} is {g['group']} {g['group_name'] or ''}; that group also uses "
                  f"{len(g['techniques'])} techniques none of its threats here include: "
                  + ", ".join(x["id"] for x in g["techniques"][:12]) + (" ..." if len(g["techniques"]) > 12 else "")
                  + ". To consider, not an error.")
        for note in cov["notes"]:
            print(f"\n{note}")
        if args.navigator:
            with open(args.navigator, "w", encoding="utf-8") as fh:
                json.dump(svc.threat_coverage_navigator(unit_id, args.category), fh, indent=1)
            print(f"\nATT&CK Navigator layer written to {args.navigator}.")
        print("\nMITRE ATT&CK is a trademark of The MITRE Corporation.")
    elif args.command == "sheet":
        return _sheet(args, svc)
    elif args.command == "threats":
        reg = svc.threat_register()
        if not (reg["actors"] or reg["threats"] or reg["weaknesses"]):
            print("No threats, threat actors or weaknesses yet. Add them in the desktop application, the API or "
                  "the Excel workbook (sheets Threat actors, Threats and Weaknesses).")
        if reg["actors"]:
            print("Threat actors")
            for a in reg["actors"]:
                extra = ", ".join(x for x in (a["actor_type"].lower(), a["attack_group_id"],
                                              f"capability {a['capability']}" if a["capability"] else None) if x)
                print(f"  {a['name']}  ({extra})" + (f": {', '.join(a['threats'])}" if a["threats"] else ""))
        if reg["threats"]:
            print("\nThreats")
            for t in reg["threats"]:
                print(f"  {t['name']}" + (f"  by {', '.join(t['actors'])}" if t["actors"] else ""))
                if t["technique_ids"]:
                    named = [f"{i} {reg['technique_names'][i]}" if i in reg["technique_names"] else i
                             for i in t["technique_ids"]]
                    print(f"    ATT&CK: {', '.join(named)}")
                print(f"    risks: {', '.join(r['name'] for r in t['risks']) or '-'}")
        if reg["weaknesses"]:
            print("\nWeaknesses")
            for w in reg["weaknesses"]:
                print(f"  {w['name']}  ({w['weakness_type'].lower()})" + (f"  {', '.join(w['cves'])}" if w["cves"] else ""))
                print(f"    risks: {', '.join(r['name'] for r in w['risks']) or '-'}")
                for v in w["open_vulnerabilities"]:
                    print(f"    open in the scans: {v['cve']} on {', '.join(v['hosts'])}")
        if reg["unlinked_risks"]:
            print("\nCyber risks without a threat: " + ", ".join(r["name"] for r in reg["unlinked_risks"]))
        for p in reg["id_problems"]:
            print(f"\nATT&CK {p['kind']} {p['id']}: {p['problem']}"
                  + (f", replaced by {p['replaced_by']}" if p["replaced_by"] else "")
                  + f" (used by {', '.join(p['used_by'])})")
        if reg["catalogues"]:
            print("\nCatalogue: " + ", ".join(f"{c['name']} {c['version'] or ''}".strip() for c in reg["catalogues"]))
        elif reg["threats"]:
            print("\nNo ATT&CK catalogue is uploaded, so IDs are only checked by their form "
                  "(riskmesh reference attack enterprise-attack.json --import).")
        print("\nATT&CK is a trademark of The MITRE Corporation.")
    elif args.command == "calibrate":
        if args.review:
            rows = svc.calibration_reviews(args.expert_years, include_kept=args.all)
            if not rows:
                print("No estimate waits for review: the observed events fit them, or a decision has been made "
                      "since the last event.")
                return 0
            print(f"{'Risk':<30}{'Events':>7}{'Years':>7}{'Estimate':>10}{'Calibrated':>12}  90% interval    Status")
            for row in rows:
                lo, hi = row["interval"]
                status = ("to review" if row["needs_review"]
                          else f"{row['review']['decision']} {row['review']['date']}")
                print(f"{row['risk'][:29]:<30}{row['events']:>7}{row['years']:>7.1f}{row['current_rate']:>10.3f}"
                      f"{row['calibrated_rate']:>12.3f}  {lo:.3f} - {hi:.3f}  {status}")
                for reason in row["reasons"]:
                    print(f"    {reason['text']}")
            print("\nEvents per year. Decide: riskmesh calibrate \"<risk>\" --apply --reason \"...\"  or  "
                  "--keep \"<reason>\"")
            return 0
        if not args.risk:
            print(f"{'Risk':<26}{'Events':>7}{'Years':>7}{'Estimate':>10}{'Data':>9}{'Suggested':>11}  Loss")
            for cal in svc.calibration_overview(args.expert_years):
                obs = "-" if cal["observed_rate"] is None else f"{cal['observed_rate']:.2f}"
                loss = "" if cal["impact_change"] is None else f"{cal['impact_change']:+.0%} median"
                print(f"{cal['name'][:25]:<26}{cal['events']:>7}{cal['years']:>7.1f}{cal['current_rate']:>10.2f}"
                      f"{obs:>9}{cal['calibrated_rate']:>11.2f}  {loss}")
            print("\nEvents per year. Details: riskmesh calibrate \"<risk>\"  (--apply to accept)")
            return 0
        risk = _find(svc.list_risks(), args.risk)
        if not risk:
            print(f"Error: no risk called {args.risk!r}", file=sys.stderr)
            return 1
        c = svc.calibrate_risk(risk.id, args.expert_years)
        f = c["frequency"]
        print(f"{risk.name}: evidence categories {', '.join(c['risk']['evidence_categories']) or '-'}")
        print(f"Data since {c['since'] or '-'} ({c['years']:g} years): {f['events']} events, "
              f"{len(c['benchmarks'])} benchmarks")
        print(f"{c['frequency_field']}: {f['current_rate']:.3f}/year -> suggested {f['calibrated_rate']:.3f}/year "
              f"(90% {f['interval'][0]:.3f}-{f['interval'][1]:.3f})")
        if c["impact"]:
            i = c["impact"]
            print(f"{c['impact_field']}: P10-P90 {i['current']['p10']:,.0f}-{i['current']['p90']:,.0f} -> "
                  f"{i['suggested']['p10']:,.0f}-{i['suggested']['p90']:,.0f} ({i['observed']['count']} observed losses)")
        else:
            print(c["impact_note"])
        if c["prior_note"]:
            print(c["prior_note"])
        if c.get("pooled_note"):
            print(c["pooled_note"])
        for text in (c.get("left_out_note"), *((c.get("outage") or {}).get(k) for k in ("share_note", "pooled_note"))):
            if text:
                print(text)
        _print_tail_fit(c["tail"])
        _print_outage_backtest(c.get("outage"))
        check = svc.calibration_check(risk.id, args.expert_years, _calibration=c)
        for reason in check["reasons"]:
            print(f"Disagrees: {reason['text']}")
        if check["status"] == "kept":
            rv = check["review"]
            print(f"Decided on {rv['date']} ({rv['decision']}): {rv.get('reason') or '-'}; no new events since.")
        if check["reopened"]:
            print(check["reopened"])
        if check["incidents_note"]:
            print(check["incidents_note"])
        if args.apply and args.keep:
            print("Error: --apply or --keep, not both", file=sys.stderr)
            return 1
        if args.apply:
            svc.apply_calibration(risk.id, expert_years=args.expert_years, tail=args.tail, outage=args.outage,
                                  reason=args.reason)
            print("Applied (recorded in the audit log).")
        elif args.keep:
            svc.keep_estimate(risk.id, args.keep, expert_years=args.expert_years)
            print("Kept (recorded in the audit log); off the review list until new events are recorded.")
    elif args.command == "significance" and args.dora:
        major = svc.dora_major_incidents(perspective=args.perspective)
        if major["perspective"] == "provider":
            print(f"{'Customer under DORA':<32}{'Incidents/yr':>13}{'Long/yr':>9}{'Major/yr':>10}  Duration threshold")
            for c in major["customers"]:
                m = f"{c['major_per_year']:>10.3f}" if c["major_assessable"] else f"{'-':>10}"
                print(f"{c['name'][:31]:<32}{c['incidents_per_year']:>13.3f}{c['long_per_year']:>9.3f}{m}"
                      f"  {c['duration_threshold_hours']:g} h")
                if c["not_assessable"]:
                    print(f"{'':<4}not assessable (no outage hours): {', '.join(c['not_assessable'])}")
        else:
            print(f"{'Risk':<32}{'Clients':>8}{'Share of incidents':>20}{'Per year':>10}{'P(>=1)':>9}  "
                  "Critical services")
            for x in major["risks"]:
                print(f"{x['name'][:31]:<32}{x['client_share']:>8.0%}{x['share_of_events']:>20.1%}"
                      f"{x['expected_per_year']:>10.3f}{x['prob_at_least_one']:>9.1%}  "
                      f"{', '.join(x['critical_services'])}")
            for x in major["not_assessable"]:
                econ = (f"; {x['economic_share']:.0%} of its incidents above the economic threshold"
                        if x["economic_share"] is not None else "")
                print(f"{x['name'][:31]:<32}not assessable: {x['reason']}{econ}")
            tot = major["total"]
            once = f", about once in {tot['once_in_years']:.0f} years" if tot["once_in_years"] else ""
            print(f"\nExpected {tot['expected_per_year']:.3f} major incidents a year{once}; "
                  f"{tot['prob_at_least_one']:.1%} chance of at least one.")
            if tot["not_included"]:
                print(f"This is a lower bound: {tot['not_included']} risk(s) that cannot be assessed are not in it.")
        print(f"Not modelled: {', '.join(major['not_modelled'])}.\n{major['note']}")
    elif args.command == "significance":
        report = svc.significance_report(loss=args.loss, hours=args.hours)
        t = report["threshold"]
        if t["loss"] is None and t["outage_hours"] is None:
            print("No threshold set: add [nis2] significant_loss to the configuration or use --loss.")
            return 1
        print("Significant incident: loss above " + (money(t["loss"]).strip() if t["loss"] is not None else "-")
              + (f" or outage above {t['outage_hours']:g} h" if t["outage_hours"] is not None else ""))
        print(f"\n{'Risk':<32}{'Share of events':>16}{'Per year':>10}{'P(>=1)':>9}")
        for x in report["risks"]:
            print(f"{x['name'][:31]:<32}{x['share_of_events']:>16.1%}{x['expected_per_year']:>10.3f}"
                  f"{x['prob_at_least_one']:>9.1%}")
        tot = report["total"]
        once = f", about once in {tot['once_in_years']:.0f} years" if tot["once_in_years"] else ""
        print(f"\nExpected {tot['expected_per_year']:.3f} significant incidents a year{once}; "
              f"{tot['prob_at_least_one']:.1%} chance of at least one.")
        if report["excluded"]:
            print(f"Not about network and information systems (left out): {', '.join(report['excluded'])}.")
        print(report["note"])
    elif args.command == "lost-effects":
        return _lost_effects(args, svc)
    elif args.command == "response-times":
        rows = svc.response_times()
        if not rows:
            print("No implemented control with a time to detect or respond acts on a risk with an outage.")
            return 0

        def hours(v):
            return "-" if v is None else f"{v:.1f}"
        print(f"{'Risk':<30}{'At most':>9}{'Works':>7}{'Before':>9}{'Implied':>9}{'Estimated':>11}  Verdict")
        for line in rows:
            works = "-" if line.get("works") is None else f"{line['works']:.0%}"
            print(f"{line['risk'][:29]:<30}{hours(line.get('limit_hours')):>9}{works:>7}"
                  f"{hours(line.get('outage_hours_before')):>9}{hours(line.get('outage_hours_implied')):>9}"
                  f"{hours(line.get('outage_hours_stated')):>11}  {line['verdict']}")
        print("Hours of outage per event. " + "; ".join(sorted({x["explanation"] for x in rows if x["verdict"] != "agrees"})))
    elif args.command == "unproven-effects":
        return _unproven_effects(args, svc)
    elif args.command == "residual-check":
        return _residual_check(args, svc)
    elif args.command == "methods":
        from ..domain import methods as m_
        if args.update:
            hit = _find(svc.list_risks(), args.update)
            if hit is None:
                print(f"Error: no risk called {args.update!r}", file=sys.stderr)
                return 1
            with svc.context(reason=args.reason or svc.reason):
                svc.update_assessment_method(hit.id)
            print(f"{hit.name} now uses the current version of its method (recorded in the audit log).")
            return 0
        print("quantitative  Frequency and loss distributions, entered directly")
        for m in m_.all_methods():
            print(f"\n{m.key:<13} {m.label} (version {m.version})\n              {m.description}")
            for fld in m.fields:
                print(f"              - {fld['name']}{'' if fld.get('required') else ' (optional)'}: {fld['label']}")
        counts = {}
        for r in svc.list_risks():
            counts[r.method] = counts.get(r.method, 0) + 1
        print("\nRisks by method: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        outdated = svc.outdated_assessments()
        if outdated:
            print(f"\n{len(outdated)} assessments use a version that was corrected since. Their figures are "
                  "unchanged until you update them.")
            print(f"{'Risk (annual loss, before drivers and outages)':<48}{'Expected':>14} ->{'updated':>14}"
                  f"{'P99':>15} ->{'updated':>14}")
            for o_ in outdated:
                for what, label in (("inherent", o_["name"]), ("residual", "  after controls")):
                    if o_[what]:
                        a_, b_ = o_[what]["now"], o_[what]["updated"]
                        print(f"{label[:47]:<48}{money(a_['mean'])} ->{money(b_['mean'])} {money(a_['p99'])} ->"
                              f"{money(b_['p99'])}")
            print('Update one with: riskmesh methods --update "<risk>"')
    elif args.command == "incidents":
        o = svc.incident_overview()
        if not o["open"]:
            print("No open incidents.")
        for i in o["open"]:
            sig = {True: "NIS2 significant", False: "not significant", None: "NIS2 not assessed"}[i["nis2_significant"]]
            print(f"{i['detected_at']}  {i['title']}  [{i['status'].lower()}, {sig}, {i['customer_count']} customers]")
        if o["deadlines"]:
            print(f"\n{'Due':<18}{'Status':<10}{'Deadline':<40}Incident")
            for d in o["deadlines"]:
                print(f"{d['due']:<18}{d['status'].replace('_', ' '):<10}{d['label'][:39]:<40}{d['incident']}")
        if o["overdue"]:
            print(f"\n{o['overdue']} deadline(s) overdue.")
    elif args.command == "portfolio":
        names = {r.id: r.name for r in svc.list_risks()}
        units = {u.id: u.name for u in svc.list_business_units()}
        print(f"{'Correlation':<58}{'Coefficient':>12}")
        for c in svc.list_correlations():
            pair = f"{names.get(c.risk_a_id, c.risk_a_id)} ~ {names.get(c.risk_b_id, c.risk_b_id)}"
            print(f"{pair[:57]:<58}{c.coefficient:>12.2f}")
        for a in svc.list_appetites():
            print(f"\nAppetite: {a.name} ({units.get(a.business_unit_id or '', 'whole organisation')})")
            for pt in a.points:
                print(f"  at most {pt['probability']:.2%} chance per year of losing more than {money(pt['loss']).strip()}")
        print("\nSee 'riskmesh simulate' for whether the appetite is kept.")
    elif args.command == "third-party":
        return _third_party(args, svc)

    elif args.command == "excel":
        return _excel(args, svc)

    elif args.command == "runs":
        if args.runs_command == "list":
            for run_ in svc.list_runs():
                print(f"#{run_['number']:<4} {run_['created_at'][:19]}  {run_['created_by']:<12} {run_['mode']:<8} "
                      f"{run_['engine']:<12} {'STALE' if run_['stale'] else 'current':<8} {run_.get('label') or ''}")
        else:
            run_id = _resolve_run(svc, args.run)
            if args.runs_command == "show":
                report = svc.get_run(run_id)
                if report["run"]["mode"] == "compare":
                    print_report(report["inherent"], "Inherent risk")
                    print_report(report["residual"], "Residual risk (after controls)")
                else:
                    print_report(report, "Report")
                print_checks(report["checks"])
                print(f"\nRun #{report['run']['number']}" + ("  (data has changed since)" if report["run"]["stale"] else ""))
            elif args.runs_command == "reproduce":
                if svc.is_closing_run(run_id):
                    print("This takes as long as preparing a closing.", file=sys.stderr)
                print(svc.reproduce_run(run_id)["message"])
            elif args.runs_command == "label":
                run = svc.label_run(run_id, args.label)
                print(f"Run #{run.number} labelled '{run.label}'")

    elif args.command == "audit" and args.audit_command == "keygen":
        from ..domain import anchoring
        try:
            path, kid = anchoring.generate_key(Path(args.path), overwrite=args.force)
        except FileExistsError as e:
            print(f"Error: {e} (use --force to replace it)", file=sys.stderr)
            return 1
        except ValidationError as e:   # no ML-DSA in this cryptography/OpenSSL
            print(f"Error: {e}", file=sys.stderr)
            return 1
        fp = anchoring.key_fingerprint(anchoring.public_pem(anchoring.load_private_key(str(path))))
        print(f"Created {path} (key id {kid}): an Ed25519 and an ML-DSA-65 key that sign together. "
              "Set [audit] signing_key in riskmesh.toml to use it.")
        print(f"Fingerprint: {fp}")
        print("Keep the key file away from the database. Put the fingerprint in [audit] trusted_keys where "
              "`verify` runs, and note it somewhere else too.")

    elif args.command == "audit" and args.audit_command == "anchor":
        from ..domain import anchoring
        a = svc.create_anchor(args.reason)
        print("Anchored", anchoring.describe(a.to_dict()))

    elif args.command == "audit" and args.audit_command == "anchors":
        from ..domain import anchoring
        if args.export:
            kept = svc.export_anchors()
            if not kept["anchors"]:
                print("Error: there are no anchors to export yet (riskmesh audit anchor)", file=sys.stderr)
                return 1
            Path(args.export).write_text(json.dumps(kept, indent=1), encoding="utf-8")
            print(f"Wrote {len(kept['anchors'])} anchors to {args.export}. Keep it where those who can write to the "
                  "database cannot change it, and use it with: riskmesh audit verify --against")
            return 0
        for a in svc.list_anchors():
            print(f"{(a.created_at or '')[:19]}  {anchoring.describe(a.to_dict())}  {a.reason or ''}")
            if a.public_key:
                print(f"{'':21}key fingerprint {anchoring.key_fingerprint(a.public_key)}")

    elif args.command == "audit" and args.audit_command == "verify":
        against = jsonfile.loads_object(files.read_at_most(args.against, files.MAX_IMPORT_BYTES), "The copy") \
            if args.against else None
        result = svc.verify_audit(check_data=not args.chain_only, against=against)
        print(f"Entries: {result['entries']}   head: #{result['head_seq']} {result['head_hash']}")
        for err in result["chain_errors"]:
            print(f"  CHAIN  #{err['seq']}: {err['error']}")
        for err in result["data_errors"]:
            print(f"  DATA   {err['entity_type']} {err['entity_id']}: {err['error']}")
        for err in result["anchor_errors"]:
            print(f"  ANCHOR {'#' + str(err['seq']) if err['seq'] is not None else 'config'}: {err['error']}")
        for warn in result.get("anchor_warnings", []):
            print(f"  WARN   #{warn['seq']}: {warn['warning']}")
        if result["anchors"]:
            print(f"Anchors: {len(result['anchors'])}, newest covers #{max(a['seq'] for a in result['anchors'])}")
        for warn in result.get("coverage_warnings", []):
            print(f"  NOTE   {warn}")
        if result["compared_with"]:
            print(f"Compared with {result['compared_with']} anchors kept in {args.against}")
        if result["ok"] and result.get("anchor_warnings"):
            print("NOT PROVEN - audit log intact; the anchors' proofs were not all checked against trust kept outside "
                  "the database (see WARN)")
        elif result["ok"] and result.get("coverage_warnings"):
            print("NOT PROVEN - audit log intact as far as it goes; its newest entries are not covered by an anchor "
                  "(see NOTE)")
        else:
            print("OK - audit log intact" if result["ok"] else "FAILED - see errors above")
        # a job that only looks at the exit code must not take "nothing found wrong" for "shown to be complete"
        return 0 if result["proven"] else 3 if result["ok"] else 2

    elif args.command == "audit" and args.audit_command == "log":
        for entry in svc.list_audit(args.limit, action=args.action, entity_id=args.entity, user=args.by,
                                    since=args.since, until=args.until):
            print(f"#{entry.seq:<5} {entry.timestamp[:19]}  {entry.user_id:<12} {entry.action:<7} "
                  f"{entry.entity_type:<13} {(entry.details or '')[:30]:<30} [{entry.source}]"
                  + (f"  reason: {entry.reason}" if entry.reason else ""))
            for field, (old, new) in (entry.changes or {}).items():
                if entry.action == "UPDATE":
                    print(f"         {field}: {json.dumps(old)} -> {json.dumps(new)}")

    return 0
