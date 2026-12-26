# Security policy

## Supported versions

Security fixes are made on `main` and released as a new 1.x version. Only the
newest 1.x release is supported: update to it to get a fix.

| Version | Supported |
| --- | --- |
| newest 1.x | yes |
| `main` | yes (fixes land here first) |
| older 1.x | no, update to the newest |
| 0.x (before the first release) | no |

## Reporting a vulnerability

Please do not open a public issue, pull request or discussion about a
vulnerability.

Report it privately through GitHub instead: open the repository's **Security**
tab and choose **Report a vulnerability**. Only the maintainers can see the
report.

Please include:

- what an attacker can do, and what they need first (an account, a role, access
  to the network or the server)
- the commit or version, and how RiskMesh was set up (backend, login mode,
  Docker or not)
- the steps to reproduce it, preferably with a small script or request

Use invented data only. Never send real customer data, passwords or keys.

What to expect: RiskMesh is maintained by a small team, so these times are
goals, not promises. You should hear back within a week. We then confirm whether
it is a vulnerability, agree on a date for publishing it, and credit you in the
advisory unless you prefer not to be named. A fix comes with a test that fails
without it.

## Who is responsible for what

RiskMesh is open source under the Apache License 2.0 and comes "as is", without
warranty (sections 7 and 8 of the license). The project and the organization
that runs it share the work like this:

- **The project** fixes vulnerabilities that are reported (above), tests each
  fix, documents a safe setup (below) and says what its own review covered and
  did not (*Security review before version 1*).
- **The organization that runs RiskMesh** is responsible for its installation
  and the data in it: the servers, network, reverse proxy and TLS, single
  sign-on, accounts and roles, backups and encryption, monitoring, updates, and
  the legal duties that come with the data (for example GDPR article 32, NIS2
  or DORA). That includes having its own installation tested, with a
  penetration test, before it holds real customer data or can be reached from
  the internet. This document, the project's tests and its review do not
  replace that test, and they do not meet those duties for anyone who runs
  RiskMesh.

## A secure setup

RiskMesh is safe only when it is set up as the README describes:

- **Login is off by default** (`RISKMESH_AUTH_MODE=none`). That mode is for one
  person on their own machine. A shared server must use `local`, `oidc` or
  `local+oidc` (see *Users, roles and login*). `riskmesh serve` refuses to listen
  beyond this computer without login or an API key, unless
  `RISKMESH_ALLOW_OPEN=1` says a proxy in front does the login. Without login,
  the API answers only to `localhost` (against DNS rebinding) and refuses
  changes that browsers send from sites not in `cors_origins`. Nor can the
  audit log say who made a change: it records `[user] name` (or `anonymous`)
  for every change, whatever the client claims.
- **`cors_origins` lists exact origins.** `"*"` and anything that is not
  `http(s)://host[:port]` is refused when the settings are loaded.
- **Single sign-on trusts the configured issuer, over https.** The provider's
  metadata must name exactly that issuer and give only https addresses (plain
  http only for a provider on the same computer). Check the issuer you
  configure: it decides whose tokens are accepted.
- **Run it as described in *Running a server***: the API is only reachable from
  the same computer unless `RISKMESH_BIND` says otherwise. Put a
  TLS-terminating reverse proxy in front of it before it can be reached from
  the internet.
- **Use the database role the setup makes.** With `docker-compose.yml` the API
  logs in to PostgreSQL as `riskmesh_app`, which is not a superuser and can only
  read the audit log and add to it. With your own PostgreSQL, give RiskMesh a
  role of its own, never a superuser, and let another role own the database, the
  schema and the table `audit_entrys` (see `docker/db-setup.sh`).
- **Keep the packages up to date.** Versions are locked, so take in
  Dependabot's proposals and run `python tools/lock.py` regularly.
