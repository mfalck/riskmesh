"""
Writes requirements.lock: the exact packages (with checksums) that the Docker image installs.

    python tools/lock.py

Finds the versions for Linux and the Python version of the Dockerfile's base image with pip, which installs nothing,
and lists the checksum of every file of those versions on PyPI, so other processors work too. A package that
pyproject.toml gives by address (CoreMesh, from its GitHub release) keeps the address and checksum given there.
Run it to take in updates, and let CI build the image before the result is used.
"""

import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).parent.parent
EXTRAS = ("api", "sql", "neo4j", "postgres")  # as in the Dockerfile
PLATFORMS = ("manylinux_2_28_x86_64", "manylinux_2_27_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64")


def python_version() -> str:
    """The Python version of the Docker image (FROM python:3.12-slim... gives 3.12)."""
    m = re.search(r"^FROM python:(\d+\.\d+)", (ROOT / "Dockerfile").read_text(encoding="utf-8"), re.M)
    if not m:
        raise SystemExit("The Dockerfile does not start from a python:X.Y image")
    return m.group(1)


def main() -> None:
    version = python_version()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    wanted = list(project["project"]["dependencies"])
    for extra in EXTRAS:
        wanted += project["project"]["optional-dependencies"][extra]
    wanted += project["build-system"]["requires"]  # so the image is built without downloading more
    with tempfile.TemporaryDirectory() as folder:
        command = [sys.executable, "-m", "pip", "install", "--dry-run", "--quiet", "--ignore-installed",
                   "--report", str(Path(folder) / "report.json"),
                   "--target", str(Path(folder) / "target"), "--python-version", version, "--implementation", "cp", "--only-binary", ":all:"]
        for platform in PLATFORMS:
            command += ["--platform", platform]
        # pip judges "platform_system == ..." by the computer it runs on, so Linux-only packages are given here
        subprocess.run([*command, *wanted, "uvloop"], check=True)
        report = json.loads((Path(folder) / "report.json").read_text(encoding="utf-8"))

    lines = [f"# Made by tools/lock.py for the Docker image (Linux, Python {version}). Do not edit by hand."]
    packages = {re.sub(r"[-_.]+", "-", i["metadata"]["name"]).lower(): i["metadata"]["version"] for i in report["install"]}
    direct = {re.sub(r"[-_.]+", "-", i["metadata"]["name"]).lower(): i["download_info"]
              for i in report["install"] if i.get("is_direct")}
    for windows_only in ("colorama", "tzdata"):
        packages.pop(windows_only, None)
    for name, version in sorted(packages.items()):
        if name in direct:
            url, checksum = direct[name]["url"], direct[name]["archive_info"]["hashes"]["sha256"]
            if not any(f"{url}#sha256={checksum}" in w for w in wanted):
                raise SystemExit(f"{name}: give its address with #sha256= in pyproject.toml")
            lines.append(f"{name} @ {url} \\\n    --hash=sha256:{checksum}")
            continue
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
            files = json.load(response)["urls"]
        hashes = sorted({f["digests"]["sha256"] for f in files if not f["yanked"]})
        if not hashes:
            raise SystemExit(f"{name} {version} has been withdrawn from PyPI")
        lines.append(" \\\n    ".join([f"{name}=={version}", *(f"--hash=sha256:{h}" for h in hashes)]))
    (ROOT / "requirements.lock").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"requirements.lock: {len(packages)} packages")


if __name__ == "__main__":
    main()
