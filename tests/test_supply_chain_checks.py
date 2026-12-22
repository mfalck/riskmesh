"""The checks CI runs on the supply chain (tools/check_secrets.py, tools/check_packages.py) find what they should."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import check_packages  # noqa: E402
import sbom  # noqa: E402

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


def test_a_package_locked_by_address_is_not_looked_up_on_pypi(tmp_path):
    lock = tmp_path / "requirements.lock"
    url = "https://example.org/v0.1.0/coremesh-0.1.0-py3-none-any.whl"
    lock.write_text(f"numpy==2.2.6 \\\n    --hash=sha256:{'a' * 64}\ncoremesh @ {url} \\\n    --hash=sha256:{'b' * 64}\n")
    assert check_packages.pins(str(lock)) == {"numpy": "2.2.6"}
    assert sbom.locked(str(lock)) == [("numpy", "2.2.6", ["a" * 64], None), ("coremesh", "0.1.0", ["b" * 64], url)]


def test_a_wheel_with_another_checksum_is_refused(tmp_path):
    wheel = tmp_path / "x-1-py3-none-any.whl"
    wheel.write_bytes(b"changed")
    with pytest.raises(SystemExit, match="checksum"):
        sbom.from_wheel(wheel.as_uri(), ["0" * 64])
