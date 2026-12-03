"""
A local FAIR analysis from an assessment sheet with three-point estimates.

Experts often give three figures per scenario, for the events per year and for the loss of one
event: the lowest, the most likely and the highest. This reads such a sheet as it is, stores each
row as a FAIR assessment in a workspace of its own (a JSON file), simulates them, and writes the
result. Nothing touches the main analysis.

- The events per year are the loss event frequency (LEF). A sheet with columns for the threat event
  frequency (TEF) and the vulnerability gives those instead; without them the vulnerability is 1,
  so every threat event is a loss event.
- The loss of one event is the primary loss, and the secondary loss with its probability when the
  sheet has them.
- The FAIR method turns these into distributions (see domain/methods.py): PERTs with the classic
  shape, and a Poisson whose uncertain rate is simulated as a Gamma with the rate's exact mean and
  variance (a negative binomial). The Gamma has no upper bound, so that part is an approximation.
"""

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..domain import xlsx
from ..domain.errors import ValidationError
from ..domain.risk_model import DEFAULT_PERCENTILES, loss_statistics

FIELDS = ("id", "name", "category", "description", "applicability", "freq_min", "freq_likely", "freq_max",
          "impact_min", "impact_likely", "impact_max", "vuln_min", "vuln_likely", "vuln_max",
          "secondary_probability", "secondary_min", "secondary_likely", "secondary_max", "confidence",
          "assumptions")
NUMBERS = ("freq_min", "freq_likely", "freq_max", "impact_min", "impact_likely", "impact_max")
OPTIONAL_NUMBERS = ("vuln_min", "vuln_likely", "vuln_max", "secondary_probability", "secondary_min",
                    "secondary_likely", "secondary_max")
GROUPS = {"vulnerability": ("vuln_min", "vuln_likely", "vuln_max"),
          "secondary loss": ("secondary_probability", "secondary_min", "secondary_likely", "secondary_max")}
# headers that are recognised, compared without case, spaces and punctuation
HEADERS: Dict[str, Tuple[str, ...]] = {
    "id": ("scenario id", "risk id", "id"),
    "name": ("scenario", "scenario name", "risk", "risk name", "name", "title"),
    "category": ("domain", "category", "risk category"),
    "description": ("description",),
    "applicability": ("applicability", "applicable", "relevant"),
    "freq_min": ("occ min", "occurrence min", "frequency min", "events min", "events per year min", "freq min",
                 "rate min", "lef min", "loss event frequency min", "tef min", "threat event frequency min"),
    "freq_likely": ("occ likely", "occurrence likely", "frequency likely", "events likely",
                    "events per year likely", "freq likely", "rate likely", "occ most likely",
                    "frequency most likely", "occ mode", "frequency mode", "lef likely", "lef most likely",
                    "loss event frequency likely", "tef likely", "tef most likely",
                    "threat event frequency likely"),
    "freq_max": ("occ max", "occurrence max", "frequency max", "events max", "events per year max", "freq max",
                 "rate max", "lef max", "loss event frequency max", "tef max", "threat event frequency max"),
    "impact_min": ("impact min", "loss min", "consequence min", "primary loss min", "loss magnitude min"),
    "impact_likely": ("impact likely", "loss likely", "consequence likely", "impact most likely",
                      "loss most likely", "impact mode", "loss mode", "primary loss likely",
                      "primary loss most likely", "loss magnitude likely"),
    "impact_max": ("impact max", "loss max", "consequence max", "primary loss max", "loss magnitude max"),
    "vuln_min": ("vulnerability min", "vuln min"),
    "vuln_likely": ("vulnerability likely", "vulnerability most likely", "vuln likely", "vuln most likely"),
    "vuln_max": ("vulnerability max", "vuln max"),
    "secondary_probability": ("secondary probability", "probability of secondary loss", "p secondary",
                              "secondary loss probability"),
    "secondary_min": ("secondary loss min", "secondary min"),
    "secondary_likely": ("secondary loss likely", "secondary loss most likely", "secondary likely"),
    "secondary_max": ("secondary loss max", "secondary max"),
    "confidence": ("confidence 1 5", "confidence"),
    "assumptions": ("assumptions", "assumption", "rationale"),
}
NOT_APPLICABLE = ("not applicable", "not relevant", "n/a", "na", "no", "ikke relevant", "ikke anvendelig", "nej")
MAX_HEADER_ROW = 30
MAX_RISKS = 1_000
APPROXIMATION = ("FAIR: the events per year are a Poisson with an uncertain rate (TEF x vulnerability, or the "
                 "loss event frequency given directly). The rate is simulated as a Gamma with its exact mean and "
                 "variance (a negative binomial), which has no upper bound, so that part is an approximation. "
                 "The PERTs have the classic shape (4) unless the confidence sets it.")


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


