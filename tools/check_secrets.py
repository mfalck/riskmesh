"""
Looks for keys and tokens in the lines that commits add, so they are caught before they spread. Only
patterns that are almost never anything else: private keys, cloud and GitHub tokens, JWTs and
RiskMesh's own tokens. Never prints a value: only the kind, commit and file. Exits with 1 on a hit.

    python tools/check_secrets.py [REVISION RANGE]        (default: origin/main..HEAD)

A hit in a pushed commit must be treated as leaked: revoke the key, then remove it.
"""

import re
import subprocess
import sys

KINDS = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
    "GitHub token": r"\b(ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{40,}",
    "Google API key": r"\bAIza[0-9A-Za-z_\-]{35}\b",
    "Slack token": r"\bxox[abprs]-[A-Za-z0-9\-]{10,}",
    "Azure storage key": r"AccountKey=[A-Za-z0-9+/]{80,}={0,2}",
    "JWT": r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",
    "RiskMesh token": r"\brm_[A-Za-z0-9_\-]{43}\b",
    "API key (sk-)": r"\bsk-(ant-|proj-|live_)?[A-Za-z0-9_\-]{32,}",
}
SKIP = re.compile(r"(^|/)(requirements\.lock|package-lock\.json)$")


def main() -> int:
    revisions = sys.argv[1] if len(sys.argv) > 1 else "origin/main..HEAD"
    out = subprocess.run(["git", "log", "-p", "--no-color", "--format=@@C %h", "-U0", revisions],
                         capture_output=True, check=True).stdout.decode("utf-8", "replace")
    commit = path = ""
    hits = set()
    for line in out.splitlines():
        if line.startswith("@@C "):
            commit = line[4:]
        elif line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("+") and path and not SKIP.search(path):
            for kind, rx in KINDS.items():
                if re.search(rx, line):
                    hits.add((kind, commit, path))
    for kind, c, p in sorted(hits):
        print(f"{kind}: {p} (commit {c})")
    print(f"{out.count('@@C ')} commits checked ({revisions}), {len(hits)} possible secrets")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
