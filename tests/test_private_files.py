"""The data, its lock, SQLite databases, backups and the signing key can only be read by their owner."""

import os
import stat
import subprocess
import sys

import pytest

from riskmesh.private_files import make_private
from riskmesh.storage import JsonRepository


def is_private(path) -> bool:
    if sys.platform == "win32":
        # a protected access list with the user and SYSTEM only: nothing inherited from the folder
        out = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
        entries = [line.split(str(path))[-1].strip() for line in out.splitlines()[:-1] if line.strip()]
        entries = [e for e in entries if e]
        return (len(entries) == 2 and not any("(I)" in e for e in entries)
                and any(e.startswith("NT AUTHORITY\\SYSTEM:") or e.startswith("NT-MYNDIGHED\\SYSTEM:") for e in entries))
    return stat.S_IMODE(os.stat(path).st_mode) & 0o077 == 0


def test_make_private(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("x")
    if sys.platform != "win32":
        os.chmod(path, 0o644)
    assert make_private(str(path))
    assert is_private(path)
    path.write_text("still the owner's")  # the owner can still change it
    assert path.read_text() == "still the owner's"


def test_the_json_data_and_its_lock_are_private(tmp_path):
    from riskmesh.services import RiskService
    path = tmp_path / "data.json"
    repo = JsonRepository(str(path))
    try:
        RiskService(repo).create_business_unit("IT")
        assert is_private(path)
        assert is_private(str(path) + ".lock")
    finally:
        repo.close()


def test_a_sqlite_database_is_private(tmp_path):
    pytest.importorskip("sqlalchemy")
    from riskmesh.storage.sql_store import SqlRepository
    path = tmp_path / "data.db"
    repo = SqlRepository(f"sqlite:///{path.as_posix()}")
    repo.engine.dispose()
    assert is_private(path)


def test_a_backup_is_private(tmp_path, monkeypatch):
    from riskmesh.presentation import cli
    data = tmp_path / "data.json"
    out = tmp_path / "backup.json"
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(data))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["backup", str(out)]) in (0, None)
    assert is_private(out)


def test_the_signing_key_is_private(tmp_path):
    pytest.importorskip("cryptography")
    from riskmesh.domain import anchoring
    path, _ = anchoring.generate_key(tmp_path / "key.pem")
    assert is_private(path)