@dataclass
class Row:
    number: int
    values: Dict[str, Any]


@dataclass
class Sheet:
    """What was read: the rows to assess, the rows left out and why, and where each field came from."""
    name: str
    header_row: int
    columns: Dict[str, str]
    rows: List[Row] = field(default_factory=list)
    skipped: List[Dict[str, Any]] = field(default_factory=list)


def find_columns(header: Sequence[Any], overrides: Optional[Dict[str, str]] = None) -> Dict[str, int]:
    """{field: column index} for the fields this header row has. Overrides give a header for a field."""
    index = {}
    for i, h in enumerate(header):
        k = _key(h)
        if k and k not in index:
            index[k] = i
    found: Dict[str, int] = {}
    for f in FIELDS:
        wanted = [_key(overrides[f])] if overrides and f in overrides else [_key(h) for h in HEADERS[f]]
        for w in wanted:
            if w in index:
                found[f] = index[w]
                break
    return found


def read_sheet(content: bytes, sheet: Optional[str] = None, columns: Optional[Dict[str, str]] = None) -> Sheet:
    """Reads the assessment sheet. Raises ValidationError with every row that cannot be used."""
    unknown = set(columns or {}) - set(FIELDS)
    if unknown:
        raise ValidationError(f"Unknown field(s) {', '.join(sorted(unknown))}; use {', '.join(FIELDS)}.")
    try:
        wb = xlsx.open_workbook(content)
    except ValueError as e:
        raise ValidationError(f"The workbook could not be used: {e}") from e
    names = [sheet] if sheet else list(wb.sheetnames)
    if sheet and sheet not in wb.sheetnames:
        raise ValidationError(f"There is no sheet called {sheet!r}; the workbook has {', '.join(wb.sheetnames)}.")
    found: List[Sheet] = []
    refused: List[ValidationError] = []
    try:
        for name in names:
            rows = xlsx.rows(wb[name])
            for number, header in enumerate(rows, start=1):
                if number > MAX_HEADER_ROW:
                    break
                cols = find_columns(header, columns)
                if all(f in cols for f in NUMBERS) and ("id" in cols or "name" in cols):
                    try:
                        found.append(_read_rows(name, number, header, cols, rows))
                    except ValidationError as e:
                        refused.append(e)
                    break
    except ValueError as e:
        raise ValidationError(f"The workbook could not be used: {e}") from e
    # without a named sheet, the one with the most risks (an instructions sheet may show an example)
    if found:
        return max(found, key=lambda s: len(s.rows))
    if refused:
        raise refused[0]
    raise ValidationError(
        "No sheet has a header row with an ID or name and min, likely and max for both the events per year and "
        "the loss of one event (e.g. 'Occ. min', 'Occ. likely', 'Occ. max', 'Impact min', 'Impact likely', "
        "'Impact max'). Name the columns with --column FIELD=HEADER" + ("" if sheet else ", or the sheet with --sheet")
        + ".")


def _number(value: Any) -> Optional[float]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError("is not a number")
    if isinstance(value, (int, float)):
        out = float(value)
    else:
        text = str(value).strip().replace(" ", "").replace(" ", "")
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", text):  # 1.000.000,5
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"-?\d+,\d+", text):                 # 2,5
            text = text.replace(",", ".")
        else:
            text = text.replace(",", "")                          # 1,000,000.5
        try:
            out = float(text)
        except ValueError:
            raise ValueError(f"{value!r} is not a number") from None
    if out != out or out in (float("inf"), float("-inf")):
        raise ValueError("is not a finite number")
    return out


