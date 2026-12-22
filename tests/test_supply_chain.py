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
        assert re.fullmatch(r"[a-z0-9-]+==[0-9][0-9a-z.]*|coremesh @ https://github\.com/mfalck/coremesh/\S+\.whl",
                            first), entry[:100]
        assert hashes and all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", h) for h in hashes), entry[:100]
    assert next(e for e in entries if e.startswith("numpy==")).count("--hash") > 10  # every kind of computer


def test_coremesh_is_taken_from_its_release_and_never_by_name():
    """It is not on PyPI, where anyone could register the name: always the same address and checksum."""
    url = r"https://github\.com/mfalck/coremesh/releases/download/v[0-9.]+/coremesh-[0-9.]+-py3-none-any\.whl"
    given = re.findall(rf'^(?!\s*#).*?"?coremesh(?:\[[a-z,]+\])? @ ({url})#sha256=([0-9a-f]{{64}})',
                       read("pyproject.toml") + "\n" + read("requirements.txt"), flags=re.M)
    locked = re.findall(rf"^coremesh @ ({url}) \\\n    --hash=sha256:([0-9a-f]{{64}})$", read("requirements.lock"), flags=re.M)
    assert len(given) == 3 and len(locked) == 1 and set(given) == set(locked)
    assert not re.search(r"coremesh(\[[a-z,]+\])?\s*[<>=~!]", read("pyproject.toml") + read("requirements.txt"))


def test_the_lock_file_has_everything_the_image_needs():
    requirements = pytest.importorskip("packaging.requirements")
    tomllib = pytest.importorskip("tomllib")  # Python 3.11 and later
    locked = dict(re.findall(r"^([a-z0-9-]+)==([^ \\]+)", read("requirements.lock"), flags=re.M))
    direct = set(re.findall(r"^([a-z0-9-]+) @ https://", read("requirements.lock"), flags=re.M))
    project = tomllib.loads(read("pyproject.toml"))
    wanted = project["project"]["dependencies"] + project["build-system"]["requires"]
    for extra in EXTRAS:
        wanted += project["project"]["optional-dependencies"][extra]
    for text in wanted:
        r = requirements.Requirement(text)
        if r.marker is None or r.marker.evaluate({"python_version": "3.12", "sys_platform": "linux"}):
            name = re.sub(r"[-_.]+", "-", r.name).lower()
            fits = name in direct if r.url else name in locked and r.specifier.contains(locked[name])
            assert fits, f"{text}: run tools/lock.py"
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


def test_the_release_is_a_locked_draft_and_writes_only_its_release():
    release = read(".github/workflows/release.yml")
    actions = re.findall(r"uses: (\S+)", release)
    assert actions and all(re.search(r"@[0-9a-f]{40}$", a) for a in actions)
    assert "\npermissions:\n  contents: read\n" in release
    assert re.findall(r"^\s+(\w[\w-]*): write", release, flags=re.M) == ["contents"]
    assert "draft: true" in release and "pypi" not in release.lower().replace("pypi and", "")
    assert re.search(r'pip install "build==[0-9.]+"', release)


def test_the_weekly_run_checks_the_supply_chain_only():
    ci = read(".github/workflows/ci.yml")
    assert re.search(r"^  schedule:\n    - cron: ", ci, flags=re.M)
    jobs = dict(re.findall(r"^  ([\w-]+):\n((?:    .*\n|\n)*)", ci.split("\njobs:\n", 1)[1], flags=re.M))
    skipped = {name for name, body in jobs.items() if "if: github.event_name != 'schedule'" in body.split("\n", 1)[0]}
    assert skipped == {"test", "databases"} and {"supply-chain", "docker"} <= set(jobs)
    assert "anchore/scan-action@" in jobs["docker"] and "image: riskmesh:latest" in jobs["docker"]
