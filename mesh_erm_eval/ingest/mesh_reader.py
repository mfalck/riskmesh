"""
Findings and declarations from AssuranceMesh's own database, read and never changed: the file is opened as if it were
on a read-only disk, so not even a lock is made beside it. start_mesh.json gives the unit the folder is about.
"""

import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from coremesh.jsondata import loads_object

from riskmesh.domain.errors import ValidationError

from ..contracts import Attestation, Dataset, Finding, Link, SheetReport, Source, key

DATABASE, START = "assurancemesh.db", "start_mesh.json"
NEEDS = {"findings": {"id", "key", "title", "severity", "state", "control_id", "report_id", "found_on", "due"}, "controls": {"id", "key"},
         "assurance_reports": {"id", "title", "subject", "expires", "bridge_until", "period_end", "carve_outs",
                               "user_entity_controls", "control_ids"}}


def _day(text: Any) -> Optional[date]:
    return date.fromisoformat(str(text)[:10]) if text else None


def _json(text: Any, otherwise: Any) -> Any:
    try:
        return json.loads(text) if text else otherwise
    except ValueError:
        return otherwise


def add_folder(data: Dataset, folder: Path) -> None:
    """Adds what the folder of `start_mesh.py` holds to the snapshot."""
    db = folder / DATABASE
    if not db.is_file():
        raise ValidationError(f"There is no {DATABASE} in {folder}.")
    for suffix in ("-wal", "-journal"):
        beside = Path(str(db) + suffix)
        if beside.exists() and beside.stat().st_size:
            raise ValidationError(f"{DATABASE} has changes that are not written yet. Close AssuranceMesh and try again.")
    start = folder / START
    if start.is_file():
        content = start.read_bytes()
        unit = loads_object(content, START).get("unit")
        data.settings["unit"] = unit if isinstance(unit, str) else None
        data.files.append({"file": START, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)})
    sha = hashlib.sha256(db.read_bytes()).hexdigest()
    data.files.append({"file": DATABASE, "sha256": sha, "bytes": db.stat().st_size})
    try:
        base = sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        base.row_factory = sqlite3.Row
        try:
            _read(data, base, sha)
        finally:
            base.close()
    except (sqlite3.Error, ValueError) as e:
        raise ValidationError(f"{DATABASE} cannot be read: {e}") from e
    if hashlib.sha256(db.read_bytes()).hexdigest() != sha:
        raise ValidationError(f"{DATABASE} changed while it was read. Close AssuranceMesh and try again.")
    data.check()


def _read(data: Dataset, base: sqlite3.Connection, sha: str) -> None:
    for table, need in NEEDS.items():
        have = {r["name"] for r in base.execute(f"PRAGMA table_info({table})")}
        if not need <= have:
            raise ValidationError(f"{DATABASE} is from another version of AssuranceMesh ({table} has no "
                                  f"{', '.join(sorted(need - have))}).")
    controls = {r["id"]: r["key"] for r in base.execute("SELECT id, key FROM controls")}
    reports: Dict[str, str] = {}
    linked = {(key(x.from_id), key(x.to_id)) for x in data.records["links"]}
    known = {key(f.id) for f in data.records["findings"]}

    def note(table: str, rows: int) -> None:
        data.sheets.append(SheetReport(DATABASE, table, None, rows, rows))

    rows: List[Any] = list(base.execute("SELECT * FROM assurance_reports ORDER BY title, id"))
    for n, r in enumerate(rows, 1):
        subject = _json(r["subject"], {}) or {}
        # a report about no supplier in particular is still a report: it is its own subject
        supplier = str(subject.get("label") or r["title"])
        reports[r["id"]] = supplier
        source = Source(DATABASE, sha, "assurance_reports", n)
        until = max((d for d in (_day(r["expires"]), _day(r["bridge_until"])) if d), default=None)
        data.records["attestations"].append(Attestation(
            supplier, source, r["title"], _day(r["period_end"]), until,
            [r["carve_outs"].strip()] if (r["carve_outs"] or "").strip() else [],
            [str(t) for t in _json(r["user_entity_controls"], [])]))
        for control in _json(r["control_ids"], []):
            to = controls.get(control)
            if to and (key(supplier), key(to)) not in linked:     # what the user's own file says goes first
                linked.add((key(supplier), key(to)))
                data.records["links"].append(Link(supplier, to, source, "supplier", "control"))
    note("assurance_reports", len(rows))
    rows = list(base.execute("SELECT * FROM findings ORDER BY key"))
    for n, r in enumerate(rows, 1):
        if key(r["key"]) in known:
            raise ValidationError(f"The finding {r['key']} is both in {DATABASE} and in a file: leave it out of the file.")
        data.records["findings"].append(Finding(
            r["key"], controls.get(r["control_id"]) or reports.get(r["report_id"]) or r["key"],
            Source(DATABASE, sha, "findings", n), r["title"], r["severity"],
            "CLOSED" if r["state"] in ("VERIFIED", "CLOSED") else "OPEN", "FINDING", _day(r["found_on"]), _day(r["due"])))
    note("findings", len(rows))
