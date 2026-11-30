"""What is installed and run in the image and in CI is locked, and the lock file fits the project."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
EXTRAS = ("api", "sql", "neo4j", "postgres")


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_every_package_in_the_lock_file_has_a_version_and_checksums():
    entries = re.split(r"\n(?=\S)", read("requirements.lock").strip())[1:]  # the first is the comment
    assert len(entries) > 30
    for entry in entries:
        first, *hashes = entry.split(" \\\n    ")
        assert re.fullmatch(r"[a-z0-9-]+==[0-9][0-9a-z.]*", first), entry[:100]
        assert hashes and all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", h) for h in hashes), entry[:100]
    assert next(e for e in entries if e.startswith("numpy==")).count("--hash") > 10  # every kind of computer


def test_the_lock_file_has_everything_the_image_needs():
    requirements = pytest.importorskip("packaging.requirements")
    tomllib = pytest.importorskip("tomllib")  # Python 3.11 and later
    locked = dict(re.findall(r"^([a-z0-9-]+)==([^ \\]+)", read("requirements.lock"), flags=re.M))
    project = tomllib.loads(read("pyproject.toml"))
    wanted = project["project"]["dependencies"] + project["build-system"]["requires"]
    for extra in EXTRAS:
        wanted += project["project"]["optional-dependencies"][extra]
    for text in wanted:
        r = requirements.Requirement(text)
        if r.marker is None or r.marker.evaluate({"python_version": "3.12", "sys_platform": "linux"}):
            name = re.sub(r"[-_.]+", "-", r.name).lower()
            assert name in locked and r.specifier.contains(locked[name]), f"{text}: run tools/lock.py"
    dockerfile = read("Dockerfile")
    assert "--require-hashes -r requirements.lock" in dockerfile and "--no-deps --no-build-isolation" in dockerfile


def test_images_and_actions_are_locked_and_ci_can_only_read():
    for name in ("Dockerfile", "docker-compose.yml", ".github/workflows/ci.yml"):
        text = read(name)
        images = re.findall(r"^FROM (\S+)|^\s+image: (?!riskmesh:)(\S+)", text, flags=re.M)
        assert images and all(re.search(r"@sha256:[0-9a-f]{64}$", a or b) for a, b in images), name
    ci = read(".github/workflows/ci.yml")
    actions = re.findall(r"uses: (\S+)", ci)
    assert actions and all(re.search(r"@[0-9a-f]{40}$", a) for a in actions)
    assert "\npermissions:\n  contents: read\n" in ci and ci.count("permissions:") == 1


def test_the_api_is_only_open_to_this_computer_by_default():
    assert '"${RISKMESH_BIND:-127.0.0.1}:${RISKMESH_PORT:-8000}:8000"' in read("docker-compose.yml")
