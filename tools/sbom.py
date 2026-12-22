"""
A software bill of materials (CycloneDX 1.5 JSON) for the locked packages, and a check of their licences.

Reads every package, version and hash in requirements.lock and asks PyPI for the licence of that exact
version (sends package names and versions only). A package locked by address (CoreMesh) is fetched from
there, checked against its checksum, and its licence read from the file itself. Writes the SBOM and prints one line per package.
Exits with 1 if a licence is unknown or not in ALLOWED, so CI fails until the licence is judged and
added (with a reason) or the package is replaced.

    python tools/sbom.py [requirements.lock] [sbom.cdx.json]
"""

import hashlib
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from email.parser import Parser

# Licences RiskMesh (Apache-2.0) may depend on. Weak copyleft (MPL, LGPL) is fine for a package that is
# used unchanged and installed separately; strong copyleft (GPL, AGPL) is not on the list.
ALLOWED = {
    "MIT", "MIT-CMU", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Apache-2.0", "PSF-2.0", "Python-2.0",
    "0BSD", "MIT-0", "CC0-1.0", "Unlicense", "MPL-2.0", "LGPL-3.0-only", "LGPL-3.0-or-later", "Zlib",
}
# Trove classifiers and free-text licence fields, mapped to SPDX ids
CLASSIFIERS = {
    "MIT License": "MIT", "BSD License": "BSD-3-Clause", "Apache Software License": "Apache-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0", "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
}
TEXT = {"mit": "MIT", "mit license": "MIT", "bsd": "BSD-3-Clause", "bsd-3-clause": "BSD-3-Clause", "bsd-2-clause": "BSD-2-Clause",
        "apache 2.0": "Apache-2.0", "apache-2.0": "Apache-2.0", "apache license 2.0": "Apache-2.0",
        "mpl-2.0": "MPL-2.0", "isc": "ISC", "psf": "PSF-2.0"}


def locked(path: str) -> list:
    """[(name, version, [sha256, ...], address or None)] in the order of the lock file."""
    found: list = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", line)
            if m:
                found.append((re.sub(r"[-_.]+", "-", m.group(1)).lower(), m.group(2), [], None))
            m = re.match(r"^([A-Za-z0-9._-]+) @ (https://\S+/[^/\s-]+-([^/\s-]+)-[^/\s]+\.whl)", line)
            if m:
                found.append((re.sub(r"[-_.]+", "-", m.group(1)).lower(), m.group(3), [], m.group(2)))
            for h in re.findall(r"--hash=sha256:([0-9a-f]{64})", line):
                found[-1][2].append(h)
    return found


def licence(info: dict) -> str:
    """The SPDX expression of a PyPI release, or "" if it cannot be told."""
    if info.get("license_expression"):
        return info["license_expression"].strip()
    text = (info.get("license") or "").strip()
    if text and "\n" not in text and len(text) < 60:
        return TEXT.get(text.lower(), text)
    ids = {CLASSIFIERS[c.split(" :: ")[-1]] for c in info.get("classifiers", [])
           if c.startswith("License :: OSI Approved :: ") and c.split(" :: ")[-1] in CLASSIFIERS}
    return " OR ".join(sorted(ids))


def allowed(expression: str) -> bool:
    """An OR expression is fine if one choice is; an AND expression if all are."""
    if not expression:
        return False
    return any(all(part.strip("() ") in ALLOWED for part in choice.split(" AND "))
               for choice in expression.split(" OR "))


def pypi(name: str, version: str) -> dict:
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return json.load(response)["info"]
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    return {}


def from_wheel(url: str, hashes: list) -> dict:
    """The licence a wheel states, as PyPI would give it; refused unless the file has the locked checksum."""
    with urllib.request.urlopen(url, timeout=30) as response:
        content = response.read()
    if hashlib.sha256(content).hexdigest() not in hashes:
        raise SystemExit(f"{url} does not have the checksum in the lock file")
    with zipfile.ZipFile(io.BytesIO(content)) as wheel:
        name = next(n for n in wheel.namelist() if n.endswith(".dist-info/METADATA"))
        meta = Parser().parsestr(wheel.read(name).decode("utf-8"))
    return {"license_expression": meta["License-Expression"], "license": meta["License"],
            "classifiers": meta.get_all("Classifier") or []}


def main(lock: str = "requirements.lock", out: str = "sbom.cdx.json") -> int:
    components, refused = [], []
    for name, version, hashes, url in locked(lock):
        spdx = licence(from_wheel(url, hashes) if url else pypi(name, version))
        ok = allowed(spdx)
        print(f"{'ok  ' if ok else 'NOT '} {name} {version}: {spdx or 'unknown licence'}")
        if not ok:
            refused.append(name)
        component = {"type": "library", "name": name, "version": version,
                     "purl": (f"pkg:generic/{name}@{version}?download_url={urllib.parse.quote(url, safe='')}" if url
                              else f"pkg:pypi/{name}@{version}"),
                     "hashes": [{"alg": "SHA-256", "content": h} for h in hashes]}
        if spdx:
            component["licenses"] = [{"expression": spdx}]
        components.append(component)
    sbom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "serialNumber": f"urn:uuid:{uuid.uuid4()}",
            "version": 1,
            "metadata": {"timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "component": {"type": "application", "name": "riskmesh",
                                       "licenses": [{"expression": "Apache-2.0"}]}},
            "components": components}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(sbom, f, indent=2)
    print(f"{len(components)} packages in {out}")
    if refused:
        print("Licence not allowed or unknown: " + ", ".join(refused) + ". Judge it and add it to ALLOWED "
              "with a reason, or replace the package.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