- **Name the audit trust outside the database.** With anchors on, set
  `[audit] trusted_keys` (the signing key's fingerprint) and `tsa_ca_file` (your
  time-stamp authority's CA). Without them, someone who can write the database
  can replace an anchor with one signed by a key or a time-stamp certificate of
  their own, and `verify` can only warn that it does not know who made it.
  New signing keys are hybrid (Ed25519 and ML-DSA-65, both must hold), so
  anchors hold against a future quantum computer too; if you have an older
  Ed25519 key, make a new one with `riskmesh audit keygen` and trust both
  fingerprints.
  Deleting or emptying an anchor is found from its `ANCHOR` entry in the
  chain; rewriting the whole chain is not, so keep a copy of the anchors
  (`riskmesh audit anchors --export`) somewhere the database writer cannot reach,
  and hold the log against it: `riskmesh audit verify --against`. A scheduled
  check must look at the exit code: 0 proven, 3 not proven, 2 failed.
  `tsa_url` must be https (plain http only for a TSA on the same computer).
- **Files only their owner can read.** The JSON data and its lock file, SQLite
  databases (also sandboxes), backups made with `riskmesh backup`, the audit
  signing key and `riskmesh.toml` from `riskmesh config init` are made readable
  only by the user who runs RiskMesh: mode 0600 on Linux and macOS, and on
  Windows an access list with that user and SYSTEM only, nothing inherited
  from the folder (outside your user folder, e.g. on `D:\`, Windows otherwise
  lets every signed-in user read and change new files). SQLite's temporary
  journal files and PostgreSQL dumps are not covered, so keep the data folder
  private too. If the file system has no permissions (e.g. FAT on a USB
  stick), RiskMesh logs a warning. `config init` never writes through a
  symbolic link or over an existing file without `--force`. Put secrets in
  environment variables, not in the file.
- **Protect the backups.** They contain password hashes and are not encrypted.
  Keep encrypted copies somewhere else, and check regularly that they can be
  restored. `restore` refuses a backup whose audit chain, data or analysis runs
  do not verify, but a backup is not signed: someone who can rewrite it and its
  whole chain can make one that verifies. A backup leaves out login sessions
  and API keys, and `restore` never restores them, also not from older backups:
  they are not compared with the audit trail, so a token added to an edited
  backup could not be told from a real one. After a restore, users log in again
  and create new API keys. Database dumps still contain token hashes.

## A customer's own access

An administrator can give a customer a token that fetches the report released to it (see *A customer that fetches
its own report* in the README).

- **Kept apart.** The token is a record of its own, not a user's API token. Nothing that signs users in looks at it, so
  it opens no other address, also not one added later. A test tries it on every route.
- **Only what was released.** The customer gets a stored copy that an administrator released, never figures calculated
  when it asks. So its requests also start no calculation.
- **It ends.** After at most 366 days, when it is revoked, or when the customer is deleted. Only its SHA-256 is stored, and
  `audit verify` finds one that was put in or changed outside RiskMesh.
- **What it does not protect against:** whoever has the token has the report. Send it in a safe way, and use a token for
  each recipient, so that one can be revoked alone. A copy that was fetched cannot be taken back. Requests are not
  limited in number here: do that in the proxy.

## Sandboxes

A sandbox (see *Sandboxes: temporary analyses* in the README and
[docs/SANDBOXES.md](docs/SANDBOXES.md)) is a temporary analysis of a workspace in
storage of its own. What it protects, and what it does not:

- **Separation.** A sandbox is a SQLite file of its own. Nothing written in it
  reaches the workspace's data, audit log, closed periods or reports. Results
  reach the workspace only when they are moved back (below).
- **File names.** The file is `<path>/<workspace>/<slug>.db`. RiskMesh makes the
  slug from the title (lower-case letters, digits and `-`), never from a path in
  a request. The path is always worked out from the workspace and the slug,
  never read from the register, which is data. A file is only opened if its
  mark names this workspace and this slug. Sandboxes are made, extended,
  archived and deleted in RiskMesh, not imported: an import that adds or
  changes them is refused, and a restored register opens only files at their
  own paths. The sandboxes folder may not hold any workspace's storage.
- **Access.** A request to `<workspace>~<slug>` logs in to the workspace, with
  its users, sessions, tokens and single sign-on, and the user's role there.
  There is no access list per sandbox: **everyone who can read a workspace can
  read all its sandboxes**, and every editor can change them. Use a workspace of
  its own for an analysis that only some people may see. Extending, archiving
  and deleting need the sandbox's owner or an administrator. Users, tokens,
  anchors and closed periods are not managed in a sandbox.
- **Moving results back** needs the editor role in the workspace. It is one
  change, recorded in the workspace's audit log with the sandbox as its source.
  It is refused if the workspace or the sandbox changed since the preview, so
  what is moved is what was shown.
- **The mark goes with the data.** Every report, workbook, CSV and file name
  from a sandbox says it is temporary. Its export is only imported into empty
  storage, where it stays a sandbox, so it cannot pass as the main analysis.
- **Without login** (`auth.mode = "none"`, the CLI and the desktop app) the owner
  check does not apply: whoever runs RiskMesh can manage every sandbox.

What it does not do:

- **The files are not encrypted**, and a copy of a workspace is a full copy of its
  risk data (not of its users or audit log). Protect the sandboxes folder like
  the workspace's own storage, and include it in the backups.
- **Deleting removes the file but does not wipe the disk**, and copies in backups
  remain. The register keeps only who deleted it, when, and the SHA-256 of its
  last export.
- **A sandbox's audit log is not signed or anchored**, so removing its newest
  entries is not detectable there. The move back is recorded in the workspace's
  own audit log, which is.
- **Nothing expires by itself.** After its expiry date a sandbox is read-only,
  not deleted. `max` (default 20 per workspace) limits how many there are, not
  how large: each copy of a workspace takes its size on disk again.

## Security review before version 1

Before version 1, the server, web app, desktop app, CLI and installation were
reviewed against a short threat model, in three rounds and against five
external reports. The review covered access (login, sessions, tokens, single
sign-on, roles on every API call, login limits), the separation of workspaces,
sandboxes and customer extracts, file and input handling (Excel, CSV, JSON,
reports, file names), integrity (the audit trail, anchors and signing keys,
closed periods, the raw archive, analysis runs, backup and restore), data
(database privileges, secrets, file permissions, logs), operation (safe
defaults, CORS, headers, Docker, the load one request can cause) and the
supply chain (locked packages, known vulnerabilities, licences, an SBOM, CI
permissions, secrets in the history). Each finding that was fixed has a test
that fails without the fix. The web app was also tested in a browser.

No critical or high findings are open. Accepted, with the reason:

- **Access is per workspace, not per customer.** RiskMesh is a tool for the
  provider's own risk staff: everyone with a role in a workspace can read all
  of its customers, suppliers, contracts and analyses. Customers do not log
  in. What leaves for a customer is an extract: the customer report and the
  customer workbook carry only that customer's own records and figures. Keep
  each customer whose data only some of your staff may see in a workspace of
  its own.
- **Data and backups are not encrypted by RiskMesh.** Use full-disk encryption
  and private folders; see [docs/ENCRYPTION.md](docs/ENCRYPTION.md) for the
  planned design.
- **Imported vulnerability rows and the closing job's status are not compared
  with the audit trail.** Vulnerabilities are rebuilt from the verified scan
  archive (`riskmesh vulns rebuild`); a forged job only delays closing.
- **Deleting a sandbox whose file cannot be removed** (e.g. open on Windows)
  reports `file_removed: false` instead of failing; the file stays where only
  those with access to the folder can read it.
- **Development-only packages** may have low findings that do not reach the
  built web app.

Not covered: real single sign-on providers, reverse proxies and TLS, browsers
other than Chromium, several servers behind a load balancer (login attempts
are counted per server), and SQLite journal files and database dumps, which do
not get the private file permissions.

The review was done by those who built RiskMesh, with AI. It does not replace
an independent review: whoever runs RiskMesh has a penetration test of their own
installation done before it holds real customer data or can be reached from the
internet (see *Who is responsible for what*). [docs/DOCKER.md](docs/DOCKER.md)
shows how to set up a test installation and run a first scan.
