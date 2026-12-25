#!/usr/bin/env bash
# Starts RiskMesh for a trial, with invented example data. Runs each time the codespace starts, and can be
# run again at any time: it keeps the passwords, the settings and the data that are there.
set -euo pipefail
cd "$(dirname "$0")/.."

for _ in $(seq 60); do docker info >/dev/null 2>&1 && break; sleep 1; done
docker info >/dev/null || { echo "Docker is not running."; exit 1; }

if [ ! -e .env ]; then
  (umask 077; for name in POSTGRES_PASSWORD RISKMESH_DB_PASSWORD RISKMESH_ADMIN_PASSWORD; do
    echo "$name=$(openssl rand -hex 16)"
  done > .env)
fi
mkdir -p config
# the page where the API can be tried is off by default when there is a login
[ -e config/riskmesh.toml ] || printf '[api]\ndocs = true\n' > config/riskmesh.toml

docker compose up -d --wait --wait-timeout 300 db api

# Before the rest starts: db-protect then takes the audit log out of the API's hands, and example data can only
# be loaded while the API may still start an empty one.
# inside the container: it has Python, RiskMesh and the first administrator's password
docker compose exec -T api python - <<'PY'
import json
import os
import subprocess
import urllib.error
import urllib.request


def call(path, body=None, token=None):
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request("http://127.0.0.1:8000/api" + path, data, headers)
    with urllib.request.urlopen(request, timeout=60) as answer:
        return json.load(answer)


try:
    token = call("/auth/login", {"username": os.environ["RISKMESH_ADMIN_USER"],
                                 "password": os.environ["RISKMESH_ADMIN_PASSWORD"]})["token"]
except urllib.error.HTTPError as e:
    if e.code != 401:
        raise
    print("The administrator's password has been changed, so the example data is left as it is.")
else:
    if not call("/business-units", token=token):
        subprocess.run(["riskmesh", "demo"], check=True, env={**os.environ, "RISKMESH_TOKEN": token})
    call("/auth/logout", {}, token)
PY

# the audit log's protection and the nightly backup
docker compose up -d

cat <<'TEXT'

RiskMesh is running.
  Try the API:       the Ports tab, port 8000, and add /docs to the address
  Sign in:           user admin; the password is shown by: grep ADMIN .env
  The command line:  docker compose exec api riskmesh --user admin decisions
Use invented data only, and leave the port private.
TEXT
