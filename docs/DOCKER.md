# Running RiskMesh in Docker

This guide goes from a computer without Docker to a running RiskMesh with
PostgreSQL, nightly backups, TLS in front and a first security scan. It is
written for a **test installation** on your own computer: to try RiskMesh, to
see how it behaves as a server, and to scan it. A production installation
needs more (a real server, a real certificate, single sign-on, monitoring,
encrypted copies of the backups); see [SECURITY.md](../SECURITY.md) and
*Running a server* in the [README](../README.md).

What you get from `docker-compose.yml`:

| Service | What it does |
| --- | --- |
| `db` | PostgreSQL 16, data in the Docker volume `pgdata` |
| `db-setup` | runs once on every start: gives the API its own database role without superuser rights |
| `db-protect` | the same script again, after the API has made its tables: takes the audit log out of the API's hands |
| `api` | the RiskMesh API on port 8000, login on, two worker processes |
| `backup` | a daily `pg_dump` into `./backups`, kept for 30 days |

The web app is a separate project and is not part of this setup. The API and
its command line work without it.

The audit log belongs to the database's superuser, and the API can only read it
and add to it. Two things need it given back for a moment: an upgrade that adds
a column to it (RiskMesh then stops and says so), and replacing all data with
`riskmesh restore --force`:

```
docker compose stop api
docker compose run --rm -e RISKMESH_PROTECT_AUDIT=false db-setup
# upgrade or restore, then protect it again:
docker compose run --rm db-setup
```

## Try it without installing anything

