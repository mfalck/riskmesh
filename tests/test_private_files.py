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


# -- written whole or not at all ----------------------------------------------------------------------

def test_a_private_file_is_written_whole(tmp_path):
    from riskmesh.domain import files
    path = files.write_private(tmp_path / "sub" / "f.json", b"one")
    assert path.read_bytes() == b"one" and is_private(path)
    with pytest.raises(FileExistsError, match="already exists"):
        files.write_private(path, b"two")
    files.write_private(path, b"two", overwrite=True)
    assert path.read_bytes() == b"two" and is_private(path)
    assert [p.name for p in path.parent.iterdir()] == ["f.json"]   # no temporary file is left


def test_an_old_readable_file_is_replaced_by_a_private_one(tmp_path):
    from riskmesh.domain import files
    path = tmp_path / "f.json"
    path.write_bytes(b"old")
    if sys.platform != "win32":
        os.chmod(path, 0o644)
    files.write_private(path, b"new", overwrite=True)
    assert path.read_bytes() == b"new" and is_private(path)


def test_a_failed_write_leaves_the_old_file_and_no_temporary_one(tmp_path, monkeypatch):
    from riskmesh.domain import files
    path = tmp_path / "f.json"
    path.write_bytes(b"old")

    def broken(*_a):
        raise OSError("disk full")
    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(OSError, match="disk full"):
        files.write_private(path, b"new", overwrite=True)
    assert path.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["f.json"]


@pytest.mark.parametrize("overwrite", [False, True])
def test_a_symbolic_link_is_never_written_through(tmp_path, overwrite):
    from riskmesh.domain import files
    target = tmp_path / "elsewhere"
    target.write_bytes(b"keep")
    link = tmp_path / "f.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this system does not let the tests make symbolic links")
    with pytest.raises(FileExistsError, match="symbolic link"):
        files.write_private(link, b"x", overwrite=overwrite)
    assert target.read_bytes() == b"keep"


def test_a_backup_is_written_whole_and_can_be_restored(tmp_path, monkeypatch):
    from riskmesh.presentation import cli
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "data.json"))
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "backup.json"
    assert cli.main(["backup", str(out)]) in (0, None)
    assert cli.main(["backup", str(out)]) in (0, None)   # an existing backup is replaced, as before
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".backup")] == []
    assert cli.main(["restore", "--force", str(out)]) == 0
