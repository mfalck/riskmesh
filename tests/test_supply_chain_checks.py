"""The checks CI runs on the supply chain (tools/check_secrets.py, tools/check_packages.py) find what they should."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import check_packages  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def scan(repo, revisions):
    return subprocess.run([sys.executable, str(TOOLS / "check_secrets.py"), revisions], cwd=repo,
                          capture_output=True, text=True)


def test_a_key_in_an_added_line_is_found_without_showing_it(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("nothing here\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "first")
    key = "AKIA" + "Q7" * 8                                # built here, so this file is no hit itself
    (tmp_path / "config.py").write_text(f'aws = "{key}"\n')
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "second")
    found = scan(tmp_path, "HEAD~1..HEAD")
    assert found.returncode == 1
    assert "AWS access key: config.py" in found.stdout and key not in found.stdout
    assert scan(tmp_path, "HEAD~1..HEAD~1").returncode == 0   # nothing added: nothing found


def test_the_locked_versions_are_read(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("numpy==2.2.6 \\\n    --hash=sha256:abc\nPyJWT==2.10.1 ; python_version >= '3.10'\n# comment\n")
    assert check_packages.pins(str(lock)) == {"numpy": "2.2.6", "pyjwt": "2.10.1"}