GitHub Codespaces runs the whole setup on a Linux machine you use from the
browser. A personal GitHub account has free hours every month; see
[GitHub's page](https://docs.github.com/en/billing/concepts/product-billing/github-codespaces).

1. On the repository's page: *Code*, *Codespaces*, *Create codespace on main*.
   It chooses random passwords, builds the image, starts RiskMesh with PostgreSQL
   and loads **invented example data**. This takes some minutes the first time.
2. Show the administrator's password in the terminal: `grep ADMIN .env`.
3. Open port 8000 from the *Ports* tab and add `/docs` to the address. Run
   `POST /api/auth/login` with the user `admin` and the password, copy the
   `token` from the answer, choose *Authorize* and paste it. Then every call on the
   page can be tried.
4. Or use the command line, which asks for the password:
   `docker compose exec api riskmesh --user admin decisions`.
5. Stop or delete the codespace when you are done, so it does not use your hours.

It is the API and the command line; the desktop application is not part of the
image. Use invented data only, and leave the port *private*: a public port is
open to everyone who has the address. If something fails, run
`bash .devcontainer/start.sh` again; it keeps what is there.

The rest of this guide is for your own computer.

## 1. Install Docker

### Windows 10 or 11

Docker on Windows runs Linux containers in WSL 2, a small Linux built into
Windows.

1. **Check that virtualization is on.** Open Task Manager, *Performance*,
   *CPU*: *Virtualization* must say *Enabled*. If it says *Disabled*, turn on
   Intel VT-x or AMD-V (SVM) in the computer's BIOS/UEFI settings.
2. **Install WSL 2.** Open PowerShell **as administrator** and run:

   ```powershell
   wsl --install
   ```

   Restart the computer when it asks. After the restart a window may ask for a
   Linux user name and password: choose any; it is only for that Linux.
   Check it with:

   ```powershell
   wsl --status
   ```

3. **Install Docker Desktop** from <https://www.docker.com/products/docker-desktop/>.
   Keep *Use WSL 2 instead of Hyper-V* ticked. Start Docker Desktop and wait
   until it says *Engine running*.

   Docker Desktop is free for personal use, education, non-commercial open
   source and small businesses (fewer than 250 employees and less than USD 10
   million a year in revenue); larger organizations need a paid subscription.
   Free alternatives that run the same images are
   [Rancher Desktop](https://rancherdesktop.io/) (choose the *dockerd (moby)*
   engine, then the commands below work unchanged) and
   [Podman Desktop](https://podman-desktop.io/) (use `podman compose` where
   this guide says `docker compose`).

4. **Check it**, in an ordinary PowerShell:

   ```powershell
   docker version
   docker compose version
   docker run --rm hello-world
   ```

   The last command prints *Hello from Docker!*.

### Linux

Install Docker Engine and the Compose plugin for your distribution as
<https://docs.docker.com/engine/install/> describes, then let your user run
Docker without `sudo` (log out and in again afterwards):

```bash
sudo usermod -aG docker "$USER"
```

The commands in this guide are the same on Linux; where a PowerShell command
is shown, a bash equivalent is given.

## 2. Get RiskMesh and choose passwords

```powershell
git clone https://github.com/mfalck/riskmesh.git
cd riskmesh
copy .env.example .env
```

`.env` holds the passwords. It is never committed (it is in `.gitignore`).
The two database passwords go into a connection URL, so use letters and
digits only. This makes three random passwords of 32 characters:

```powershell
1..3 | ForEach-Object { -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 32 | ForEach-Object { [char]$_ }) }
```

On Linux: `for i in 1 2 3; do openssl rand -hex 16; done`.

Open `.env` in an editor and put them in:

```ini
POSTGRES_PASSWORD=<first password>
RISKMESH_DB_PASSWORD=<second password>
RISKMESH_ADMIN_PASSWORD=<third password>
```

Leave the other values as they are for now: login on (`local`), the API only
reachable from this computer (`RISKMESH_BIND=127.0.0.1`).

## 3. Start it

```powershell
docker compose up -d --build
```

The first time this builds the image, which takes a few minutes. Then:

```powershell
docker compose ps
```

`db` and `api` should say *healthy* after half a minute, and `db-setup` should
have exited with code 0. Check the API:

```powershell
curl.exe http://localhost:8000/health
```

If something does not start, its log says why:

```powershell
docker compose logs api
docker compose logs db-setup
```

## 4. Log in and change the admin password

The admin user and password come from `.env`. They are only used while there
are no users, but the password stays in the container's environment, where
`docker inspect` shows it. Change it right away. The command asks for the new
password, at least 10 characters:

```powershell
docker compose exec api riskmesh --user admin users password admin
```

With login on, the command line signs in as well: it first asks for the password
of `--user` (here the one from `.env`), then for the new one. Scripts, which cannot
be asked, use an API token: `docker compose exec -e RISKMESH_TOKEN api riskmesh …`.

Log in through the API to check that it works. This returns a session token:

```powershell
$login = Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/auth/login `
  -ContentType application/json -Body (@{ username = "admin"; password = Read-Host "Password" } | ConvertTo-Json)
$headers = @{ Authorization = "Bearer $($login.token)" }
Invoke-RestMethod -Uri http://localhost:8000/api/auth/me -Headers $headers
```

Other users are made the same way, each with a role (`viewer`, `editor` or
`admin`):

```powershell
docker compose exec api riskmesh --user admin users create anna --role editor
```

## 5. Put TLS in front

Passwords and tokens must not cross a network without TLS. For a test on your
own computer, [Caddy](https://caddyserver.com/) can terminate TLS with a
certificate from its own local authority. Make two files next to
`docker-compose.yml`.

`Caddyfile`:

```
localhost {
	tls internal
	reverse_proxy api:8000
}
```

`docker-compose.tls.yml`:

```yaml
# TLS in front of the API with Caddy, for a test installation.
#   docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d
services:
  proxy:
    image: caddy:2
    restart: unless-stopped
    depends_on: [api]
    ports:
      - "127.0.0.1:8443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy_data:/data
  api:
    environment:
      # the proxy is the only other container on this network: trust its forwarded address
      FORWARDED_ALLOW_IPS: 172.28.0.0/24

networks:
  default:
    ipam:
      config:
        - subnet: 172.28.0.0/24

volumes:
  caddy_data:
```

Stop the setup from step 3 (the data is kept), so its network is made again
with the fixed address range, then start both files together:

```powershell
docker compose down
docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d
curl.exe -k https://localhost:8443/health
```

`-k` is needed because the certificate comes from Caddy's own authority, which
your computer does not trust. A browser shows a warning for the same reason.
On a real server, give Caddy the server's DNS name instead of `localhost` and
remove `tls internal`; it then gets a certificate from Let's Encrypt.
`FORWARDED_ALLOW_IPS` must only name your own proxy: whatever it trusts can say
which address a request comes from, and failed logins are counted per address.

## 6. A first security scan

[OWASP ZAP](https://www.zaproxy.org/) runs as a container and scans the API
for common web weaknesses. **Scan only your own installation.** A scan is a
first check, not a penetration test: it finds missing headers, error pages
that say too much and similar; it does not understand RiskMesh's roles or
data. See *Who is responsible for what* in [SECURITY.md](../SECURITY.md).

**A passive scan** of what the API answers without login:

```powershell
docker run --rm -v "${PWD}:/zap/wrk:rw" ghcr.io/zaproxy/zaproxy:stable `
  zap-baseline.py -t http://host.docker.internal:8000 -r zap-baseline.html
```

**An active scan of every endpoint**, logged in. ZAP needs the API's
description, which is off while login is on. Turn it on for the scan only:
make a folder `config` next to `docker-compose.yml` (the API reads
`config/riskmesh.toml` from it) and put this in `config/riskmesh.toml`:

```toml
[api]
docs = true
```

Restart the API and get a token as in step 4:

```powershell
docker compose restart api
```

Then scan with the token. The active scan sends many requests and **changes
data**: run it against a test installation, never against one with real data.

```powershell
docker run --rm -v "${PWD}:/zap/wrk:rw" -e ZAP_AUTH_HEADER_VALUE="Bearer $($login.token)" `
  ghcr.io/zaproxy/zaproxy:stable `
  zap-api-scan.py -t http://host.docker.internal:8000/openapi.json -f openapi -r zap-api.html
```

The reports `zap-baseline.html` and `zap-api.html` land in the current folder.
Afterwards, remove `docs = true` again and run `docker compose restart api`.

On Linux, add `--add-host=host.docker.internal:host-gateway` after
`docker run --rm`, use `"$PWD"` for the folder and `\` instead of the backtick
at the end of a line.

## 7. Everyday commands

| What | Command |
| --- | --- |
| stop, keep everything | `docker compose stop` |
| start again | `docker compose start` |
| see what runs | `docker compose ps` |
| follow the API's log | `docker compose logs -f api` |
| with TLS (step 5) | add `-f docker-compose.yml -f docker-compose.tls.yml` after `docker compose` |
| update to the newest version | `git pull`, then `docker compose up -d --build` |
| make a backup now | `docker compose run --rm backup once` |
| check that the newest backup can be restored | `docker compose run --rm backup check` |
| remove the containers, keep the data | `docker compose down` |

`docker compose down -v` also deletes the volume `pgdata`, which is the whole
database. Only use it to start over. The backups in `./backups` are kept, but
only the file's owner (root in the container) can read them.

## 8. When something goes wrong

| Symptom | Cause and fix |
| --- | --- |
| `wsl --install` prints help instead of installing | WSL is already there: run `wsl --update`, then `wsl --set-default-version 2` |
| Docker Desktop: *WSL 2 installation is incomplete* or *Virtualization support not detected* | Step 1 above: turn on virtualization in the BIOS/UEFI settings, run `wsl --install`, restart |
| `set POSTGRES_PASSWORD in .env` | `.env` is missing or a password is empty: step 2 |
| `db-setup` exits with an error | a database password has characters other than letters and digits; change it in `.env`. `POSTGRES_PASSWORD` is fixed when the database is first made: for an existing database it must stay the same (`RISKMESH_DB_PASSWORD` may change; `db-setup` sets it on every start) |
| port 8000 is already in use | set `RISKMESH_PORT=8001` (or another free port) in `.env` and run `docker compose up -d` |
| `curl.exe http://localhost:8000/health` gets no answer | `docker compose ps` and `docker compose logs api`; the API waits for `db-setup` |
| `riskmesh serve` refuses to listen | login is off (`RISKMESH_AUTH_MODE=none`) while the API listens beyond this computer; keep login on |
| the scan cannot reach `host.docker.internal` | on Linux, add `--add-host=host.docker.internal:host-gateway` (step 6) |
