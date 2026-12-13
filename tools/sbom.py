"""
Writes a software bill of materials (CycloneDX 1.6, JSON) for the Python packages that the Docker image
installs: exactly the versions in requirements.lock, with their checksums, and RiskMesh itself.

    python tools/sbom.py [requirements.lock] > riskmesh.cdx.json

Needs nothing outside the standard library and does not use the network. The image's operating-system
packages are listed by the release workflow's image SBOM.
"""

import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).parent.parent


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked(path: Path) -> list:
    """[(name, version, [sha256, ...])] from a pip lock file with --hash lines, in file order."""
    packages: list = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", line)
        if m:
            packages.append((canonical(m.group(1)), m.group(2), []))
        for digest in re.findall(r"--hash=sha256:([0-9a-f]{64})", line):
            if packages:
                packages[-1][2].append(digest)
    return packages


def component(name: str, version: str, hashes: list) -> dict:
    purl = f"pkg:pypi/{name}@{version}"
    entry = {"type": "library", "bom-ref": purl, "name": name, "version": version, "purl": purl}
    if hashes:
        # pip installs one of these files (a wheel for the platform, or the source): each is allowed
        entry["properties"] = [{"name": "riskmesh:lock:sha256", "value": h} for h in hashes]
    return entry


def sbom(lock: Path, project: Path = ROOT / "pyproject.toml", now: Optional[datetime] = None,
         serial: Optional[str] = None) -> dict:
    meta = tomllib.loads(project.read_text(encoding="utf-8"))["project"]
    me = f"pkg:pypi/{canonical(meta['name'])}@{meta['version']}"
    components = [component(*p) for p in locked(lock)]
    if not components:
        raise SystemExit(f"{lock} lists no packages")
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{serial or uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
            "tools": {"components": [{"type": "application", "name": "riskmesh tools/sbom.py"}]},
            "component": {"type": "application", "bom-ref": me, "name": meta["name"], "version": meta["version"],
                          "purl": me, "licenses": [{"license": {"id": meta["license"]}}]
                          if isinstance(meta.get("license"), str) else []},
            "properties": [{"name": "riskmesh:source", "value": lock.name}],
        },
        "components": components,
        "dependencies": [{"ref": me, "dependsOn": [c["bom-ref"] for c in components]}],
    }


def main(argv: list) -> int:
    lock = Path(argv[1]) if len(argv) > 1 else ROOT / "requirements.lock"
    json.dump(sbom(lock), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
