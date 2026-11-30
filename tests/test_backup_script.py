"""docker/backup.sh: a failed or incomplete backup is never saved, and never costs an older one."""

import gzip
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "docker" / "backup.sh"
SH = shutil.which("sh")
pytestmark = pytest.mark.skipif(SH is None, reason="needs a POSIX shell")

DONE = b"-- PostgreSQL database dump complete\n--\n\n\\unrestrict abc\n"
GOOD = b"CREATE TABLE x ();\n--\n" + DONE


class Backups:
    def __init__(self, path):
        self.dir = path / "backups"
        self.dir.mkdir()
        self.path = path

    def old(self, days, content=GOOD):
        stamp = time.time() - days * 86400
        f = self.dir / time.strftime("riskmesh-%Y-%m-%d_%H%M.sql.gz", time.localtime(stamp))
        f.write_bytes(gzip.compress(content))
        os.utime(f, (stamp, stamp))
        return f.name

    def names(self):
        return {f.name for f in self.dir.iterdir() if f.name != ".last-success"}

    def run(self, content=GOOD, status=0, truncate=None, **env):
        """Runs `backup.sh once` with a pg_dump that writes this and ends with this status."""
        data = gzip.compress(content)
        (self.path / "dump.gz").write_bytes(data[:truncate])
        fake = self.path / "pg_dump"
        fake.write_bytes(b'#!/bin/sh\nwhile [ "$1" != "-f" ]; do shift; done\ncat "$DUMP" > "$2"\nexit "$STATUS"\n')
        fake.chmod(0o755)
        # on Windows `find` and `sort` must be the shell's own, not the ones from System32
        return subprocess.run([SH, "-c", 'PATH="/usr/bin:/bin:$PATH"; export PATH; exec sh "$1" once', "sh",
                               SCRIPT.as_posix()], capture_output=True, text=True, timeout=120,
                              env={**os.environ, "BACKUP_DIR": self.dir.as_posix(), "PG_DUMP": fake.as_posix(),
                                   "DUMP": (self.path / "dump.gz").as_posix(), "STATUS": str(status), **env})


@pytest.fixture
def backups(tmp_path):
    return Backups(tmp_path)


def test_a_good_backup_is_saved(backups):
    r = backups.run()
    assert r.returncode == 0, r.stderr
    (name,) = backups.names()
    assert name.endswith(".sql.gz") and gzip.decompress((backups.dir / name).read_bytes()) == GOOD
    assert (backups.dir / ".last-success").exists()


@pytest.mark.parametrize("case", [
    {"status": 1},                                  # pg_dump says it failed, although the file looks right
    {"status": 1, "content": b""},
    {"content": b""},                               # an empty dump (what the old version saved as a backup)
    {"content": b"CREATE TABLE x ();\n"},           # it stopped before the end
    {"truncate": 30},                               # the disk was full
    {"truncate": 0},
], ids=str)
def test_a_failed_backup_is_not_saved_and_deletes_nothing(backups, case):
    old = {backups.old(days) for days in (*range(1, 12), 40, 50, 60)}
    (backups.dir / "riskmesh-2020-01-01_000000.sql.gz.partial").write_bytes(b"left over")
    r = backups.run(**case)
    assert r.returncode != 0 and "BACKUP FAILED" in r.stderr
    assert backups.names() == old and not (backups.dir / ".last-success").exists()


def test_old_backups_are_deleted_after_a_good_one(backups):
    recent = {backups.old(days) for days in range(1, 12)}
    for days in (40, 50, 60):
        backups.old(days)
    (backups.dir / "other-file.txt").write_text("not ours")
    os.utime(backups.dir / "other-file.txt", (0, 0))
    assert backups.run().returncode == 0
    assert recent < backups.names() and "other-file.txt" in backups.names()
    assert len(backups.names()) == len(recent) + 2  # the new one and the other file


def test_the_newest_complete_backups_are_kept_however_old_they_are(backups):
    """After a long time with failed backups (and empty files from the old version), good old ones remain."""
    good = [backups.old(days) for days in range(40, 50)]
    empty = {backups.old(days, b"") for days in range(1, 10)}
    assert backups.run().returncode == 0
    left = backups.names()
    assert set(good[:6]) < left and not set(good[6:]) & left  # with the new one: 7 complete backups
    assert empty < left  # not old enough to delete


def test_the_settings_must_be_numbers(backups):
    old = backups.old(50)
    for value in ("", "x", "-1", "1; rm -rf /"):
        r = backups.run(KEEP_DAYS=value) if value else backups.run(KEEP_MIN="0")
        assert r.returncode == (2 if value else 0)
    assert len(backups.names()) >= 1 and old not in backups.names()  # KEEP_MIN=0 still keeps the new one


def test_the_compose_file_uses_the_script_and_it_has_unix_line_endings():
    assert b"\r" not in SCRIPT.read_bytes()
    assert "*.sh text eol=lf" in (ROOT / ".gitattributes").read_text()
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert 'entrypoint: ["/bin/sh", "/backup.sh"]' in compose and "./docker/backup.sh:/backup.sh:ro" in compose
    assert "pg_dump -h" not in compose