def _read_rows(name: str, header_row: int, header: Sequence[Any], cols: Dict[str, int], rows: Any) -> Sheet:
    out = Sheet(name, header_row, {f: str(header[i]) for f, i in cols.items()})
    errors: List[str] = []
    ids: Dict[str, int] = {}
    for number, raw in enumerate(rows, start=header_row + 1):
        def cell(f: str, raw: Sequence[Any] = raw) -> Any:
            i = cols.get(f)
            return raw[i] if i is not None and i < len(raw) else None
        text = {f: (str(cell(f)).strip() if cell(f) is not None else "") for f in FIELDS
                if f not in NUMBERS + OPTIONAL_NUMBERS}
        nums: Dict[str, Optional[float]] = {}
        problems = []
        for f in NUMBERS + tuple(f for f in OPTIONAL_NUMBERS if f in cols):
            try:
                nums[f] = _number(cell(f))
            except ValueError as e:
                problems.append(f"{out.columns[f]} {e}")
        label = text["id"] or text["name"]
        if not label and all(v is None for v in nums.values()) and not problems:
            continue  # an empty row
        if not label:
            errors.append(f"row {number}: no ID or name")
            continue
        if _key(text["applicability"]) in NOT_APPLICABLE:
            out.skipped.append({"row": number, "id": text["id"], "name": text["name"], "reason": "not applicable"})
            continue
        for group, fs in GROUPS.items():
            given = [f for f in fs if nums.get(f) is not None]
            if given and len(given) < len(fs):
                problems.append(f"the {group} needs all of " + ", ".join(out.columns.get(f, f) for f in fs))
            for f in fs:
                if not given:
                    nums[f] = None
        if not problems:
            missing = [out.columns[f] for f in NUMBERS if nums[f] is None]
            if missing:
                problems.append("no value in " + ", ".join(missing))
        if not problems:
            if any(v is not None and v < 0 for v in nums.values()):
                problems.append("a figure is negative")
            labels = {"freq": "events per year", "impact": "loss", "vuln": "vulnerability",
                      "secondary": "secondary loss"}
            for kind, label_ in labels.items():
                trio = [nums.get(f"{kind}_{p}") for p in ("min", "likely", "max")]
                if None in trio:
                    continue
                lo, mode, hi = trio
                assert lo is not None and mode is not None and hi is not None
                if not lo <= mode <= hi:
                    problems.append(f"{label_}: min <= likely <= max does not hold ({lo:g}, {mode:g}, {hi:g})")
            if nums.get("vuln_max") is not None and nums["vuln_max"] > 1:  # type: ignore[operator]
                problems.append("the vulnerability is a share, from 0 to 1")
            p_sec = nums.get("secondary_probability")
            if p_sec is not None and p_sec > 1:
                problems.append("the probability of secondary loss is from 0 to 1")
        confidence = None
        if text["confidence"]:
            try:
                c = _number(text["confidence"])
                if c is None or c != int(c) or not 1 <= c <= 5:
                    raise ValueError
                confidence = int(c)
            except ValueError:
                problems.append(f"confidence must be 1-5 (got {text['confidence']!r})")
        if text["id"]:
            if text["id"] in ids:
                problems.append(f"the ID {text['id']!r} is also in row {ids[text['id']]}")
            ids.setdefault(text["id"], number)
        if problems:
            errors.append(f"row {number} ({label}): " + "; ".join(problems))
            continue
        if nums["freq_max"] == 0 or nums["impact_max"] == 0 or nums.get("vuln_max") == 0:
            out.skipped.append({"row": number, "id": text["id"], "name": text["name"],
                                "reason": "no events or no loss (assessed as no risk)"})
            continue
        out.rows.append(Row(number, {**text, **nums, "confidence": confidence}))
    if errors:
        raise ValidationError(f"{len(errors)} row(s) in '{name}' cannot be used:\n  " + "\n  ".join(errors[:50])
                              + (f"\n  ... and {len(errors) - 50} more" if len(errors) > 50 else ""))
    if not out.rows:
        raise ValidationError(f"'{name}' has no risks to assess.")
    if len(out.rows) > MAX_RISKS:
        raise ValidationError(f"'{name}' has {len(out.rows)} risks; at most {MAX_RISKS:,} can be assessed at once.")
    return out


def _trio(v: Dict[str, Any], kind: str) -> Dict[str, float]:
    return {"min": v[f"{kind}_min"], "mode": v[f"{kind}_likely"], "max": v[f"{kind}_max"]}


