"""
mesh-erm-eval ingest | evaluate | simulate | report

`ingest` makes a folder per tenant and scope with a snapshot of what was read; the others work on that folder. Each
step says which snapshot it was made from, and the report refuses parts that do not belong together.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from coremesh.export import csv_text
from coremesh.files import read_at_most, write_private
from coremesh.jsondata import loads_object

from riskmesh.domain.dependence import Copula
from riskmesh.domain.errors import DomainError, ValidationError

from . import __version__, report
from .audit import trail
from .contracts import CUSTOMER, EXERCISE, Dataset, Scope, ScopeError, plain
from .erm import graph_contagion, portfolio_sim
from .eval import guardrails, historical_robust, sme_consensus
from .ingest import excel_loader, mesh_reader, schema, values

DATA, EVALUATION, SIMULATION = "data.json", "evaluation.json", "simulation.json"
MOST = 500_000_000


def _save(folder: Path, name: str, content: Any) -> None:
    text = content if isinstance(content, str) else json.dumps(plain(content), ensure_ascii=False, indent=1, allow_nan=False)
    write_private(folder / name, (("\ufeff" if name.endswith(".csv") else "") + text).encode("utf-8"), overwrite=True)


def _open(folder: Path, name: str) -> Dict[str, Any]:
    path = folder / name
    if not path.is_file():
        step = {DATA: "ingest", EVALUATION: "evaluate", SIMULATION: "simulate"}[name]
        raise ValidationError(f"There is no {name} in {folder}. Run {step} first.")
    return loads_object(read_at_most(str(path), MOST), name)


def _snapshot(folder: Path) -> Tuple[Dataset, str]:
    """The data, checked against the hash the trail has for them."""
    entries = trail.read(folder)
    data = Dataset.from_dict(_open(folder, DATA))
    found = data.hash()
    stored = next((e["input_snapshot_hash"] for e in reversed(entries) if e["step"] == "ingest"), None)
    if found != stored:
        raise ValidationError(f"{DATA} is not what ingest stored: it has been changed. Run ingest again.")
    return data, found


def _part(folder: Path, name: str, snapshot: str) -> Dict[str, Any]:
    part = _open(folder, name)
    if part.get("input_snapshot_hash") != snapshot:
        raise ValidationError(f"{name} was made from other data than {DATA}. Run evaluate and simulate again.")
    return part


def _apart(root: Path, scope: Scope, hashes: Dict[str, str]) -> None:
    """A file already read for another tenant, or as the other kind of data, is not read for this one."""
    for path in sorted(root.glob("*/*/" + trail.FILE)):
        for e in trail.read(path.parent):
            if e["step"] != "ingest" or (e["scope"]["tenant_id"], e["scope"]["kind"]) == (scope.tenant_id, scope.kind):
                continue
            both = [f["file"] for f in e["files"] if f["sha256"] in hashes]
            if both:
                raise ScopeError(f"{both[0]} has already been read for {e['scope']['tenant_id']}/{e['scope']['scope']} as "
                                 f"{e['scope']['kind']} data. Nothing was stored.")


def ingest(a: argparse.Namespace) -> int:
    scope = Scope(a.tenant, a.scope, a.kind)
    rates: Dict[str, float] = {}
    for text in a.rate or []:
        code, _, price = text.partition("=")
        n, why = values.number(price, ".")
        if code.upper() not in values.CURRENCIES or n is None or n <= 0:
            raise ValidationError(f"--rate {text}: write it as EUR=7.46 ({why or 'a known currency and a price above 0'}).")
        rates[code.upper()] = n
    mapping = schema.check_mapping(loads_object(Path(a.mapping).read_bytes(), a.mapping)) if a.mapping else None
    if not a.files and not a.mesh:
        raise ValidationError("Give at least one file, or --mesh with a folder.")
    options = excel_loader.Options(a.currency.upper(), a.assume_currency, rates, a.decimal, a.day_first, mapping)
    files = []
    for f in a.files:
        if not Path(f).is_file():
            raise ValidationError(f"There is no file {f}.")
        files.append((Path(f).name, read_at_most(f, excel_loader.MAX_BYTES, f)))
    data = excel_loader.load(files, scope, a.as_of or date.today(), options)
    if a.mesh:
        mesh_reader.add_folder(data, Path(a.mesh))
    root = Path(a.out)
    folder = root / scope.tenant_id / scope.scope
    if folder.exists():
        for e in trail.read(folder):
            if e["step"] == "ingest" and e["scope"]["kind"] != scope.kind:
                raise ScopeError(f"{folder} holds {e['scope']['kind']} data. Use another scope for {scope.kind} data.")
    # start_mesh.json only has a unit's name, which two folders may share
    _apart(root, scope, {f["sha256"]: f["file"] for f in data.files if f["file"] != mesh_reader.START})
    folder.mkdir(parents=True, exist_ok=True)
    snapshot = data.hash()
    _save(folder, DATA, data.to_dict())
    _save(folder, "quarantine.csv", csv_text([vars(q) for q in data.quarantine], ("file", "sheet", "row", "column", "raw_value", "reason")))
    trail.add(folder, [{"step": "ingest", "scope": vars(scope), "as_of": data.as_of, "files": data.files,
                        "options": data.settings["options"], "sheets": [vars(s) for s in data.sheets],
                        "input_snapshot_hash": snapshot}])
    for s in data.sheets:
        print(f"{s.file}, {s.sheet}: {s.kind or 'read' if s.accepted or s.kind else 'not used'}, {s.read} rows, "
              f"{s.accepted} accepted, {s.quarantined} in quarantine")
        for text in s.notes:
            print(f"  {text}")
        if s.unused:
            print(f"  columns not used: {', '.join(s.unused)}")
    for q in data.quarantine[:10]:
        print(f"  quarantine: {q.sheet} row {q.row}{', ' + q.column if q.column else ''}: {q.raw_value!r}: {q.reason}")
    if len(data.quarantine) > 10:
        print(f"  ... and {len(data.quarantine) - 10} more in {folder / 'quarantine.csv'}")
    print(f"Stored in {folder}")
    return 0


def evaluate(a: argparse.Namespace) -> int:
    folder = Path(a.folder)
    data, snapshot = _snapshot(folder)
    history = historical_robust.evaluate(data)
    graph = graph_contagion.build(data)
    consensus = sme_consensus.evaluate(data, history, graph, a.method)
    flags = guardrails.check(data, consensus, history, graph)
    unused = guardrails.unused_overrides(data, flags)
    _save(folder, EVALUATION, {"input_snapshot_hash": snapshot, "version": __version__, "history": history,
                               "consensus": consensus, "graph": graph_contagion.analyse(data, a.seed), "flags": flags,
                               "unused_overrides": unused})
    steps: List[Dict[str, Any]] = [{"step": "evaluate", "input_snapshot_hash": snapshot, "version": __version__,
                                    "method": a.method, "seed": a.seed, "risks": len(consensus["risks"]), "flags": len(flags),
                                    "unused_overrides": unused}]
    steps += [{"step": "flag", **{k: f[k] for k in ("rule", "subject", "facts", "needs_review", "override")}} for f in flags]
    trail.add(folder, steps)
    waiting = [f for f in flags if f["needs_review"]]
    print(f"{len(consensus['risks'])} risks rated, {len(waiting)} flags a person must look at, {len(flags) - len(waiting)} answered")
    for f in waiting:
        print(f"  {f['subject']}: {f['rule']}: {'; '.join(f['facts'])}")
    for text in unused:
        print(f"  an override answers nothing: {text}")
    return 0


def simulate(a: argparse.Namespace) -> int:
    folder = Path(a.folder)
    data, snapshot = _snapshot(folder)
    evaluation = _part(folder, EVALUATION, snapshot)
    copula = Copula.make(a.copula, a.degrees_of_freedom, a.tail_stress)
    out = portfolio_sim.simulate(data, evaluation["consensus"], evaluation["flags"], snapshot, a.years, a.seed, copula)
    _save(folder, SIMULATION, out)
    trail.add(folder, [{"step": "simulate", **{k: out[k] for k in ("input_snapshot_hash", "run_hash", "model_version", "settings",
                                                                   "provisional")},
                        "total": {k: out["total"][k] for k in ("mean", "p99", "cvar99")}}])
    t = out["total"]
    print(f"{len(out['risks'])} risks, {a.years:,} years, seed {a.seed}{' (provisional)' if out['provisional'] else ''}")
    print(f"{data.currency}: average year {report.money(t['mean'])}, VaR 99% {report.money(t['p99'])}, CVaR 99% {report.money(t['cvar99'])}")
    for x in out["left_out"]:
        print(f"  left out: {x['risk']}: {x['why']}")
    return 0


def make_report(a: argparse.Namespace) -> int:
    folder = Path(a.folder)
    data, snapshot = _snapshot(folder)
    evaluation = _part(folder, EVALUATION, snapshot)
    simulation = _part(folder, SIMULATION, snapshot) if (folder / SIMULATION).is_file() else None
    if simulation and simulation["settings"]["method"] != evaluation["consensus"]["method"]:
        raise ValidationError("The simulation was made with another way of combining the experts. Run simulate again.")
    last = trail.read(folder)[-1]["hash"]
    files = {"report.md": report.markdown(data, evaluation, simulation, last),
             "report.json": {"scope": vars(data.scope), "evaluation": evaluation, "simulation": simulation, "trail_hash": last},
             **report.tables(data, evaluation, simulation)}
    for name, content in files.items():
        _save(folder, name, content)
    trail.add(folder, [{"step": "report", "input_snapshot_hash": snapshot, "run_hash": simulation and simulation["run_hash"],
                        "files": sorted(files)}])
    print(f"Written in {folder}: {', '.join(files)}" + ("" if simulation else ". Without a simulation: run simulate for the year's losses"))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mesh-erm-eval", description="From untidy sheets to ERM figures that say what they rest on.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    i = sub.add_parser("ingest", help="read files into a snapshot; what cannot be read goes to quarantine")
    i.add_argument("files", nargs="*", help=".xlsx, .xlsm or .csv")
    i.add_argument("--mesh", metavar="FOLDER", help="also read AssuranceMesh's findings and declarations in this folder")
    i.add_argument("--out", required=True, help="where the folders per tenant and scope are")
    i.add_argument("--tenant", required=True)
    i.add_argument("--scope", required=True)
    i.add_argument("--kind", required=True, choices=(EXERCISE, CUSTOMER), help="invented data, or a customer's")
    i.add_argument("--as-of", type=date.fromisoformat, help="the day the data are seen from (today)")
    i.add_argument("--currency", default="DKK", help="the currency of the figures (DKK)")
    i.add_argument("--assume-currency", action="store_true", help="amounts without a currency are in --currency")
    i.add_argument("--rate", action="append", metavar="EUR=7.46", help="the price of another currency in --currency")
    i.add_argument("--decimal", choices=(",", "."), help="the decimal sign, for numbers that can be read in two ways")
    order = i.add_mutually_exclusive_group()
    order.add_argument("--day-first", dest="day_first", action="store_const", const=True, help="03/04/2026 is 3 April")
    order.add_argument("--month-first", dest="day_first", action="store_const", const=False, help="03/04/2026 is 4 March")
    i.add_argument("--mapping", metavar="FILE", help='JSON: {"losses": {"Your heading": "amount"}}')
    i.set_defaults(run=ingest)
    e = sub.add_parser("evaluate", help="the losses of the past, the experts, what depends on what, and the flags")
    e.add_argument("--method", choices=sme_consensus.METHODS, default="median", help="how several experts become one estimate")
    e.set_defaults(run=evaluate)
    s = sub.add_parser("simulate", help="the year's losses, by RiskMesh's engine")
    s.add_argument("--years", type=int, default=portfolio_sim.YEARS)
    s.add_argument("--copula", choices=("gaussian", "t"), default="gaussian", help="how correlated risks go wrong together")
    s.add_argument("--degrees-of-freedom", type=float)
    s.add_argument("--tail-stress", type=float, default=0.0)
    s.set_defaults(run=simulate)
    r = sub.add_parser("report", help="Markdown, JSON and CSV")
    r.set_defaults(run=make_report)
    for x in (e, s, r):
        x.add_argument("folder", help="the folder ingest made: OUT/TENANT/SCOPE")
    for x in (e, s):
        x.add_argument("--seed", type=int, default=42)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    a = parser().parse_args(argv)
    try:
        return int(a.run(a))
    except (DomainError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
