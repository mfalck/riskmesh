"""
Known vulnerabilities in the locked packages: looks up every version in requirements.lock in the OSV
database (https://osv.dev). Sends package names and versions only. Exits with 1 if any has a known
vulnerability, so CI fails until the package is updated (python tools/lock.py) or the finding is
judged and listed in IGNORED with a reason. A package locked by address (CoreMesh) is not on PyPI, so it is
not looked up; its own repository checks its dependencies, and here they are locked and checked like the rest.

    python tools/check_packages.py [requirements.lock]
"""

import json
import re
import sys
import time
import urllib.request

# OSV ids judged not to affect RiskMesh: {"id": "why"}. Keep it short, and look again when the package is updated.
IGNORED: dict = {}


def pins(path: str) -> dict:
    found = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", line)
            if m:
                found[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
    return found


def query(packages: dict) -> list:
    body = json.dumps({"queries": [{"package": {"name": k, "ecosystem": "PyPI"}, "version": v}
                                   for k, v in packages.items()]}).encode()
    for attempt in range(3):
        try:
            req = urllib.request.Request("https://api.osv.dev/v1/querybatch", body,
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)["results"]
        except OSError:
            if attempt == 2:
                raise
            time.sleep(10)
    return []


def main() -> int:
    packages = pins(sys.argv[1] if len(sys.argv) > 1 else "requirements.lock")
    if not packages:
        print("No locked packages found")
        return 1
    bad = 0
    for (name, version), result in zip(packages.items(), query(packages)):
        ids = [v["id"] for v in result.get("vulns") or [] if v["id"] not in IGNORED]
        if ids:
            bad += 1
            print(f"{name} {version}: {', '.join(ids)}")
    print(f"{len(packages)} locked packages checked, {bad} with known vulnerabilities")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