def parse_shapes(text: Optional[str]) -> Optional[List[float]]:
    """'2,3,4,5,6': the PERT shape for confidence 1 to 5."""
    if not text:
        return None
    try:
        values = [float(x) for x in text.split(",")]
    except ValueError:
        raise ValidationError("The shapes must be five numbers, e.g. 2,3,4,5,6") from None
    if len(values) != 5 or not all(0.5 <= x <= 100 for x in values):
        raise ValidationError("The shapes must be five numbers from 0.5 to 100, for confidence 1 to 5, "
                              "e.g. 2,3,4,5,6")
    return values


def fair_inputs(row: Row, shapes: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    """The row as the inputs of a FAIR assessment; with shapes, its confidence sets the PERT shape."""
    v = row.values
    inputs: Dict[str, Any] = {"tef": _trio(v, "freq"), "primary_loss": _trio(v, "impact"),
                              "vulnerability": (_trio(v, "vuln") if v.get("vuln_min") is not None
                                                else {"min": 1.0, "mode": 1.0, "max": 1.0})}
    if v.get("secondary_probability") is not None:
        inputs["secondary_probability"] = v["secondary_probability"]
        inputs["secondary_loss"] = _trio(v, "secondary")
    if shapes is not None and v.get("confidence") is not None:
        inputs["pert_shape"] = float(shapes[v["confidence"] - 1])
    return inputs


def assess(content: bytes, source: str, out_json: str, *, sheet: Optional[str] = None,
           columns: Optional[Dict[str, str]] = None, shapes: Optional[Sequence[float]] = None,
           title: Optional[str] = None, n_trials: int = 100_000, seed: int = 42, level: float = 95,
           replace: bool = False) -> Dict[str, Any]:
    """
    Reads the sheet, stores the risks in a new JSON workspace at out_json, simulates them and
    returns the result. Refuses to overwrite out_json unless replace is True.
    """
    from ..storage import JsonRepository
    from .risk_service import RiskService

    if not 1_000 <= n_trials <= 1_000_000:
        raise ValidationError("The number of simulated years must be between 1,000 and 1,000,000.")
    if not 50 <= level <= 99.9:
        raise ValidationError("The tail level must be between 50 and 99.9.")
    read = read_sheet(content, sheet, columns)
    if os.path.exists(out_json):
        if not replace:
            raise ValidationError(f"{out_json} already exists; choose another name or replace it.")
        os.remove(out_json)
    svc = RiskService(JsonRepository(out_json))
    try:
        name = title or os.path.splitext(os.path.basename(source))[0]
        unit = svc.create_business_unit(name[:200])
        digest = hashlib.sha256(content).hexdigest()
        made: Dict[str, Dict[str, Any]] = {}
        for row in read.rows:
            v = row.values
            label = " ".join(x for x in (v["id"], v["name"]) if x)
            notes = [v["description"], f"Assumptions: {v['assumptions']}" if v["assumptions"] else "",
                     f"From {os.path.basename(source)}, sheet '{read.name}', row {row.number}"
                     + (f", confidence {v['confidence']}" if v["confidence"] else "") + "."]
            try:
                risk = svc.create_risk(unit.id, label[:200], method="fair", method_inputs=fair_inputs(row, shapes),
                                       category=v["category"] or None, description="\n".join(n for n in notes if n))
            except ValidationError as e:
                raise ValidationError(f"Row {row.number} ({label}): {e}") from e
            made[risk.id] = {"row": row.number, "id": v["id"], "name": v["name"], "category": v["category"] or None,
                             "confidence": v["confidence"], "frequency": risk.frequency, "impact": risk.impact,
                             "three_points": {f: v.get(f) for f in NUMBERS + OPTIONAL_NUMBERS},
                             "lef_given": v.get("vuln_min") is None}
        result = svc.simulate(n_trials, seed)
        percentiles = tuple(sorted(set(DEFAULT_PERCENTILES) | {level}))
        total = loss_statistics(result.total_losses(), percentiles, tail_level=level)
        tail = result.tail_allocation(level)
        per_risk = {r["id"]: r for r in tail["risks"]}
        risks = []
        for rid, info in made.items():
            stats = loss_statistics(result.risk_losses[rid], percentiles, tail_level=level)
            t = per_risk[rid]
            risks.append({**info, **{k: stats[k] for k in ("mean", "p50", "p90", "p99")},
                          "prob_any_loss": stats["prob_any_loss"], "tail_contribution": t["contribution"],
                          "tail_share": t["share"], "tail_std_error": t["std_error"]})
        risks.sort(key=lambda r: r["tail_contribution"], reverse=True)
        return {
            "source": {"file": os.path.basename(source), "sha256": digest, "sheet": read.name,
                       "header_row": read.header_row, "columns": read.columns},
            "workspace": os.path.abspath(out_json),
            "settings": {"n_trials": n_trials, "seed": seed, "tail_level": level, "method": "FAIR",
                         "pert_shapes_by_confidence": list(shapes) if shapes else None},
            "note": APPROXIMATION,
            "total": total, "tail_years": tail["tail_years"],
            "risks": risks, "categories": tail["categories"], "skipped": read.skipped,
        }
    finally:
        svc.repo.close()


def config_for(json_path: str, title: str) -> str:
    """A riskmesh.toml that opens the analysis' workspace."""
    return (f"# Opens the local analysis: riskmesh --config <this file> simulate\n[storage]\n"
            f"title = {json.dumps(title)}\nbackend = \"json\"\njson_path = {json.dumps(os.path.abspath(json_path))}\n")


def write_workbook(result: Dict[str, Any], path: str) -> None:
    """The result as a workbook: summary, risks, categories and the rows left out."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from .spreadsheet import append_row

    level = f"{result['settings']['tail_level']:g}"
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    t = result["total"]
    rows: List[List[Any]] = [
        ["Local risk analysis", ""],
        ["Source", result["source"]["file"]], ["Sheet", result["source"]["sheet"]],
        ["SHA-256 of the source", result["source"]["sha256"]],
        ["Simulated years", result["settings"]["n_trials"]], ["Seed", result["settings"]["seed"]],
        ["Method", "FAIR (loss event frequency x loss magnitude)"],
        ["PERT shape by confidence 1-5", ", ".join(f"{x:g}" for x in result["settings"]["pert_shapes_by_confidence"])
         if result["settings"]["pert_shapes_by_confidence"] else "4 for all (classic PERT)"],
        ["Risks assessed", len(result["risks"])], ["Rows left out", len(result["skipped"])],
        ["", ""],
        ["Expected annual loss", t["mean"]], ["P50", t["p50"]], ["P90", t["p90"]], ["P95", t["p95"]],
        ["P99", t["p99"]], [f"TVaR {level} (average of the worst years)", t[f"tvar{level}"]],
        ["Chance of any loss in a year", t["prob_any_loss"]],
        ["", ""], ["Note", result["note"]],
        ["", "Percentiles of single risks cannot be added up; the tail contributions can."],
    ]
    for r in rows:
        append_row(ws, r)
    ws["A1"].font = Font(bold=True, size=13)
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 40, 70

    ws = wb.create_sheet("Risks")
    append_row(ws, ["Row", "ID", "Name", "Category", "Confidence", "LEF or TEF min", "likely", "max",
                    "Primary loss min", "likely", "max", "Expected annual loss", "P50", "P90", "P99",
                    "Chance of a loss", f"Contribution to TVaR {level}", "Share of the tail", "+/-"])
    for r in result["risks"]:
        p = r["three_points"]
        append_row(ws, [r["row"], r["id"], r["name"], r["category"], r["confidence"], p["freq_min"],
                        p["freq_likely"], p["freq_max"], p["impact_min"], p["impact_likely"], p["impact_max"],
                        r["mean"], r["p50"], r["p90"], r["p99"], r["prob_any_loss"], r["tail_contribution"],
                        r["tail_share"], r["tail_std_error"]])
    ws = wb.create_sheet("Categories")
    append_row(ws, ["Category", "Risks", f"Contribution to TVaR {level}", "Share of the tail"])
    for c in result["categories"]:
        append_row(ws, [c["category"] or "(none)", c["risk_count"], c["contribution"], c["share"]])
    ws = wb.create_sheet("Left out")
    append_row(ws, ["Row", "ID", "Name", "Reason"])
    for s in result["skipped"]:
        append_row(ws, [s["row"], s["id"], s["name"], s["reason"]])
    for sheet in wb.worksheets[1:]:
        for cell in sheet[1]:
            cell.font = Font(bold=True)
    wb.save(path)
