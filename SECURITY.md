# Security policy

## Supported versions

RiskMesh has not been released yet (version 0.9.0). Until version 1, only the
newest commit on `main` gets security fixes. When versions are released, this
table will say which of them are supported.

| Version | Supported |
| --- | --- |
| `main` | yes |
| anything older | no |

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

## A secure setup

RiskMesh is safe only when it is set up as the README describes:

- **Login is off by default** (`RISKMESH_AUTH_MODE=none`). That mode is for one
  person on their own machine. A shared server must use `local`, `oidc` or
  `local+oidc` (see *Users, roles and login*).
- **Run it as described in *Running a server***: the API is only reachable from
  the same computer unless `RISKMESH_BIND` says otherwise. Put a
  TLS-terminating reverse proxy in front of it before it can be reached from
  the internet.
- **Use the database role the setup makes.** With `docker-compose.yml` the API
  logs in to PostgreSQL as `riskmesh_app`, which is not a superuser. With your own
  PostgreSQL, give RiskMesh a role of its own that owns its database and nothing
  more, never a superuser.
- **Keep the packages up to date.** Versions are locked, so take in
  Dependabot's proposals and run `python tools/lock.py` regularly.
- **Protect the backups.** They contain password hashes and are not encrypted.
  Keep encrypted copies somewhere else, and check regularly that they can be
  restored.

RiskMesh has had no independent security review or penetration test yet. Have
one done before it holds real customer data or can be reached from the
internet.
