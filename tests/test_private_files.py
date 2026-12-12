"""Files with secrets (backups, the SQLite database, keys) are readable only by their owner."""

import json
import os
import stat
import sys

import pytest

from riskmesh.domain import files
from riskmesh.presentation.cli import main
from riskmesh.storage.sql_store import SqlRepository

posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows: the folder's permissions apply, not a mode")


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.fixture
def open_umask():
    old = os.umask(0o022)   # what most systems use: new files readable by everyone
    yield
    os.umask(old)


# -- the writer ---------------------------------------------------------------------------------------

def test_a_private_file_is_written_whole(tmp_path):
    path = files.write_private(tmp_path / "sub" / "f.json", b"one")
    assert path.read_bytes() == b"one"
    with pytest.raises(FileExistsError, match="already exists"):
        files.write_private(path, b"two")
    files.write_private(path, b"two", overwrite=True)
    assert path.read_bytes() == b"two"
    assert [p.name for p in path.parent.iterdir()] == ["f.json"]   # no temporary file is left


def test_a_failed_write_leaves_the_old_file_and_no_temporary_one(tmp_path, monkeypatch):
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


@posix
def test_an_old_readable_file_becomes_private(tmp_path, open_umask):
    path = tmp_path / "f.json"
    path.write_bytes(b"old")
    os.chmod(path, 0o644)
    files.write_private(path, b"new", overwrite=True)
    assert mode(path) == 0o600


# -- the backup ---------------------------------------------------------------------------------------

def cli(tmp_path, *args):
    cfg = tmp_path / "riskmesh.toml"
    if not cfg.exists():
        cfg.write_text(f'[storage]\nbackend = "json"\npath = "{(tmp_path / "data.json").as_posix()}"\n',
                       encoding="utf-8")
    return main(["--config", str(cfg), *args])


def test_the_backup_is_written_whole_and_can_be_restored(tmp_path, capsys):
    out = tmp_path / "backup.json"
    assert cli(tmp_path, "backup", str(out)) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["content_sha256"]
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".backup")] == []
    assert cli(tmp_path, "backup", str(out)) == 0   # an existing backup is replaced, as before
    assert cli(tmp_path, "restore", "--force", str(out)) == 0


@posix
def test_the_backup_is_private(tmp_path, open_umask):
    out = tmp_path / "backup.json"
    out.write_text("{}", encoding="utf-8")
    os.chmod(out, 0o644)
    assert cli(tmp_path, "backup", str(out)) == 0
    assert mode(out) == 0o600


# -- the SQLite database ------------------------------------------------------------------------------

@posix
def test_a_new_sqlite_database_is_private(tmp_path, open_umask):
    path = tmp_path / "data.db"
    SqlRepository(f"sqlite:///{path}")
    assert mode(path) == 0o600


@posix
def test_an_existing_sqlite_database_keeps_its_mode(tmp_path, open_umask):
    """Its owner chose it (a shared folder, a group of readers); RiskMesh only makes new files private."""
    path = tmp_path / "data.db"
    SqlRepository(f"sqlite:///{path}")
    os.chmod(path, 0o640)
    SqlRepository(f"sqlite:///{path}")
    assert mode(path) == 0o640


def test_a_sqlite_database_in_memory_or_new_still_works(tmp_path):
    SqlRepository("sqlite://")
    SqlRepository("sqlite:///:memory:")
    path = tmp_path / "data.db"
    SqlRepository(f"sqlite:///{path}")
    assert path.stat().st_size > 0
