"""
The trail: one line of JSON per step, each with the hash of the one before it. A line that is changed, removed or moved
is seen the next time anything runs. Someone who can write the file can still make a whole new one, so keep a copy of
the last hash (it is in every report) where they cannot reach it.
"""

import getpass
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from coremesh.audit import GENESIS, sha256
from coremesh.jsondata import loads_object

from riskmesh.domain.errors import ValidationError
from riskmesh.private_files import make_private

from ..contracts import plain

FILE = "trail.jsonl"


class TrailError(ValidationError):
    """The trail has been changed. Nothing is added to it."""


def read(folder: Path) -> List[Dict[str, Any]]:
    """Every entry, checked. Raises TrailError at the first that does not fit."""
    path = folder / FILE
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    last = GENESIS
    for n, line in enumerate(path.read_bytes().split(b"\n"), 1):
        if not line:
            continue
        try:
            entry = loads_object(line, f"line {n}")
        except ValidationError as e:
            raise TrailError(f"{path}: line {n} cannot be read ({e}).") from e
        except ValueError as e:
            raise TrailError(f"{path}: line {n} cannot be read ({e}).") from e
        body = {k: v for k, v in entry.items() if k != "hash"}
        if entry.get("seq") != len(out) + 1 or entry.get("prev_hash") != last or entry.get("hash") != sha256(body):
            raise TrailError(f"{path}: line {n} has been changed, or one before it is missing.")
        last = entry["hash"]
        out.append(entry)
    return out


def _user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):
        return "unknown"


def add(folder: Path, steps: List[Dict[str, Any]]) -> str:
    """Adds the steps ({"step": ..., ...}) and gives the last hash. `account` is who ran it on this computer."""
    entries = read(folder)
    last = entries[-1]["hash"] if entries else GENESIS
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = []
    for n, step in enumerate(steps, len(entries) + 1):
        body = {"seq": n, "at": now, "account": _user(), **plain(step), "prev_hash": last}
        last = str(sha256(body))
        lines.append(json.dumps({**body, "hash": last}, ensure_ascii=False, allow_nan=False) + "\n")
    path = folder / FILE
    new = not path.exists()
    with open(path, "ab") as f:
        if new:
            make_private(str(path))
        f.write("".join(lines).encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())
    return last
