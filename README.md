# RiskMesh

Open source enterprise risk management with quantitative risk analysis.
Risks are described by how often they happen and what each event costs; the
model computes the distribution of annual losses and reports expected annual
loss, P90, VaR/TVaR 99 per risk, per business unit (rolled up through the
hierarchy) and in total.

## One of three programs

RiskMesh works on its own, with everything described below. It can also run
beside two other programs, so that it concentrates on the risks:

| Program | Answers | Owns |
|---|---|---|
| **RiskMesh** | What can it cost us, and what is worth doing? | risks, estimates, scenarios, a control's effect on a risk, its cost and lifetime, the calculations, appetite, insurance, KRIs, incidents |
| [ContractMesh](https://github.com/mfalck/contractmesh) | What have we agreed to do, and do we? | contracts, requirements, compliance, gaps, activities, and suppliers, services and customers |
| [AssuranceMesh](https://github.com/mfalck/assurancemesh) | Do the controls work? | controls, their implementations, tests, assessments, findings and assurance reports |

They share a library, [CoreMesh](https://github.com/mfalck/coremesh), and
nothing else: each has its own database, and they call each other's APIs.
**Without `[integration]` in the configuration nothing changes**, and RiskMesh
owns all of it. With it, `riskmesh sync` brings in a copy of what the others
own, and RiskMesh refuses to change that copy: new suppliers, controls, tests,
findings and assurance reports are then recorded there. This also stops the
import of findings lists and assurance reports in RiskMesh: AssuranceMesh reads
them from Excel and PDF instead, and `riskmesh sync` brings them here.

How to set the three up is in
[CoreMesh's guide](https://github.com/mfalck/coremesh/blob/main/docs/running-together.md),
and what RiskMesh keeps as its own under
[Third parties](#third-parties-suppliers-services-and-customers).

## Architecture: three tiers

```
presentation/   REST API (FastAPI) for integrations, reporting tools and web front ends
                CLI for local use
gui/            Desktop application (PySide6/Qt), runs the services in-process
      │  calls
services/       RiskService: all business rules, validation, cascades,
                import/export, simulation   (+ domain/: models, risk_model)
      │  calls
storage/        Repository interface
                ├── JsonRepository   one JSON file (default)
                ├── SqlRepository    SQLAlchemy: SQLite, PostgreSQL, ...
                └── Neo4jRepository  nodes + relationships
```

Each tier only knows the one below it. The service layer contains every rule,
so all backends behave identically, and the same tests run against all of them.
Data can be moved between backends with `export` / `import` (IDs are kept).

**Clients.** The desktop application is the primary client: new features are
built for it, the CLI and the API. The REST API stays for integrations and for
reporting tools such as Power BI. The web app
([riskmesh-web](https://github.com/mfalck/riskmesh-web)) is parked: it still
works against the API, and the pages it has are described below, but it does
not get the new features for now. Because every calculation, note and warning
comes from the service layer, it can be taken up again without rewriting the
logic.

## Getting started

On Windows, the desktop application can be installed without git or the command
line below: see [docs/INSTALL_WINDOWS.md](docs/INSTALL_WINDOWS.md).

```powershell
py -m pip install -e ".[all]"       # or: -r requirements.txt
py -m riskmesh config init          # writes a commented riskmesh.toml in this folder
py -m riskmesh demo                 # example organisation with 7 risks (demo data)
py -m riskmesh gui                  # desktop application
py -m riskmesh tree
py -m riskmesh risks
py -m riskmesh simulate --compare   # inherent vs. residual (after controls)
py -m riskmesh serve                # API on http://127.0.0.1:8000/docs
py -m pytest                        # tests
```

### Demo data

The example data is invented from start to finish: no real companies, people,
domains or vulnerabilities at a named organisation. Load it with
`py -m riskmesh demo --dataset NAME`, or *File > Load example data* in the
desktop app. There are three sizes of the same demo company:

- `demo` (default): the company as it is today - 7 risks, its suppliers,
  customers, controls, insurance, a scan, findings and KRIs. Quick; the tests use it.
- `demo-history`: the company over 2-3 years. Sales and Marketing is split in
  two, IT and Software Development merge into Technology, customers and
  suppliers come along, controls are rolled out, and there are incidents, near
  misses, control tests, quarterly vulnerability scans, audit and pentest
  findings, and monthly KRI readings with trends. The last two whole years and
  the last four whole quarters are closed with the released closing method as
  they ended, so each period has the figures of the data as it was then (about
  a minute to load). There are problems to find: the IT risk tolerance is
  exceeded, a pentest finding is long overdue, one hosting provider is behind
  most services, and an incident is running.
- `demo-large`: a group of 8 divisions, 49 units and 500 risks, with controls,
  drivers, correlations, incidents and findings, for measuring performance. No
  periods are closed.

The dates are relative to the day the data is loaded (the history starts on 1
January two years before), so it never goes out of date; otherwise it is the
same every time. Demo data:

- **is marked wherever it goes.** The mark is part of the data, so exports and
  backups keep it. The desktop app shows a banner and *DEMO DATA* in the title
  bar, the web app a banner on every page and on the login page, the CLI a line
  on stderr (so output for other programs is unchanged), and reports say it
  too: the customer assurance report (in its fingerprinted content), the Excel
  workbooks (on *Read me*), the period CSV (a `demo_data` column) and the names
  of downloaded files (`DEMO-...`). `GET /api/demo` tells clients.
- **is only loaded where nothing real can be lost:** in a workspace without
  data, or one that already holds demo data. Give it a workspace of its own:

  ```toml
  [workspaces.demo]
  title = "Demo"
  json_path = "demo.json"
  ```

  and load it with `py -m riskmesh -w demo demo --dataset demo-history`.
- **has a guided tour:** the steps are worked out from the data, so they name
  the unit, risk, finding or supplier that shows each point. *Guided tour* in
  the web app's banner opens it beside the pages, *Help > Guided tour* in the
  desktop app, `py -m riskmesh tour` in a terminal, `GET /api/demo/tour`.

### Other example organisations

Two further synthetic organisations, with fixed dates, are marked and loaded
the same way:

- `wayland-yatani`: a space conglomerate with a traditional structure - a parent
  company, group functions and five subsidiaries with their departments (25
  units, 42 risks, 30 controls), incl. risks with events and consequences, an
  estimate of today (`estimates_after_controls`), safety and reputation scales.
- `omin`: a matrix organisation - legal entities across business areas,
  geographies, functions and programmes (business areas and programmes place
  accountability, with gaps and a risk owned twice on purpose; 26 units, 42
  risks, 35 controls). Software development is outsourced to a vendor that uses
  a cloud provider; the health plans run in a hosting provider's own data centre
  with the cloud provider and a messaging company as sub-processors of personal
  data, so the GDPR chain and the DORA extracts have something to show. Its
  risks name their scenarios, with invented scenario and overlap reference
  data, so some risks may count twice (and one scenario id is unknown).

Export one with `py -m riskmesh export` or `py -m riskmesh excel export` to get
it as a JSON file or a workbook.

## Configuration file and backend

Settings live in `riskmesh.toml`; `riskmesh config init` writes a commented
template (`--user-dir` puts it in `%APPDATA%\RiskMesh` / `~/.config/riskmesh`).
It never replaces an existing file without `--force`, and never writes through
a symbolic link. The file is written whole or not at all, readable only by you
(mode 600) on Linux and macOS. On Windows it gets the permissions of its folder:
your user folder is private, a shared folder may not be.
It is looked up in this order: `--config FILE`, `RISKMESH_CONFIG`, the current
folder, your user config folder. `riskmesh config show` prints what is in effect.

```toml
[storage]
backend = "sql"                     # json | sql | neo4j | memory
sql_url = "sqlite:///riskmesh.db"   # relative paths are relative to this file

[storage.neo4j]
password_env = "RISKMESH_NEO4J_PASSWORD"   # secrets via environment variables

[api]
port = 8000
cors_origins = ["http://localhost:8080"]

[analysis]
engine = "analytic"                 # or monte_carlo (n_trials, seed)
interactive = "exact"               # pages one clicks through: exact (fast) or full
reports = "full"                    # customer reports: full (simulates dependence) or exact
prepare = true                      # the API calculates the full figures in the background

[scoring]
likelihood_bands = [0.05, 0.20, 0.50, 0.80]
impact_bands = [50000, 250000, 1000000, 5000000]

[user]
name = "Martin"                     # name in the audit log for GUI/CLI changes
```

Environment variables override the file (PowerShell: `$env:NAME = "value"`):

| Variable | Meaning | Default |
|---|---|---|
| `RISKMESH_BACKEND` | `json`, `sql`, `neo4j` or `memory` | `json` |
| `RISKMESH_JSON_PATH` | data file for the JSON backend | `riskmesh_data.json` |
| `RISKMESH_SQL_URL` | SQLAlchemy URL, e.g. `postgresql+psycopg://user:pw@host/db` | `sqlite:///riskmesh.db` |
| `RISKMESH_NEO4J_URI` / `_USER` / `_PASSWORD` / `_DATABASE` | Neo4j connection | `neo4j://localhost:7687`, `neo4j` |
| `RISKMESH_API_KEY` | shared key for the API when `auth.mode = "none"` (header `X-API-Key`) | off |
| `RISKMESH_AUTH_MODE` | `none`, `local`, `oidc` or `local+oidc` | `none` |
| `RISKMESH_ADMIN_USER` / `_PASSWORD` | create the first admin when the API starts and there are no users | |
| `RISKMESH_CORS_ORIGINS` | comma-separated origins allowed to call the API, e.g. `https://app.example.com` (no `*`, no path) | none |
| `RISKMESH_ALLOWED_HOSTS` | without login: comma-separated host names besides `localhost` the API answers to (e.g. behind a proxy) | none |
| `RISKMESH_WORKSPACE` | which workspace the CLI and desktop app open | `default` |

Credentials live only in the environment of the server, never in code or in
the browser.

### Workspaces: independent analyses

A consultant with several engagements, or a group with companies that must not
see each other's data, keeps each analysis in its own **workspace**. A
workspace is a storage location of its own: a JSON file, a SQL database or a
Neo4j database. There is no shared database with a workspace column, so one
workspace's data, users, API tokens, audit log and run register can never leak
into another.

```toml
[storage]                      # the workspace "default"
title = "Our own organisation"
backend = "json"
json_path = "own.json"

[workspaces.acme]
title = "ACME A/S - NIS2 2026"
json_path = "acme.json"

[workspaces.bank]
title = "Bank - DORA"
backend = "sql"
sql_url = "postgresql+psycopg://riskmesh@db/bank"
sso = false                    # no single sign-on into this one
```

- **Checks.** Two workspaces may not point at the same file or database; the
  configuration is refused if they do.
- **CLI.** `riskmesh workspaces` lists the workspaces and where each is
  stored. `riskmesh -w acme simulate` works in one of them.
- **Desktop app.** *File → Switch workspace…* opens another workspace.
- **API and web app.** The header `X-Workspace: acme` (or `?workspace=acme`)
  picks the workspace for a request; the web app has a workspace picker on the
  login page and in the sidebar. Without the header the API uses the default
  workspace.
- **Access.** Each workspace has its own users, so access is granted per
  workspace: a login or API token only works in the workspace it was issued
  in. Create a workspace's first admin with `riskmesh -w acme users
  create-admin <name>`.
- **Single sign-on.** It works per workspace. A workspace can turn it off
  (`sso = false`) or use its own `role_map` and `default_role`, for example
  only an Entra ID group for that engagement.
- **Listing.** The login page lists the workspace titles. Set
  `[workspaces] list = false` to hide them; users then follow a link such as
  `https://riskmesh.example.com/login?workspace=acme`.

### Sandboxes: temporary analyses

A sandbox is an analysis that does not affect the overall risk picture: a
project, an acquisition target, a proposed change or a workshop's what-if. It
is a workspace of its own, made while RiskMesh runs, so nothing in it can touch
the main analysis: not its data, closed periods, appetite, KRIs or audit trail.
See [docs/SANDBOXES.md](docs/SANDBOXES.md) for the design.

```
riskmesh sandbox create "Q3 acquisition" --copy --expires 2027-03-31
riskmesh sandbox create "What if IT moves" --unit IT     # IT, the units below it, their risks and what they refer to
riskmesh -w default~q3-acquisition risks                  # work in it
riskmesh sandbox list
riskmesh sandbox extend q3-acquisition 2027-06-30
riskmesh sandbox promote q3-acquisition "Ransomware attack" "Target company"   # preview; add --apply to move
riskmesh sandbox archive q3-acquisition                   # read-only for good, data kept
riskmesh sandbox delete q3-acquisition --yes              # data gone, fingerprint kept
```

- **Where.** Each sandbox is a SQLite file in `<path>/<workspace>/` (needs
  `riskmesh[sql]`), whatever the workspace's own backend. The register of a
  workspace's sandboxes is in the workspace itself, so making, extending,
  archiving and deleting one are in its audit trail. File names are made by
  RiskMesh, never from a title.

  ```toml
  [sandboxes]
  path = "sandboxes"   # a folder of its own, relative to the configuration file
  max = 20             # active and archived sandboxes per workspace
  # enabled = false
  ```

- **Address.** `<workspace>~<sandbox>`, e.g. `-w acme~q3-acquisition` or the
  header `X-Workspace: acme~q3-acquisition`.
- **Start.** Empty, a copy of the whole workspace (`--copy`), or of chosen
  units (`--unit`, repeatable). Users, the audit log, closed periods, runs,
  anchors, the raw archive and the organisation's history are never copied.
  A copy remembers the fingerprint of each original, for moving results back
  later.
- **Access.** A sandbox has the users of its workspace, with their role there:
  log in to the workspace and use the sandbox's address. Its owner or an
  administrator extends, archives or deletes it. Users and API tokens are
  managed in the workspace.
- **Not in a sandbox.** Closing periods, anchors, example data and sandboxes of
  its own.
- **Marked everywhere.** "TEMPORARY - not part of the overall risk picture"
  is the first line of the customer assurance report (and part of what its
  fingerprint covers), the workbooks and the DORA extract, a column of the
  period facts CSV, and the desktop app's banner and title. Downloaded files
  are named `SANDBOX-<slug>-...`. Every CLI command in a sandbox says so on
  stderr, and `GET /api/sandbox` gives the notice for clients to show.
- **Expiry.** After its expiry date (default: in 90 days) a sandbox is
  read-only until it is extended; reading, reports and analyses still work.
  Nothing is deleted automatically. Deleting keeps the record, with who, when
  and the SHA-256 of its last full export.
- **The mark goes with the data.** A sandbox's export is only imported into
  empty storage, where it stays a sandbox: never into a workspace with data,
  which would otherwise become one.
- **Moving results back.** Choose risks, controls or anything else in the
  sandbox. A preview says, for each, whether it is **new** (made in the
  sandbox), an **update** (copied, and its original is unchanged since),
  **unchanged**, or a **conflict** (its original was changed or deleted in the
  workspace since it was copied). What they refer to must exist in the
  workspace, be moved too, or be mapped to one there (`--map SANDBOX=MAIN`);
  otherwise it is listed as missing. Nothing moves while there are conflicts or
  missing references; a conflict can be moved as new instead (`--as-new`). The
  move is one change of the workspace, recorded with `source =
  sandbox:<workspace>~<slug>` and the fingerprint of the sandbox's export, and
  it is refused if either side changed since the preview. The sandbox records
  what it moved, also when it has expired.
- **Desktop app and web app.** In the desktop app the *Sandboxes* page makes
  them (empty, a copy, or chosen organisations), opens one in a window of its
  own, extends, archives and deletes them, and *Move results here* ticks what to
  move, checks it and moves it. In the (parked) web app, Administration > Sandboxes
  makes, opens, extends, archives and deletes them, and the picker under the
  workspace switches between the main analysis and its sandboxes. In a sandbox a
  blue bar on every page says what it is, with "Move results back" (the
  preview, then the move) and "Back to the main analysis". A sandbox opened in
  the desktop app (or with `riskmesh -w <workspace>~<slug> gui`) shows the same
  bar and " - SANDBOX" in its title.
- **API.** `GET/POST /api/sandboxes`, `GET/PATCH/DELETE /api/sandboxes/{slug}`,
  `POST /api/sandboxes/{slug}/archive`, `POST /api/sandboxes/{slug}/promote/preview`,
  `POST /api/sandboxes/{slug}/promote` (with the preview's `preview_hash`),
  `GET /api/sandbox`.

## Desktop application

**New to RiskMesh?** [docs/QUICK_GUIDE.md](docs/QUICK_GUIDE.md) walks through the
desktop application in ten minutes with the demo company.
In Danish: [docs/QUICK_GUIDE.da.md](docs/QUICK_GUIDE.da.md) and
[docs/CYBER_GUIDE.da.md](docs/CYBER_GUIDE.da.md).
For IT and cyber security as a routine (threats, ATT&CK coverage, findings,
incidents and KRIs), see [docs/CYBER_GUIDE.md](docs/CYBER_GUIDE.md). To share real data
for help or an example, make it anonymous first: [docs/ANONYMISE.md](docs/ANONYMISE.md).
Your own control frameworks (ISO 27001:2022 or 2013, CIS, GDPR, internal) and how your
controls cover them: [docs/FRAMEWORKS.md](docs/FRAMEWORKS.md).

**What each role looks at first.** *Show as* on the *Overview* page gives the
view for management, the risk manager (a to-do list for the register) or one
risk owner; see [docs/ROLE_DASHBOARD.md](docs/ROLE_DASHBOARD.md).

**In Danish.** The desktop application speaks English or Danish: `[ui] language
= "da"` in the configuration for everyone, or *Help > Language…* for one person
on one computer (from the next start). The texts come from
`riskmesh/gui/locale/da.json`; names and other data are never translated, and
neither are stored values, the API, the audit log or exported files. Tests
open every page and dialog with the demo data in Danish, choose and calculate on
the pages with text panels, and fail on a text without a translation. Messages
that only some data bring out can still be in English.

`riskmesh gui` (or `riskmesh-gui`, or `py -m riskmesh.gui --config FILE`) opens
a desktop window that works directly on the configured backend - no server
needed. Pages: overview, organisation tree (with each unit's assets), objectives, risks (with a live
preview of the derived scores while you edit), the quantitative views below,
controls (with their tests and the failure rate they give), incidents with their
reporting deadlines, the register of risk events
(incidents with their loss, near misses and audit findings), findings (from audits,
ISAE 3402 reports, penetration tests and supplier reviews, with overdue ones marked
and a findings list imported from CSV or Excel), data and calibration
(observed events and benchmarks, and the fitted loss tail), the sensitivity and
uncertainty of the inputs (a tornado of the estimates the total depends on most,
and the figures as ranges), reference data
(checked before it is stored, with its versions and what changed), third parties,
threats (actors, threats with their ATT&CK techniques, weaknesses, and the
ATT&CK coverage with gaps first and the Navigator export), drivers, KRIs (value against the thresholds, a 12-month trend, readings of the
ones measured by hand, and the driver level a KRI suggests, applied after a
question), scenarios, appetite, analysis with run history and loss exceedance chart,
decisions, reports, forecast checks (the backtest and the transitions between
heat-map levels), sandboxes, the audit log with integrity check, and users (for
administrators: roles, passwords, sessions and API tokens). Changes are recorded
with source `gui`, your configured name and an optional reason. The menu starts with
the eleven pages most need; *Show all pages* at its bottom shows the others, in
six groups with submenus, one group open at a time. The field at its top finds a
page by its name (Ctrl+K), and *Go to* in the menu bar has every page. File menu:
import/export JSON, load example data (the demo or one of the example
organisations), open another configuration file.

The quantitative views, drawn from the analytic engine (no simulation needed):

- **Risks by unit** (under *Status*): click down through the organisation. Each
  unit has the risks of every unit below it: the expected loss a year before and
  after controls, its share of the whole, the loss exceeded one year in ten and one
  in a hundred, and whether it is above its limit. Expected losses add up from level
  to level; the bad years do not, so they are worked out for each unit's risks
  together. The controls are counted by how they stand - works, works partly, not
  shown to work, does not work - by AssuranceMesh's conclusion where there is one,
  else by the latest test. There is no average score, because it would hide the
  control that does not work. With more than 40 risks the bad years wait for a click
- **Risk profile** (under the risk list, and under the heat map): the inputs of a
  risk or one of its events as in a spreadsheet - events a year, and the loss of
  one event as minimum, median and downside (P90), a lognormal shifted to the
  minimum (`lognorm_min_p50_p90`) - beside its loss curve: the cumulative
  distribution of the annual loss with the density of one event's loss, the
  chances of 0, 1, 2 ... events, and the expected annual loss, VaR and CVaR at
  10%. Changing an input recalculates at once (a what-if); *Save* writes it.
- **Heat map**: each risk by mean loss per event and events a year on log
  scales, over a green-to-red background, with the lines of equal expected annual
  loss and an optional appetite line. Organisations can be shown as points of
  their own; click a risk to see its profile, an organisation to go into it.
  The *tail* variant puts each risk's contribution to the portfolio's CVaR (at
  90, 95 or 99%) against events a year instead, so a rare, severe risk stands
  out even when its expected loss is small. It is exact, as if the risks were
  independent; *With dependence* takes drivers that vary into account, still
  exactly, and correlations by simulating 50,000 years, with a bar for each
  point's 90% interval (see "Fast while browsing, full for reports").
- **Aggregation**: a treemap of the expected annual loss by organisation (click
  to go down), risk type or risk, and the curve of the sum with a lognormal and a
  gamma of the same mean and variance (correlations and drivers are left out).
- **Non-monetary**: the scales of consequences that are not money, what each
  level is worth avoiding, and the expected amounts by risk.
- **Owners**: for each structure (line, and each accountable matrix dimension)
  how many risks have one owner, none, or more than one; select a structure to
  list the gaps, and double-click a risk to name its owner. Below, the risks
  that may count twice (from their scenarios and the scenario overlap
  reference data).
- The risk dialog edits the **events** under a risk and their consequences (each
  in all the events or in a share of them, e.g. a data leak in 30% of the
  ransomware attacks), its
  **owner in each accountable structure** (or none, to take it from its place
  there) and its **consequences that are not money** (scale, level, share of
  events); the
  control dialog the events a control acts on and how much of it is **in place
  today**, showing its effect today against fully in place.

The (parked) web app has the heat map (with its tail variant and a risk's
profile), the aggregation and the owners page too. The API behind them:
`GET /api/heatmap?tail_level=99`, `GET /api/risks/{id}/curves`, `GET /api/curves`,
`GET /api/accountability` and `GET /api/scenario-overlap`.

Requires `pip install "riskmesh[gui]"` (PySide6). The desktop app now covers
what the web app does, apart from single sign-on (desktop users sign in with a
RiskMesh password) and splitting or merging units (use the CLI).

## Describing a risk

```json
{
  "name": "Ransomware attack",
  "business_unit_id": "...",
  "frequency": {"type": "poisson", "rate": 0.15},
  "impact": {"dist": "lognorm_p10_p90", "p10": 200000, "p90": 5000000},
  "residual_frequency": {"type": "poisson", "rate": 0.05}
}
```

* **frequency** (events per year): `poisson` (`rate`) or `bernoulli` (`p`, at most one event).
* **impact** (loss per event): `lognorm_p10_p90` (low/high estimate, 80% interval),
  `lognorm_min_p50_p90` (minimum, median and P90), `lognorm_percentiles` (any two
  percentiles, see below), `pert` / `triangular` (`min`, `mode`, `max`), `uniform`, `fixed`, or any
  common continuous `scipy.stats` distribution with a finite mean via `{"dist": "gamma", "params": {...}}`
  (the allowed names are in `SCIPY_DISTRIBUTIONS` in `riskmesh/domain/risk_model.py`).
* **residual_*** (optional): the same after controls. Simulations use them by
  default; `--inherent` / `"residual": false` ignores them.

Risks are treated as independent of each other.

**The loss of one event from P50 and P80.** Experts often find a typical loss
(P50) and a bad one (P80) easier to give than a minimum and a maximum.
`{"dist": "lognorm_percentiles", "min": 0, "p_low": 50, "low": 40000, "p_high": 80,
"high": 90000}` is the lognormal through those two points, shifted to start at
`min` (no event costs less). Any two percentiles can be used (`p_low` < `p_high`,
in percent). Two points fix the curve, so the tail above them is an assumption
of the lognormal, not something the estimate says: here P99 is 376,000 and the
mean 64,000, and with P80 at 200,000 instead, P99 becomes 3.4 million. The
desktop and web forms therefore draw the curve with its mean and P99 as soon as
the two points are entered, and `POST /api/impact/preview` gives the same for
any loss estimate. In the Excel workbook the model is *lognormal from
percentiles*. A P50 or P80 of a **whole year's** loss is a different thing: it
says neither how often events happen nor what one costs, so it is never used as
the loss of one event.

### Events under a risk

A risk is the record that is owned and reported. Some need several kinds of
events to describe them, e.g. "Compromised access" through phishing, a stolen
laptop or an insider, each with its own frequency and loss. Give them as
`events` instead of one frequency and impact:

```json
{
  "name": "Compromised access",
  "business_unit_id": "...",
  "events": [
    {"name": "Phishing", "frequency": {"type": "poisson", "rate": 2},
     "impact": {"dist": "lognorm_p10_p90", "p10": 5000, "p90": 50000},
     "residual_frequency": {"type": "poisson", "rate": 0.5}},
    {"name": "Insider", "frequency": {"type": "poisson", "rate": 0.05},
     "impact": {"dist": "fixed", "value": 1000000}}
  ]
}
```

- The events are independent of each other. The risk's own `frequency` and
  `impact` are derived from them: the rates are added, and the loss of an
  event is a mixture of the events' losses, each weighted by its share of the
  events. With Poisson rates this is exactly the sum of the events simulated
  one by one. With an uncertain rate (`negbin`) the sum has the same mean and
  variance. An event that can happen at most once a year (`bernoulli`) is not
  combined: give a rate instead.
- Everything that works on a risk works on the sum of its events: both
  engines, controls, drivers, scenarios, scores and the tail split.
- Implementing a control on the risk changes every event's figures after
  controls in the same way. The risk's own estimates cannot be changed while
  it has events (they would be lost): change the events, or remove them, and
  the risk keeps the figures as its own.
- Events are for risks with estimates entered directly, not for those
  assessed with a method. In Excel they are the column *Events (JSON)*, and
  `riskmesh risks` lists each event under its risk with its expected loss.

**Several consequences per event.** One event can cause several losses at
once, e.g. recovery costs, lost revenue and a fine. Give them as
`consequences` instead of `impact`:

```json
{"name": "Data breach", "frequency": {"type": "poisson", "rate": 0.5},
 "consequences": [
   {"name": "Recovery", "impact": {"dist": "lognorm_p10_p90", "p10": 20000, "p90": 200000}},
   {"name": "Lost revenue", "impact": {"dist": "pert", "min": 0, "mode": 50000, "max": 500000}},
   {"name": "Fine", "impact": {"dist": "fixed", "value": 100000}}]}
```

They happen together, so they are added per event (a `sum` loss), never
treated as separate events: the expected loss is the same, but the bad years
are worse. Both engines calculate it exactly.

**Controls on some events.** A control can name the events it acts on
(`event_ids`, ids or names of its risks' events); a risk none of whose events
it names gets the effect on all of them. Several controls on the same events
combine as 1 - (1 - a)(1 - b), so they never remove more than all of it (unless
they [share a weakness](#shared-weaknesses-controls-that-fail-together)). A
control that does not always work (`failure_rate`) has its effect scaled by
the share of the time it works. A control that is partly in place
(`in_place`, e.g. 0.5 for a roll-out half done) is partly in today's
estimates already: its value, and implementing it, count only the rest, so the
value of completing it is shown.

**Estimates of today.** Experts usually know a risk as it is today. With
`"estimates_after_controls": true` the events' estimates are today's figures
(after the implemented controls), and the figures before controls are derived
from them and the controls' effects on each event, each time the risk is
saved, so the two cannot contradict each other. Implementing another control
lowers today's figures and leaves those before controls as they were. To change
an event's consequences on such a risk, leave out its `residual_impact`.

### Uncertain rates, P50/P80 and NIS2 significance

- **Frequency with an uncertain rate.** `{"type": "negbin", "rate": 2, "rate_p90": 4}` means "typically 2 events a year, up to 4". It is a Poisson whose rate is itself uncertain (gamma), a negative binomial. The shape is worked out from the two figures, and the expected loss is the same as with a plain rate of 2, but more years have many events, so the tail is heavier. Both engines support it exactly. In Excel, fill *Events per year, high (P90)* next to *Events per year*. Calibration can keep the remaining uncertainty after the data (`uncertain: true`).
- **P50 and P80 as headlines.** Reports include P50, P80, P90, P95 and P99. The web app leads with the expected loss, the typical year (P50) and one year in five (P80), which are the robust figures. P90, P99 and TVaR sit in a tail panel, because the far tail rests on the least certain estimates.
- **ISO 27005 on Poisson.** Since method version 2 a likelihood level is a Poisson rate with the same chance of at least one event a year, so repeats are possible. `frequency_model: "bernoulli"` keeps "at most once", and assessments made with version 1 keep it automatically.
- **NIS2 significant incidents.** Significance is about one incident, not a year, so it is not a percentile. `[nis2] significant_loss` (default 3,750,000, about EUR 500,000 in DKK) and optionally `significant_outage_hours` set the threshold. `GET /api/significance` (and `riskmesh significance`) gives, per risk, the share of its incidents above the threshold, the expected significant incidents per year, the chance of at least one, and the total ("about once in 66 years"). Check which thresholds apply to you: NIS2 art. 23(3), and for some digital providers Implementing Regulation (EU) 2024/2690.

### Assessment methods: ISO 27005, FAIR or your own

A risk can also be assessed in the terms of a method instead of with
distributions: `"method": "iso27005"` or `"fair"` plus `method_inputs`. The
method plugin translates the inputs into the common model (frequency and loss
per event, inherent and after controls). Every engine, analysis and report then
works unchanged, and the inputs and the method's version are kept, so the
assessment can be read back in its own terms.

- **ISO/IEC 27005** - likelihood and consequence 1-5 (and after controls).
  They are translated with the scoring scale: the frequency is the middle of the
  likelihood band and the loss a lognormal range over the consequence band, so
  the derived 1-5 scores are exactly the levels that were rated and the 5x5
  heat map shows them. Qualitative risks also count in totals and appetite as
  indicative figures, which is useful as a consistency check next to
  quantified risks.
- **FAIR** - threat event frequency and vulnerability (three-point
  estimates), loss event frequency = TEF x vulnerability, loss = primary loss
  + P(secondary) x secondary loss. The TEF and the vulnerability are unknown
  but taken as constant within a year and independent of each other, so the
  number of events is a Poisson with an uncertain rate: a negative binomial
  with the exact mean and variance of TEF x vulnerability. Each event has the
  primary loss and, with its probability, also the secondary loss, each with
  its own PERT (`primary_secondary`). Both engines calculate this, and the
  tests compare them with an independent FAIR simulation. Residual:
  vulnerability and/or TEF (and primary loss) after controls.

**FAIR version 3: a tail beyond the maximum.** A loss per event is by default
a lognormal fitted to all three points: it starts at the minimum, peaks at the
most likely value and has the maximum as its 95th percentile, so one loss in
twenty is above the maximum (cyber losses have long tails). Its mean stays
below the maximum. A range so wide that the tail would outweigh it (a maximum
tens of thousands of times the most likely value) is refused; without a most
likely value strictly inside the range there is no tail to fit, and the PERT is
used. `loss_tail: "pert"` keeps the bounded PERT, as does an assessment with a
PERT shape. An assessment keeps the version it was made with when its inputs
are corrected (only version 1, whose figures were wrong, moves on); updating
the method is a separate, logged step, and the model card counts the
assessments by method version.

**FAIR version 2.** Version 1 combined the two losses into one PERT. With a
secondary loss, that often made the expected loss too high: by 21% in one test
case, and 8 times in another with a rare but large secondary loss. It also
replaced the uncertain frequency by its average, which made the tail too low
(P99 26% too low in a third case). Assessments made with version 1 **keep their
figures until you update them**, also when they are edited otherwise, exported
or imported. Changing the method's inputs makes a new assessment, which uses
version 2. The web app's *Risks* page, `riskmesh methods` and `GET
/api/outdated-assessments` list the affected risks with today's and the
updated figures (the risk's own loss, before drivers and outages). Update them
one at a time there, with `riskmesh methods --update "<risk>"` or with `POST
/api/risks/{id}/update-method`. The figures before and after go into the audit
log. Closed periods and stored runs keep what was reported. Decisions based on
version 1 figures should be looked at again.

```json
{"name": "Ransomware", "business_unit_id": "...", "method": "fair",
 "method_inputs": {"tef": {"min": 2, "mode": 6, "max": 20},
                   "vulnerability": {"min": 0.01, "mode": 0.03, "max": 0.1},
                   "primary_loss": {"min": 100000, "mode": 500000, "max": 3000000},
                   "residual_vulnerability": 0.01}}
```

`GET /api/methods` lists the methods and their input fields, so a client can
build the form without knowing the method; `riskmesh methods` does the same on
the command line. A new method is a class with the `RiskMethod` interface
(`riskmesh/domain/methods.py`), registered with `methods.register(...)` or
shipped in another package through the entry point group `riskmesh.methods`.
No change to the core is needed. In the Excel workbook the Risks sheet has
*Method*, *Method inputs (JSON)* and *Control adjustments (JSON)*.

**Changes to a risk with a method.** The method derives the frequency and the
loss from its inputs each time the risk is stored, so:

- **Implementing a control** adds its effect as an adjustment on top of the
  method's figures after controls. There is one per control, each with its
  name, factors and date. The web app shows them in the risk form, where they
  can be removed but not changed.
- **A new assessment** (changed inputs, or another method) needs a decision
  when the risk has adjustments, because it may already take the controls into
  account. Send `method_adjustments` with those that still apply on top of it,
  or `{}` for none. A merge import that changes the assessment but keeps the
  adjustments is refused; `replace=true` takes the file as it is. Updating to
  a new version of the method keeps them.
- **Other changes to the estimates** are refused with an explanation instead
  of being lost. That includes applying a calibration, which still shows what
  the data suggests. Change the inputs, or change the method to `quantitative`,
  which keeps the figures and makes them editable. The web and desktop forms
  show a method's estimates without letting you edit them.
- A control's effect on the loss is also refused, for every kind of risk, when
  the loss distribution cannot be scaled. It used to be ignored.

**Effects lost before this version.** Implementing a control on such a risk
used to mark it as implemented while its effect was lost, so the risk after
controls could be too high. The audit log shows exactly where: the effect was
built in, but no estimate changed. The web app's *Risks* page, `riskmesh
lost-effects` and `GET /api/lost-control-effects` list the controls that are
still implemented, linked to the risk and have an effect. Decide each one:
add the control's current effect (`--add "<control>" "<risk>"`), or record
that the assessment already includes it (`--included`). Nothing changes until
then, and closed periods and stored runs keep what was reported. Lost
calibrations and edits made in a form are not listed. Nor is data that was
imported without its audit log: check those risks by hand.

### Your own assessment sheet into the register

Most organisations already have their risks in a workbook of their own. RiskMesh
reads it as it is ([docs/SHEET_IMPORT.md](docs/SHEET_IMPORT.md)): it finds the
header row and the columns (English and Danish headers, or columns chosen by
hand and saved under a name), and shows what each row would do before anything
is stored - new, updated, unchanged, a draft to assess first, or not imported
and why, with unknown departments and owners and possible duplicates.

- **Likelihood and consequence 1-5** become ISO 27005 assessments on the
  scoring scale, only once you have seen the scale and confirmed it. Each such
  risk is marked as converted from a score until it is assessed in RiskMesh.
- **Min, likely and max** for the events per year and the loss of one event
  become FAIR assessments.
- **A combined score or a colour** ("12", "red") is never converted, because it
  does not say what the likelihood and the consequence were. Such rows are kept
  as drafts to assess (`riskmesh sheet drafts`).
- Departments are matched by number first, then name; a new version of the
  sheet updates the same risks (by its ID, or the same name in the same
  department) and keeps what the sheet does not contain. The file goes into the
  raw archive with its SHA-256, and each risk says which file, sheet and row it
  came from (`sheet_source`).

```bash
riskmesh sheet preview register.xlsx                  # nothing is stored
riskmesh sheet import register.xlsx --confirm-scale --mapping "Our register" --source "Annual review 2026"
riskmesh sheet template hr.xlsx --unit HR             # a sheet to send out and import again
```

The sheet to send out has a guide with the scale in words, the department's
risks with their IDs, drop-down lists for department and owner, and levels
limited to 1-5. The desktop application has *Import sheet…*, *Sheet to send
out…* and *Drafts* on the *Risks* page; the API has `/api/sheet-import`.

### A local FAIR analysis from a sheet

Many assessments start as a spreadsheet: for each scenario, experts give the
lowest, most likely and highest number of events per year and loss of one
event. `riskmesh assess` analyses such a sheet as it is, without touching the
main analysis:

```powershell
py -m riskmesh assess workshop.xlsx                       # -> workshop-analysis.xlsx/.json/.toml
py -m riskmesh assess workshop.xlsx --sheet "Input" --level 99 --out result.xlsx
py -m riskmesh assess sheet.xlsx --column freq_min="Hyppighed min" --column impact_max="Tab max"
py -m riskmesh --config workshop-analysis.toml tail        # keep working on it
```

- **Reading.** It finds the header row (in the first 30 rows) by its column
  names: an ID or name, and min, likely and max for the events per year
  (`Occ.`, `Frequency`, `LEF` or `TEF`) and for the loss (`Impact`, `Loss` or
  `Primary loss`). Domain, description, applicability, confidence and
  assumptions are used when they are there. Other names are given with
  `--column FIELD=HEADER`. Without `--sheet`, the sheet with the most risks is
  used, so an example on an instructions sheet is not taken by mistake.
- **Checks.** A row that cannot be used is refused with its number and the
  reason (a missing or negative figure, min <= likely <= max not holding, a
  confidence outside 1-5, an ID used twice), and nothing is analysed until all
  are fixed. Rows marked as not applicable, and rows with no events or no loss,
  are left out and listed.
- **FAIR.** Each row becomes a FAIR assessment. The events per year are the loss
  event frequency, and the vulnerability is 1. Sheets with columns for the
  vulnerability, or for a secondary loss and its probability, use them. The
  FAIR method makes PERTs, and simulates the uncertain rate as a Gamma with its
  exact mean and variance (a negative binomial), which has no upper bound.
- **Confidence as PERT shape.** The PERTs have the classic shape (4) unless
  `--shapes` sets one for each confidence from 1 to 5. `--shapes 2,3,4,5,6`
  makes a low confidence a flatter PERT, with more weight towards min and max,
  and a high confidence a peakier one around the most likely value. The shapes
  used are in the result.
- **Its own workspace.** The risks are stored in a JSON file next to the
  result, with a `.toml` that opens it, so drivers, correlations and the other
  analyses can be added there. Each risk records its file, sheet and row, and
  the result has the SHA-256 of the sheet, the seed and the number of years.
  Nothing is overwritten without `--replace`.
- **Result.** On screen and as a workbook: the expected annual loss, P50, P90,
  P95, P99 and TVaR of the whole, and for each risk its expected loss,
  percentiles and share of the tail (TVaR 95 by default, split over the risks
  as under *Tail contributions*), with sums per domain. The rows left out are
  listed with their reason.

### Two calculation engines

*How the model works from estimate to total, with its assumptions and
limitations, is explained in [docs/MODEL.md](docs/MODEL.md).*

Both engines use the same model of a year. A risk has a number of events a
year (Poisson for a rate, or Bernoulli for a probability: then at most one
event a year), and each event has a loss of its own, drawn from the risk's
loss distribution; the year's loss is the sum. This is a compound model: it
is not "probability times impact" with one loss for the year. A risk with
0.5 events a year and a median loss of 1M has years with two or three events,
each with its own loss. The expected annual loss is the mean number of events
times the mean loss per event, so a formula gives it. Percentiles and TVaR
need the whole distribution, and that is what the engines are for.

| | `analytic` (default) | `monte_carlo` |
|---|---|---|
| Method | Compound distribution via FFT (`riskmesh/domain/compound.py`) | Simulation of many years |
| Precision | Mean and std are exact; every percentile is within 0.5% (see below), or the calculation stops with an error | Sampling noise, shrinks with `n_trials` |
| Repeatability | Always identical | Identical with the same `seed` |
| Speed (demo) | Under 1 s; 5-10 s for a report on 200 risks, faster when repeated | ~2 s for 1 million years |
| Limits | Independent risks only (reports a warning when correlations are set) | Applies correlations between risks |

On the demo data, without correlations and the drivers' year-to-year variation
(which only Monte Carlo applies), both agree within 0.1% for mean, P50, P80 and
P90, and within the sampling noise (about 0.3%) for P99 and TVaR 99, compared
with 4 million simulated years. The drivers' variation moves P50 and P90 of
the demo by about 1%. Choose with `"engine"` in
`POST /api/simulations`, `engine=` on `/api/simulations/compare`, or
`riskmesh simulate --engine monte_carlo`.

**How precise a simulation is.** A Monte Carlo report has
`total_std_errors`: the standard error of each total figure (mean, each
percentile, TVaR 99), how far it may be from the figure an endless simulation
would give. The mean's is the standard deviation divided by the square root of
the number of years; the percentiles' and TVaR's come from batch means (the
years are split into 20 groups and the figure is worked out in each). The CLI,
the desktop Analysis page and the web app show the 90% interval (± 1.645
standard errors). With 50,000 years on the Omin example, P90 is within about
1%, P99 within 4% and TVaR 99 within 6-7%. It covers the simulation alone, not
how uncertain the inputs are. A figure gets `null` when a group would hold
fewer than five years beyond it.

**Stratified draws.** Much of a simulation's noise is luck in its draws:
10,000 years of a 1-in-50 risk have 200 events give or take 14, and its
largest losses can happen to be unusually large. So each group of years takes
each of its n equal slices of probability once, in random order, for the
number of events in a year, each event's loss and each driver's shock (Latin
hypercube sampling). Each draw is still distributed exactly right, and risks,
drivers and groups stay independent, so the figures are the same on average;
they just vary less. In tests P90 varied about half as much and P99 between
two-thirds and less than half as much: as precise as 2-5 times as many years,
at little extra cost. Where the inverse distribution is not cheap (the
events of a driven risk, which differ per year, or losses with outage
consequences or of a non-standard distribution) the draws are as before. With
stratified draws a group's own percentile varies less than the percentile of
all the years, so the batch means alone would understate the error; the
standard error is then the larger of that and a linearised one (the spread of
the share of each group's years at or below the percentile, over the density
there), which was on the safe side or close in tests. The mean's standard
error stays the plain one, which is then on the safe side. Closing a period
does not stratify, so its figures are unchanged. A Monte Carlo run records
`sampling: "stratified-1"`: the same seed now gives other figures, and stored
runs made before are not reused.

**Accuracy of the analytic engine.** A percentile is within 0.5% of the exact
amount. Where the curve is so flat that the amount is not well-defined, the
probability of exceeding it is within 1% of the right one instead (1.00%
could be 0.99%). With gains as well as losses, the 0.5% is of the amount plus
the standard deviation. Small and very large losses can be mixed freely: the
engine uses a series of grids, each ten times finer than the one before. Each
result is calculated twice with different steps while it is made, and the mean
and the variance of the grids are compared with the exact ones. If they do not
agree, finer grids are used. If that is not enough, the calculation stops and
says which risk or sum it was; use Monte Carlo for that analysis. Closing a
period or anything else that needs the figure then stops too, and nothing is
stored. This happens for losses that can also be extreme gains
and, except for fixed losses, from a few hundred million events a year. `std`
is `null` when the standard deviation is infinite. `grid_step` is now the step
around P99, and `max` is the loss exceeded once in a million years.

The checks are estimates, not a mathematical proof. `tests/test_compound.py`
compares the engine with exact solutions and with simulation.

**Figures from before `analytic-3`.** Earlier versions used one grid for each
risk or sum. Losses that were small compared with its step were rounded to 0,
or up. Expected losses in risk lists and closed periods come from a formula
and were right, except for risks with outage consequences: with very uncertain
durations they were too low (0.4% for a P10-P90 of 0.5-48 hours, 4% for
0.1-100 hours). The 1-5 impact score of such a risk could also be wrong,
because the median loss of one event could be rounded to 0 or up (by 21% in
one test) when the ordinary loss was very uncertain. The mean in reports,
percentiles, TVaR, and what is based on them (appetite, objectives, control
values, customer reports) could be wrong. It affected more than very frequent events: 200 ordinary lognormal
risks together had a mean 10% too low and P50 13% too low, a FAIR-like risk
with a rare secondary loss had P90 15% too low, and small losses next to one
very large one gave P50-P99 of 0, or up to 15% too high. New analyses are
always recalculated. Closed periods and stored runs keep what was reported:
`riskmesh period accuracy` lists the closed figures that show signs of the
error, and the periods with outage consequences, whose expected losses and
scores cannot be checked this way. It changes nothing, and no signs is not a
guarantee. Do not reopen a period to correct it: reopening sets the frozen
figures aside as an earlier version, and closing again uses today's data. Keep what was reported, note what
is wrong with it, and look again at decisions based on affected figures.

### Fast while browsing, full for reports

The analytic engine adds risks up exactly, but as if they were independent.
Drivers that vary from year to year, and correlations that are not too strong
or too tangled, can be included exactly too, at some cost (see *Drivers that
vary, without simulation*); otherwise only Monte Carlo includes them. So there
are two modes, set in `[analysis]`:

| | `exact` | `full` |
|---|---|---|
| What | The analytic engine; the dependence is left out, and a note says what | The analytic engine with the drivers' variation and the correlations where it can include them; otherwise Monte Carlo. Independent risks: the analytic engine |
| Speed (Omin, 42 risks) | About 2-3 s for a full report | About 4-5 s with the drivers' variation; Monte Carlo seconds, more with many years |

`interactive` (default `exact`) is for the pages one clicks through: the
tail heat map, the appetite check and the objectives. Each of them has *With
dependence* to include it there and then, and the desktop menu
*Calculation* and the web app's sidebar switch it for all pages
(this session or this browser). `reports` (default `full`) is for the
customer assurance report, which says how its figures were calculated. With
independent risks both modes give the same exact figures. The Analysis page
and `riskmesh simulate` use the engine chosen there (`engine`). Closing a
period is a calculation of its own (see below), with both engines.

`GET /api/analysis/calculation` gives both modes, what makes the risks
depend on each other (`dependence`, null when nothing does) and how a full
calculation is done here (`full`: engine, `vary_drivers`, note);
`/api/objectives/overview?full=true` does one.

**Ready before you ask.** A heavy figure is remembered once calculated: the
same tail split, report or simulation asked for again (another page, the
same page again, a customer report after browsing) comes back at once
(`riskmesh/services/memo.py`). It is remembered under a fingerprint of what
was asked, exactly the data it reads and the engines' versions, so changed
data simply gives a new calculation and a remembered figure is always the one
the calculation would give now. Monte Carlo without a seed is never
remembered. The API server also prepares the full figures in the background:
a few seconds after the last change in a workspace, and when the web app is
opened (`POST /api/analysis/prepare`), it calculates the heat map's tail
split, the objectives' and the appetite's figures with dependence, and the
whole portfolio's figures of the customer reports. A page that asks while
that runs waits for it instead of starting again. One background thread for
all workspaces, so requests keep theirs; nothing is stored or audited.
Only when something makes the risks depend on each other (otherwise the full
figures are the quick exact ones). `[analysis] prepare = false` switches it
off; `/api/analysis/calculation` says whether it is on (`prepare`).

### Drivers that vary, without simulation

A driver that varies from year to year has one shock a year, the same for all
the risks it drives (see *Drivers*). Given that shock the risks are
independent: each one's frequency and loss per event are just scaled. So the
analytic engine can include the variation without simulating
(`riskmesh/domain/conditional.py`). It calculates the risks at a few shock
levels (Gauss-Hermite quadrature: 6 to 32 levels per driver, far into the
tail) and weighs the results together. Drivers that drive a risk together are
integrated together, with fewer levels each. Groups that do not share a risk
are independent of each other and are added up as usual. Each group gets the
fewest levels that integrate its expected loss given the shock, and that
loss's square and cube, within 0.01% of the exact values (closed forms, as
the shocks are normal). If no number of levels up to 300 combinations does,
for example with four drivers on one risk, the calculation says so and Monte
Carlo is used.

A driver that varies the loss per event needs more than that. A narrow loss
(a fixed amount, say) times the multiplier at a few levels is a staircase, and
its percentiles fall on the steps: P99 came out 15% too low in a reference case.
So each level stands for its share of the shocks, and where a risk's loss is
scaled, that share is split into sub-levels of equal probability. The frequency
is still taken at the level, and the loss multiplier is its exact mean over the
sub-level; each risk's mean stays exact. How fine the split is follows from the
risk itself: the step is halved until the risk's percentiles (P50 to P99.9)
no longer move by more than 0.5%. A wide loss needs a few sub-levels, a fixed
amount hundreds; a driver that only varies the frequency needs none
(`conditional-3`).

It agrees with a million simulated years within their sampling error. That
holds for P50 to TVaR 99 and for each risk's tail contribution, also with
strong drivers (a 1-in-10 year three times the estimate) and two drivers on
one risk. There is no sampling noise, and the same data always gives the same
figures. It costs: a full report on Omin takes about 4-5 s instead of 2-3 s.
`POST /api/simulations` and `/api/simulations/compare` take `vary_drivers`
(analytic only), a run made with it is a run of its own, and
`report.drivers.variation_applied` says it. Closing a period still uses the
drivers' levels only, as before. In the tail split, `engine=auto` uses it
whenever it can.

**Correlations.** Monte Carlo gives correlated risks' bad years together by
the order of normal scores with the given correlations (a Gaussian copula, see
*Correlation* below). The analytic engine does the same without simulating:
the correlations are written as a few common factors (1 for a pair, at most
3), and given the factors each risk's annual loss is its own distribution
with its rank moved, so the risks are independent again. The factors are
integrated over like the drivers' shocks, and drivers inside that, for each
level of the factors. Each risk alone keeps its exact annual loss. The number
of levels is the fewest with which each risk's chance of its worst 10%, 1% and
0.1% comes out within 1%, and two risks' chance of being there together
within 2% (exact bivariate normal). A pair with a coefficient of 0.6 needs 12
levels, one of 0.5 with drivers 8. A tangle of strong correlations, such as
the demo's chain of four risks (three factors of 12 levels), needs more than
300 levels and goes to Monte Carlo, with a note. It agrees with a million
simulated years within their sampling error, for the total and the tail
contributions; where a risk's driver is in its extreme years the exact figure
is slightly higher, because there Monte Carlo can only apply the correlation
among the few years of a stratum (see *Correlation*). With one pair in the
demo, a full report takes about 2-3 s. `report.correlation` then has
`applied: true` and the factors used.

### Reference cases with known answers

`tests/test_known_answers.py` holds small portfolios whose figures follow
from formulas written out in the test, independently of the engines. Each
is entered through the service as a user would, and the analytic engine,
Monte Carlo and the closing method (`closing-3`) must all give the formula's
answer: the analytic engine to its stated accuracy, Monte Carlo within its
sampling error, and closing exactly where losses are whole amounts, otherwise
within its 99.9% interval. They run in CI with the other tests (about 15 s).

| Case | Known answer |
|---|---|
| Poisson, negative binomial and Bernoulli events with a fixed loss | every percentile, mean, standard deviation and TVaR from the count distribution |
| A rare event with a lognormal loss | P90 = 0, P99 = the loss's P80, TVaR from the lognormal's partial mean |
| Three controls, one that fails a quarter of the time | frequency x 0.5 x (1 - 0.4 x 0.75), loss x 0.8; the figures before controls unchanged |
| A driver's level | Poisson(1) at level 2 is Poisson(2) |
| A driver that varies the frequency | a mixed Poisson: its variance, and the chance of no event by numerical integration |
| A driver that varies the loss | P99 from the lognormal multiplier |
| Two correlated rare events (0 and 0.6) | the chance of both from the bivariate normal; P95, P99 and TVaR of the total |
| ISO 27005, Poisson and Bernoulli | the chance of at least one event is the middle of the likelihood band; the mean |
| FAIR with a secondary loss | the mean and standard deviation from the PERTs' moments |
| NIS2 significance | the expected significant incidents and the chance of at least one |
| P50/P80 as input (`tests/test_percentile_input.py`) | the curve through the points, its mean and P99 |

**What they found.** Two things, both corrected:

* **The analytic engine with a driver that varies the loss.** The shock was
  integrated at a few points chosen so that the moments are right. With a
  narrow loss per event (a fixed amount here) the percentiles came out coarse:
  P99 was 15% too low, while the mean was right. Each point now stands for its
  share of the shocks, split as finely as the risk needs (see *Drivers that
  vary, without simulation*); P99 is within 0.2% of the formula, with Bernoulli
  and Poisson frequencies (`conditional-3`).
* **Monte Carlo's figures where many years have the same loss.** TVaR was the
  mean of the years at or above P99, not of exactly the worst 1%; with whole
  amounts or a single possible loss it was too high or too low. And percentiles
  were interpolated between two simulated years, so P99 could be an amount that
  no year can have (half of a fixed loss). Monte Carlo now reads its figures as
  closing does: a percentile is the smallest simulated loss that at least that
  share of the years do not exceed, and TVaR is the mean of exactly the worst
  1% (years at P99 count with the share that is needed). The tail split uses the
  same years, so it still adds up to TVaR. Runs record it as
  `statistics: worst-share-1`. With continuous losses the figures hardly change.

### Stored results and the run register

Every analysis is stored as a numbered **run** with a SHA-256 fingerprint of
exactly what it depends on: the risks and units in scope (only the fields the
calculation uses), the method, its settings and the engine version. Asking
again while that data is unchanged returns the stored report instantly
(`"cached": true`); a change to a description does not count, a change to a
frequency does. Runs are never deleted: when the data changes a run is marked
`stale`, but it remains the record of what was reported.

Each run records who made it, when, the package version and the audit chain
head at that moment; creating and naming runs are entries in the audit trail.
A run that is not stale can be recalculated to show the result is identical.
Monte Carlo without a seed is not repeatable and therefore never reused.
Recalculating the run of a closing is as heavy as preparing one, so in the API
and the desktop app it needs an administrator (see *Prepare, then close* below).

```powershell
py -m riskmesh simulate --compare --label "Board meeting 2026-12-01"
py -m riskmesh runs list
py -m riskmesh runs show 17
py -m riskmesh runs reproduce 17
```

The report ends with what its tail figures can bear: too few simulated years,
assumptions that do not fit together, and whether each risk's tail is fitted to
losses or only assumed ([docs/MODEL.md](docs/MODEL.md#what-the-tail-figures-rest-on-riskmeshdomainsoundnesspy)).

API: `POST /api/simulations` and `/api/simulations/compare` (`cache`, `label`;
the answer's `checks` has these), `GET /api/runs`, `GET/PATCH /api/runs/{id}`, `POST /api/runs/{id}/reproduce`.
Reports are stored in the configured backend; storing whole distributions per
risk (to recalculate only what changed) is a later step. A closing's run keeps
what it was calculated from (the risks as the engine reads them, the units and
the correlations), covered by the run's state hash in the audit log, so a closed
period can be recalculated after the data has changed; an ordinary run, or a
closing's run made before the inputs were kept, can only be recalculated while
the data is as it was.

### Who causes the bad years: tail contributions

The expected loss shows which risks cost the most on average. The bad years can
come from quite different risks: a frequent, small risk can have the largest
expected loss and almost no part in the worst years, while a rare, large one
dominates them. The tail split shows this. It takes the years where the total
is at or above its P99 and splits their average loss (TVaR 99, expected
shortfall) over the risks: each risk gets its average loss in those years
(Euler allocation). The contributions add up exactly to the total's TVaR, and
so do their sums per category and per unit's own risks.

```powershell
py -m riskmesh tail                  # TVaR 99: exact, or 100,000 simulated years (seed 42)
py -m riskmesh tail --level 95 --inherent --json tail.json
```

API: `POST /api/simulations/tail` (`level` 50-99.9, `engine`, `n_trials`,
`seed`, `residual`, `unit_id`). When the risks are independent the split is
exact, without simulation (`riskmesh/domain/euler.py`): a risk's contribution
is its loss times the chance that the other risks bring the total into the
tail, worked out with the fast Fourier transform on each risk's exact
distribution from the analytic engine. It agrees with a million simulated
years within their sampling error, and takes under a second for 42 risks.
With correlations between risks, or drivers that vary from year to year, it
is exact where the analytic engine can include them (see *Drivers that vary,
without simulation*), and otherwise simulated, with a note that says why.
`engine` chooses:

| `engine` | |
|---|---|
| `auto` (default) | Exact where it can be, otherwise Monte Carlo |
| `analytic` | Exact; refused when the dependence cannot be included exactly |
| `independent` | Exact, as if the risks were independent: the dependence is left out, and a note says what |
| `monte_carlo` | Always simulated, with the correlations and drivers' variation |

**Concentration.** The result also says how concentrated the bad years are
(`concentration`), for the risks, the categories and the units' own risks, and
the same for the expected loss: the Herfindahl-Hirschman index (the sum of the
squared shares), the effective number of parts (1 / HHI: as many equal parts
would be as concentrated), the largest share, the share of the three largest,
and the fewest parts that make half. On the demo the bad years come from 2.7
effective risks, the expected loss from 5.9: a few risks drive the tail even
though the cost is spread.
The desktop application's heat map says it under the map in its tail version.

`riskmesh tail --engine ...` and `riskmesh heatmap --engine ...` take the same
values. It is not stored as a run: the same data and seed give the same
figures. A simulated contribution has a standard error. With few years in the
tail (fewer than 100, e.g. 10,000 years at level 99.9) a note says so:
simulate more years. A unit's figure with the
units below it is the sum of their risks, so those overlap; a category or a
unit's own figure does not.

**How much the dependence matters, and whether the simulation is steady.** The
total's P99 and TVaR 99 three times: with independent risks (exact), as
modelled (with the correlations and the drivers' variation: exact where the
analytic engine can include them, otherwise the average of the simulations),
and with full correlation, where every risk has its bad year in the same year
(the sums of the risks' own P99 and TVaR, exactly). The TVaR of full
correlation is the highest any dependence can give; the P99 has no such bound,
and negative correlations can bring the total below the independent one, which
a note says when it happens. The ratio TVaR / P99 is shown too: above 2, the
years beyond the P99 are much worse than the P99 itself. The simulation is run
with several seeds (1, 2, ...): the same seed always gives the same figures,
while different seeds show whether the number of simulated years is enough,
and where the exact figure exists the simulation is compared with it.

Nobody can measure how much rare events hang together, so the same check also
shows the total's P90 and P99 **if the risks hang together more than stated**:
every pair of risks is moved 10%, 25% and 50% of the way from its correlation (0
when none is stated) to always having their bad years together. If a small step
raises the P99 a lot, the P99 rests on that assumption, and you should say so. The
P90 can fall: bad years that come together are fewer. The steps change no other
figure.

```powershell
py -m riskmesh bounds                # 5 seeds of 50,000 simulated years
py -m riskmesh bounds --seeds 10 --trials 100000 --inherent --json bounds.json
```

API: `POST /api/simulations/bounds` (`n_trials`, `seeds`, `residual`,
`unit_id`). In the desktop application: *Check dependence* on the
*Aggregation* page. Not stored as a run.

**The sensitivity of each input.** Which estimates the total depends on most:
every risk's frequency and its loss per event after controls are moved down
and up (by default 20%), one at a time, and the total's expected loss, P80 and
P99 and the appetites are worked out again, exactly with the analytic engine.
The estimates at the top of the list carry the result and are the ones to
check first; an estimate whose move decides whether an appetite is kept is
named. The risks are added up as independent here, and a note says so when
the model has correlations or drivers that vary. It is local, one input at a
time around today's estimates; how the inputs act together (Sobol) is for
version 2. A loss given as a distribution that cannot be scaled keeps it, and
a note says which.

```powershell
py -m riskmesh sensitivity                       # ±20%, the P99
py -m riskmesh sensitivity --swing 0.5 --measure mean --top 30
```

API: `POST /api/simulations/sensitivity` (`swing`, `unit_id`). In the desktop
application: the *Sensitivity* page, with a tornado of the largest swings.

**What is worth knowing better.** The sensitivity says which estimates move the
figures; this says which could change a decision (the value of information).
Each planned control is judged on its own: does it save more a year than it
costs? Its answer is worked out over all the values the estimates can have, by
the uncertainty described below, and each control's effect is uncertain too.
For each estimate it then says

- what it is worth a year to **know it exactly**: how much better the choices
  would be on average. No study is worth more than that.
- what a study is worth that **halves its uncertainty** (a factor of 2 becomes
  1.4).
- **where the choice turns**, e.g. "pays for itself if it happens more often than
  every 12 years".

An estimate can be very uncertain and worth nothing to improve, because the
choice is the same whatever it turns out to be. Per control it shows the net
saving at the estimates and on average, and the chance that the choice is wrong.
The two can differ: a loss can be far larger than estimated but not less than
nothing, so the average is above the estimate.

A control's effect is taken as uncertain by a factor of 2 on its odds (a stated
50% lies between 33% and 67% with 90% probability). That is a convention, not a
measurement: `--effect-factor` changes it. Budgets, controls that overlap, the
tail, the appetite and insurance are not part of it; the investment plan below
has those.

```powershell
py -m riskmesh worth-knowing
py -m riskmesh worth-knowing --effect-factor 3 --remaining 0.3 --top 20
```

API: `POST /api/simulations/value-of-information` (`effect_factor`,
`remaining`). In the desktop application: the *Worth knowing* page.

**Five further questions** (*Calculations > Further questions* in the desktop application). They
only read, and no figure depends on them.

```powershell
py -m riskmesh reverse-stress --limit 20000000 --chance 0.005
py -m riskmesh weak-links
py -m riskmesh late-fixes --days 30
py -m riskmesh common-causes --happened "Ransomware attack"
py -m riskmesh expert-weights --template experts.csv
py -m riskmesh expert-weights experts.csv
```

- **What breaks the limit?** Which risks reach a loss you cannot bear, alone or
  together, and how much worse than estimated it takes. Without a limit it is
  the largest loss in the organisation's own appetite.
- **Which are the weak links?** What each supplier, subcontractor and asset takes
  down with it. Needs the links to be registered.
- **What will be fixed too late?** Needs scans over some months: 100
  vulnerabilities with a known outcome, 20 of them late and 20 in time.
- **What does one event say about the others?** Through the drivers they share.
  Needs drivers that vary from year to year.
- **Whose estimates should weigh most?** Each expert gives a low (5%), middle and
  high (95%) value for at least 10 questions with a known answer, and for those
  you want to know. The file has a row per expert and question.

API: `POST /api/simulations/reverse-stress`, `GET /api/weak-links`,
`GET /api/late-vulnerabilities`, `POST /api/common-causes` and
`POST /api/expert-weights`. How each is checked: `docs/MODEL.md`.

**The figures as ranges from the uncertainty of the estimates.** An estimate
is not known exactly. Each risk says where its estimates come from
(`estimate_source`: `data`, `elicitation` for structured expert judgement with
calibrated experts, or `judgement`), and that sets how uncertain they are: the
true frequency and loss per event are, with 90% probability, between the
estimate divided by 1.5 and times 1.5 for data, 2 for structured judgement and
3 for judgement (a risk without a source counts as judgement, and a note says
how many there are). Where calibration with the risk's incidents narrows the
frequency, its 90% interval is used instead; a risk can also give its own
factors (`estimate_uncertainty`, e.g. `{"frequency": 2, "loss": 4}`). The
factors are drawn many times (Latin hypercube, with a seed), each draw is
worked out exactly with the analytic engine, and the total's expected loss,
P50, P80, P99 and TVaR 99 are shown as ranges (5%, middle, 95%) beside today's
figure, with the share of the draws in which each appetite is breached. An
appetite breached in between 5% and 95% of the draws cannot be decided by the
figures: a note says so, and the sensitivity above shows which estimates to
narrow first. The whole range is from the inputs; there is no simulation in a
draw. The risks are added up as independent.

The factors 1.5, 2 and 3 are conventions, not measurements: where the expert
can say how sure they are, give the risk its own factors instead (*Own
uncertainty* in the risk dialog).

The errors of the estimates are not independent. Estimates made by the same
expert, in the same workshop or from the same benchmark are wrong together when
that basis is wrong, so a risk can name its basis (`estimate_basis`, *Basis of
the estimates*), and all estimates of one organisation share some of the same
bias. A draw gives each risk's error a part all estimates share (`common`,
0.25 by default), a part the risks of its basis share (`shared`, 0.5) and a
part of its own; two risks of one basis then have errors correlated 0.75, two
of different bases 0.25. Treated as independent, the errors would cancel out
in the total and make its range far too narrow. A note says how many risks
have no basis.

```powershell
py -m riskmesh uncertainty                       # 100 draws, seed 42
py -m riskmesh uncertainty --draws 500 --factors # each risk's factors, where they come from, and its basis
py -m riskmesh uncertainty --common 0 --shared 0 # the errors as independent, to compare
```

API: `POST /api/simulations/uncertainty` (`draws`, `seed`, `unit_id`, `common`, `shared`). In the
desktop application: *Calculate ranges* on the *Sensitivity* page (it runs in
the background, with Stop), and the source and the factors in the risk dialog.
An Excel workbook has the columns *Source of the estimates* and *Uncertainty
(JSON)*.

**The model card.** One page that says what a set of figures is, what it
rests on, how far it has been checked, and what it may be used for: the scope
and the engine, whether the dependence between risks is in the figures, how
many risks rest on data, structured expert judgement or judgement and their
share of the expected loss, the evidence and the calibration, the last forecast
check with a complete test year, and the data fingerprint and the audit log
entry to reproduce it. From these facts fixed rules give what the figures are
fit for and the conditions for using them: for instance, when more than half
of the expected loss rests on judgement the amounts are orders of magnitude,
not figures to price insurance or set capital with; when no forecast has been
checked against outcomes the tail is unchecked; when the dependence is left out
the tail is too light. With the checks, the card adds the dependence bounds and
the ranges from the estimates, and names an appetite that the estimates cannot
decide. The limits that always hold (docs/MODEL.md §10-11) close the card.

```powershell
py -m riskmesh model-card                         # Markdown on the screen
py -m riskmesh model-card --checks --out card.md  # with the bounds and the ranges, to a file
py -m riskmesh model-card --run <run id>          # the card of an analysis run
py -m riskmesh model-card --period 2026-Q4        # the card kept with a closed period
```

API: `POST /api/model-card` (`unit_id`, `run_id`, `checks`) and
`GET /api/periods/{key}/model-card`. In the desktop application: *Model card…*
on the *Analysis* page, for the selected run or the scope, with the checks in
the background and *Save as Markdown…*, and on the *Reports* page for the
selected closed period.

Closing a period keeps its model card with it (without the checks), so what the
figures rested on and the conditions for using them stay as they were when they
were reported; a later change of the data does not change it, and reopening the
period keeps it with the frozen figures as an earlier version. The customer report has a section
*How far these figures can be relied on* with the conditions for the customer's
own figures (report version 5).

### A quick approximation of the total

`riskmesh approx` gives the total annual loss, and each category's, as a
lognormal and a gamma with exactly the right mean and variance. Each risk's
mean and variance are exact (E[N] E[X], and E[N] Var[X] + Var[N] E[X]^2), and
independent risks add both up, so an aggregation point can be estimated, and
checked, in one step without simulating it. The shape of the tail is assumed,
so Monte Carlo is shown beside it: the gamma usually has a lighter tail than
the lognormal, and the total of a few large risks is often outside both.
Correlations and the drivers' variation from year to year are left out of the
approximation, and it says so.

```powershell
py -m riskmesh approx                 # beside 100,000 simulated years, seed 42
py -m riskmesh approx --no-compare --inherent
```

### A quantitative heat map

`riskmesh heatmap` plots each risk by its expected events a year (x) and its
loss per event (y, the median), both on log scales. On log scales the risks
with the same expected annual loss lie on a straight diagonal, so the map has
dashed lines of equal expected annual loss at whole decades (10k, 100k, 1M a
year, ...). Two risks in the same cell of the 1-5 matrix, e.g. two events a
year and two hundred events a year of 5M each (both score 5 x 5), can be a hundred times apart here;
the diagonals show which one costs more. Where figures exist, it replaces the
1-5 matrix.

The tail version (`--tail 99`) adds each risk's contribution to the total's
TVaR (see tail contributions: exact, or simulated with a +/- per risk) and, with `--svg`, a second map
with that contribution as y: the risks that make the bad years are at the top,
frequent or rare. The figures are after controls unless `--inherent`; the loss
per event includes the consequences of an outage. A risk without events or
without loss cannot be placed on a log scale and is only in the table.

```powershell
py -m riskmesh heatmap --svg map.svg              # table, and the map as an SVG picture
py -m riskmesh heatmap --svg map.svg --tail 99    # also map-tail.svg; 100,000 years, seed 42
```

API: `GET /api/heatmap` (`residual`, `unit_id`) gives a point per risk
(events a year, P(at least one), median and mean loss per event, expected
annual loss, unit, category), the axes' ranges in whole decades, and the
iso-lines as segments inside them, ready to draw. The tail version combines it
with `POST /api/simulations/tail`.

### Consequences that are not money

Safety, environment, reputation and the like are not losses, but a risk
register has to weigh them. Each kind gets a scale (`/api/consequence-scales`,
Excel sheet "Consequence scales") with a written description of each level,
lowest first, and the amount the organisation would be willing to pay to avoid
a consequence at that level. That amount is the amount at level 1 times a
fixed factor per level: with 100,000 and a factor of 3, level 4 is 2,700,000.
Scales are stored in the workspace and every change is in the audit log.

A risk names, for each scale, the level its events can reach and how likely
that is per event (`non_monetary`: `[{"scale_id", "level", "probability"}]`,
in Excel "Safety: level 2 @ 10%"). The expected annual amount is the events
per year (with the drivers' levels, before or after controls) x the chance
per event x the amount of the level. It is a separate figure: the economic
figures, the simulation, the tail and the analytic engine do not change.
Every report with such consequences in scope gets a `non_monetary` block that
shows the economic expected loss, the amount for what is not money and the
total including both side by side, by scale and by risk, so the penalty is
never mistaken for money that is lost. The scales and the risks' consequences
are part of a run's fingerprint. A scale cannot lose levels that a risk uses;
deleting it removes the risks' consequences on it (audited).

```powershell
py -m riskmesh scales --add Safety --levels "First aid" "Lost-time injury" "Permanent injury" --base 100000 --factor 3
py -m riskmesh non-monetary           # after controls; --inherent for before
```

`GET /api/non-monetary?residual=true&unit_id=...` gives the same figures.

### Derived 1-5 scores

The qualitative heat-map scores are calculated from the estimates, never typed in:

* **likelihood** from P(at least one event per year): thresholds 5%, 20%, 50%, 80%
* **impact** from the median loss of one event: 50k, 250k, 1M, 5M
* **score** = likelihood x impact (1-25); 16+ Very High, 9+ High, 4+ Medium, 2+ Low

The thresholds are in `ScoringScale` (`riskmesh/services/risk_service.py`) and exposed at `GET /api/meta`.

## Other entities

* **Controls** (`/api/controls`): type, implementation status, 1-5 self-assessed
  effectiveness, and the risks they mitigate. Their numeric effect is entered as
  the residual estimate on each risk.
* **Control events** (`/api/control-events`): tests/reviews/audits with result
  PASSED / PARTIAL / FAILED. Control effectiveness on the dashboard is based on
  the latest completed test of each control.
* **Risk events** (`/api/risk-events`): incidents, near misses and audit findings
  with the actual financial impact.
* **Audit log** (`/api/audit-log`): see below.

Deleting keeps the data consistent: deleting a unit removes its assets, risks,
controls and events; deleting a risk removes its events and unlinks it from
controls; deleting a person clears the roles they held.

## An organisation that changes

Departments are renamed, moved, split and merged. RiskMesh keeps track of who
became what, so risks and figures can be followed through a reorganisation.

- **Permanent numbers.** Each unit has a hidden id, a GUID that never changes
  and that every link, history entry and frozen figure points to; RiskMesh also
  gives it a readable number (`BU-0012`) that never changes and is never
  reused, not even after the unit is deleted or the data is replaced by an
  import. Your own number, the **org. number** (`code`, e.g. from SAP or HR),
  is shown in the forms and tables, and an import finds a unit by it before its
  name, so a unit renamed in SAP is still found. Two units that exist cannot
  have the same org. number; a closed unit's number can be given to a new one
  (the GUID tells them apart). In the Excel workbook the GUID is the hidden
  first column (*ID*), which the import matches rows on; the *Org. number*
  column is also read under the headers *Code*, *SAP* or *Cost center*.
- **History.** Every change of name, parent, code, type or matrix membership is
  recorded with the date it took effect, whether it was made in a form, in
  Excel or by an import. The date can be earlier than today, but not before
  the unit's latest change. It is refused if the organisation would have been
  impossible on any date since then, such as a unit below itself. Future
  dates are refused: plan a coming reorganisation in its own workspace. The
  history can only be added to, and it is covered by the audit trail.
- **Closing.** A unit that no longer exists is closed, not deleted. That needs
  it to be empty. It keeps its number and history, its name can be used again,
  and nothing new can be put in it. Deleting is for mistakes.
- **Splits and mergers.** Everything that belongs to a unit that closes
  (risks, controls, assets, services, appetites, objectives, findings, KRIs,
  observations and the units below it) must be given to a successor. Who owns
  the risk in each successor must be decided too, and so must where each one
  belongs in the matrix if a unit was in it. "Nobody" and "none" are fine,
  but not deciding is refused. It all happens in one transaction.
- **On any date.** See the organisation as it was on any day, and trace a unit
  by its number, its name or a name it once had: what it came from and what
  it became.
- **Reports.** Closed periods keep the structure they were reported on. A
  unit's trend can also be shown on today's organisation
  (`structure=current`), by adding up the risks of each period. That works for
  figures that can be added up, such as expected loss, counts and actual
  loss. It is refused for percentiles, which cannot. What cannot be placed,
  such as a deleted risk in a unit that was later split, is shown as
  unallocated rather than guessed.
- **Matrix.** Add dimensions such as product, project, geography or legal
  entity, with values in a hierarchy, and choose which values each unit
  belongs to. A unit without a value in a dimension follows the nearest unit
  above that has one. Each dimension rolls up by itself. A risk that several
  values share counts in each of them, but only once in every row above and
  in the total. When risks are correlated or share a varying driver, every
  value's figures come from the same 50,000 simulated years (seed 42), so risks
  that have their bad years together count so in each roll-up, as they do in
  the line; otherwise they are exact with independent risks.
  `riskmesh org matrix --dependence independent` (or `dependence=independent`
  in the API) gives the exact independent figures to compare. The desktop
  application's *Matrix* page shows the values as a tree with these figures,
  lets you choose the dimension and the dependence, and adds, edits and deletes
  dimensions and their values. Membership is part of each unit's history; the names
  and hierarchy of the values themselves are not (changes to them are in the
  audit log).
- **Where line and project meet.** In a matrix, many risks arise between a
  line unit and a project or product, e.g. at a hand-over. Such a risk stays
  in its line unit, and can also be given its own place in a dimension: at
  most one value in each. There it counts instead of the values it would have
  through its unit, and the value lists it as placed there. It still has one
  owner and one set of estimates, and counts once in every total. Deleting the
  value lets the risk follow its unit again. The place is a field on the risk
  (`dimension_node_ids`), also in Excel ("Place in the matrix"); risks do not
  have a history of their own, so changes to it are in the audit log.
- **One owner in each structure.** A risk's owner in the line is its own
  owner, or else the risk owner of its unit (or the nearest unit above). A
  dimension can also place accountability (`accountable`), e.g. a function
  such as security, or a product. In such a structure each risk has exactly
  one owner: the person named on the risk for that dimension
  (`structure_owner_ids`, one per dimension), or else the owner of the risk's
  value there (its own place or its unit's, the nearest value above with an
  owner). `riskmesh owners` and `GET /api/accountability` list, for the line
  and each such structure, the risks with no owner and the risks owned twice
  (they belong to several values with different owners and name none), so
  nothing falls between two chairs. An owner can only be named in a dimension
  that places accountability, and a dimension in which risks have owners
  keeps doing so until they are removed. Deleting the person or the
  dimension removes the owner from the risk, recorded in the audit log. In
  Excel it is the column "Owners in structures" (`Function: Ann Example`).
- **Nothing counted twice.** A risk can name the scenarios it describes
  (`scenario_ids`: ids in the reference data, e.g. `OM-HOST-1`; in Excel the
  column "Scenarios"). `riskmesh overlap`, `GET /api/scenario-overlap` and
  the desktop *Owners* page then list the risks that may describe the same
  loss, and so count twice in the totals: two risks with the same scenario,
  and risks whose scenarios are in one group of the current scenario overlap
  reference data (with the scenario the group keeps, if it says). A scenario
  id that no reference data knows is listed too: it may be a typing error.
  An analysis warns when it counts such risks, with the most of the expected
  loss that can be counted twice. This is for review: nothing is merged or left
  out of any calculation.

```
riskmesh org history IT                      # changes, what it came from and became
riskmesh org show 2025-12-31                 # the organisation on that date
riskmesh org close "Old team" --date 2026-06-30
riskmesh org plan IT --out split.json        # everything that must be decided
riskmesh org reorganise split.json --date 2026-07-01
riskmesh org matrix Product
riskmesh org place "Hand-over to operations" "Project/New portal"
riskmesh owners                              # no owner, or owned twice, in each structure
riskmesh owners --risk "Break-in" --set Function "Bo Example"   # '-' removes it
riskmesh overlap                             # risks that may describe the same loss
riskmesh overlap --risk "Break-in" --scenarios AA-1 AA-2        # '-' removes them
```

**Upgrading.** Units from before this version get their number the first time
the data is opened, and the organisation as it is that day becomes the start of
the history. Earlier dates are shown as unknown, not as empty. A unit that was
changed outside RiskMesh is left alone, so `riskmesh audit verify` still
reports it. Closed periods are not touched.

The web app has all of this under *Structure* (units, history and matrix) and
in the *Reports* trend. The desktop app shows numbers and history, sets
effective dates and matrix values, and closes units; splits and mergers are
done in the web app or with the commands above. The Excel workbook has the
number, the closing date and the matrix, but not the history. The API is under
`/api/organisation`, `/api/org-dimensions` and `/api/org-nodes`.

## Third parties: suppliers, services and customers

> **With ContractMesh and AssuranceMesh.** Suppliers, services and customers can be kept in ContractMesh,
> and controls, their tests, findings and assurance reports in AssuranceMesh, two separate applications on
> the same library, CoreMesh. Name them under `[integration]` in the configuration, with a token of role
> viewer for each in `RISKMESH_CONTRACTMESH_TOKEN` and `RISKMESH_ASSURANCEMESH_TOKEN`, and
> `riskmesh sync --unit <unit>` brings in what they own (new services and controls go in that unit, which you
> can change). A control's name starts with its number in AssuranceMesh. RiskMesh then keeps a copy with the same ids, works on it as before (also when they are down),
> and refuses changes to what they own, saying where to make them. What RiskMesh models stays its own: a
> service's redundancy, failover and outage cost, a control's effects, cost and lifetime.
> A sync brings the contracts' terms, so it can move a risk's figures: a new penalty or cap changes what an
> outage costs. The command names each risk whose expected loss changed, with the figure before and after. What
> is emptied there is emptied here; what is deleted there is listed, and deleted here with `--remove-missing`.
> RiskMesh has one set of terms per customer: several agreements with a penalty are added up, as an upper
> bound, and one under a contract that has ended is left out. A sync never builds a control's effect in for the first time. When AssuranceMesh says that a control is implemented, *Implement* on the
> Decisions page builds its effect into its risks, once; do it only if the estimates do not include it already.
> From then on the figures follow AssuranceMesh's conclusions: **a control that is not concluded effective, or whose
> conclusion is out of date, counts 0%**, and counts again when it is
> ([how](docs/MODEL.md#controls-not-concluded-effective)). `riskmesh sync --preview` shows what a sync would change, in
> the figures too, and changes nothing. `riskmesh unproven-effects` (*Not concluded effective…* under *Controls*,
> `GET /api/unproven-effects`) lists those controls, lets one count for a while with a reason, and names the estimates
> entered by hand that still have their effect in them. An effect is also taken out when the control is no longer
> implemented there. With an AssuranceMesh that does not serve its conclusions no figure follows: `riskmesh sync` names
> the risks the effect of a retired control is still in, and `riskmesh sync --take-out-effects` takes it out. `riskmesh sync --last` (and `GET /api/integration/syncs`) says
> when each was last fetched, and the desktop program shows it at the bottom right, in amber after a week. An
> analysis request from ContractMesh can name the request and the control status it was based on; RiskMesh records
> them with the run in the audit log (`ANSWER`) and never calculates with them. Without `[integration]` nothing changes. To move existing data: `riskmesh export`, then `import-riskmesh` in each
> of them, on copies first.

For organisations that are a supplier themselves (for example to customers
under NIS2 or DORA) and depend on suppliers in turn:

```
supplier ─┬─ its subcontractors (our fourth parties)
          └─> service we deliver ──> customers (regulation, contract terms)
```

* **Suppliers** (`/api/suppliers`): tier (critical / important / standard),
  country, data locations, certifications or assurance reports, contract and
  review dates, exit plan, and their own subcontractors.
* **Services** (`/api/services`): what we deliver, who delivers it, criticality,
  RTO/RPO, the suppliers and assets it needs, and which of those suppliers back
  each other up (`redundant_supplier_ids`, with `failover_hours`).
* **Customers** (`/api/customers`): sector, regulation (NIS2 essential/important,
  DORA, CER, GDPR), the services they use, whether we support a critical or
  important function for them (DORA), contract value, contractual incident
  notification deadline, audit rights and exit support.
* Risks can be linked to the services they can disrupt and the suppliers they
  come from (`service_ids`, `supplier_ids`).

What it answers:

* `/api/suppliers/{id}/exposure`: if this supplier fails, which services and
  customers are hit, including when it is only a subcontractor of one of our
  suppliers; the contract value at stake, regulated customers and the shortest
  notification deadline.
* `/api/services/{id}/exposure`: the customers of a service and its whole
  supplier chain.
* `/api/customers/{id}/profile`: what a customer depends on (services,
  suppliers incl. fourth parties, risks, controls), the basis of the
  information DORA customers ask for.
* `/api/third-parties/overview`: concentration (suppliers and services ranked by
  what depends on them) and **findings** a NIS2/DORA review would ask about:
  overdue reviews, contracts ending, critical suppliers without an exit plan,
  personal data in unknown locations, DORA contracts missing audit rights, exit
  support or a notification deadline, critical services without an RTO.

```bash
riskmesh third-party overview
riskmesh third-party findings
riskmesh third-party exposure "Nordic Cloud A/S"
riskmesh third-party customer "East Savings Bank"
```

### Outages: one event, losses at many customers (common shock)

A risk can say how long one event takes its services down (`outage_hours`,
a distribution in hours, same formats as an impact; `residual_outage_hours`
after controls). Services have our own cost per hour (`outage_cost_per_hour`),
customers a contractual penalty per hour after a grace period, up to a cap
(`penalty_per_hour`, `penalty_grace_hours`, `penalty_cap`). One event then costs

```
impact  +  Σ services  cost/hour × D  +  Σ customers  min(cap, penalty/hour × max(0, D − grace))
```

with **one** duration D drawn per event and shared by everyone it hits: the
services the risk names, and every service behind a supplier it names
(including through subcontractors). So an outage of a supplier behind three
customers costs all three penalties at once, and the tail of the loss
distribution shows that concentration instead of averaging it away as
independent risks would. Both engines handle it (the analytic engine within
its stated accuracy); reports list the annual consequences per customer and service
under `consequences`, and the derived 1-5 scores include them.

`/api/third-parties/stress-test?hours=24&supplier_id=...` (or `service_id`)
gives the deterministic cost of an outage of a given length, per service and
customer, and names customers whose notification deadline is shorter than the
outage:

```bash
riskmesh third-party stress "Nordic Cloud A/S" 24
```

Risks without `outage_hours` are calculated exactly as before, so stored runs
of existing data stay valid.

**Checked against observed outages.** An observation can say how long the
outage lasted (`outage_hours`, per event) and what of its loss was paid to
customers (`penalties_paid`), in the observation form, the Excel sheet and the
API. Calibrating a risk with outage hours then backtests each observed outage:
what the model says an outage of exactly that length costs (the mean ordinary
loss plus every service's and customer's cost for those hours) against what it
cost, and the penalties it predicts against those paid (`outage` in
`riskmesh calibrate "<risk>"`, the calibration dialog and
`GET /api/risks/{id}/calibration`). A model more than twice or less than half
the observed cost over three or more outages puts the risk on the review list.
The outage duration is calibrated from the observed hours like a loss (the
estimate counts as five observations); `--apply --outage` (*Also apply the
calibrated outage duration*) stores it. The loss per event is then calibrated
on what is left of each observed loss after the modelled cost of its hours, so
the outage is not counted twice; observations without hours are left out of it.

### Impact tolerance: how long a service may be down

A service can state how long it may be down (`tolerance_hours`, *Impact
tolerance*: the maximum tolerable disruption, DORA's impact tolerance) and the
chance a year of an outage beyond it that is accepted (`tolerance_probability`).
`riskmesh third-party tolerance`, `GET /api/third-parties/tolerance` and
*Third parties > Impact tolerance…* give per service the chance a year of an
outage beyond the tolerance, the expected number and hours beyond it, the
chance of an outage beyond its RTO, the status against the accepted chance,
and the risks it comes from (`riskmesh/domain/tolerance.py`). An event of a
risk breaches it when its outage duration D exceeds the tolerance, so the
breaches are the risk's events thinned with q = P(D > T): Poisson with rate
λq, a negative binomial with no breach with probability (1 + mq/k)^-k, a
Bernoulli with pq. The drivers' levels are included; risks are independent
(correlations and the drivers' variation are not included). A risk that takes the
service down but has no outage hours is listed, and the service is then *not
assessed* rather than within its tolerance. A service that fails over to a
backup is down min(D, failover hours), or the whole of D in the share of the
events where the failover fails. Closed-form tests check each case.

### Redundancy and what each supplier puts at stake

A service can name the suppliers that back each other up
(`redundant_supplier_ids`, *Of these, back each other up* in the service form):
it keeps running when one of them fails while another works, after
`failover_hours` (*Failover time*). The failure of a supplier then hits only
the services it is not backed up for, and those that fail over are down for
the failover time: their cost and the penalties of their customers are capped
at what those hours cost, in the stress test and in a risk's outage
consequences alike. A subcontractor the backups share takes them all down, so
the redundancy does not hold against it. A service with more than one kind of
backup (two clouds, and two network providers) names the others as groups
(`redundancy_groups`, *More backup groups*: names, commas within a group,
semicolons between groups): a supplier is replaced only by one of its own
group, so both clouds down take the service down whatever the networks do.

A failover can also fail when it is needed: the same cause hits the backup, or
the switch was never tested. `failover_failure` (*Failover fails in*) is the
chance of that. In that share of the events the service is down for the whole
outage, in the others for at most the failover time, in both engines, the
period closing, the impact tolerance, the DORA and NIS2 estimates and the
outage backtest. When several services fail over in the same event, one draw
decides them all, so the failover most likely to fail is the first to: each
service's own chance is exact, and the tail is not made thinner by treating the
failures as independent. Not set means that the failover is taken to always
work, and the concentration view names those services. The stress test shows
the cost both ways. A risk that names several suppliers takes them all down in
the same event, so a risk on both of two suppliers that back each other up takes
the service down.

`riskmesh third-party concentration [--hours 24]`
(`GET /api/third-parties/concentration`, *Concentration* on the *Third
parties* page) shows per supplier, fourth parties included: the services its
failure takes down, those saved by a backup, the customers and the share of the
contract value behind them, the expected loss of the risks that start at it,
and what an outage of the given length costs. It names the single points of
failure (a supplier that takes down a critical service, or carries 25% or more
of the contract value) and the backups that share a subcontractor. The
expected loss of the services hit overlaps between suppliers and cannot be
added up.

The desktop application and the web app have a *Third parties* page with the
same views, the stress test for a selected supplier or service, and the
outage fields in the risk, service and customer forms. The regulatory findings are a checklist, not legal advice: confirm
the scope of NIS2 and DORA for your customers with your compliance function.

## Scenarios: what if the world turns

A **scenario** is a named case such as "geopolitical crisis", "data centre
down for two days" or "patch programme delivered". It combines:

- `driver_levels`: drivers at other levels (`{"<economy id>": 1.5}`);
- `risk_factors`: risks hit harder, as multipliers on today's estimate
  (`{"<ransomware id>": {"frequency": 3, "impact": 1.5}}`);
- an outage of a supplier or service for `outage_hours`, costed like the stress
  test (our own cost plus the customers' penalties) and added to the year;
- `likelihood` as free text ("plausible within 5 years").

`GET /api/scenarios/{id}` compares today with the scenario: per risk, the total
(expected loss, P90, P99), the appetite and the objectives.
`GET /api/scenarios/overview` lists them all, sorted by P99, with the
tolerances each breaks or brings back compared with today. `POST
/api/scenarios/try` evaluates an unsaved scenario. The figures come from the
analytic engine, using the levels and multipliers but not the drivers'
year-to-year variation.

```bash
riskmesh scenarios
riskmesh scenarios "Geopolitical crisis"
```

The desktop application has a *Scenarios* page: every scenario next to today,
with the appetite and objectives it breaks or brings back within, and for the
selected one the risks it moves and the outage's cost. Its dialog sets the
drivers' levels, each risk's frequency and loss multipliers and the outage;
*Copy* starts a new scenario from one that exists. The Excel workbook has a
*Scenarios* sheet (`Economic climate=1.5`, `Ransomware attack: frequency 3,
impact 1.5`), and the parked web app a *Scenarios* page.

## Drivers: the causes behind the risks

A **driver** is a common cause behind several risks: patch and access
hygiene, the economic climate, the stability of a hosting platform. A
**driver effect** says how strongly a risk follows it: a frequency
sensitivity and a loss sensitivity (elasticities; 1 = in proportion, 0.5
weaker, 2 stronger).

- The driver's `level` scales the risks it drives (1 = as estimated): with
  level L and sensitivity s the frequency is multiplied by L**s. Changing a
  level is how an intervention is tried out, and every report, score and
  analysis follows it. The stored estimates are not changed.
- Its `uncertainty` (the multiplier in a 1-in-10 bad year) makes the years
  differ, together for all risks it drives. The Monte Carlo engine draws one
  shock per driver and year and scales the frequency and the loss per event of
  each driven risk by it. It is normalised so the expected annual loss stays the
  estimate, while the tail gets heavier for a reason you can name. The
  analytic engine applies the levels only and says so (`report.drivers`),
  unless it is asked to include the variation (see *Drivers that vary,
  without simulation*).
  A correlation between two risks comes on top of their drivers (see
  *Correlation*).

`GET /api/drivers/overview` lists every driver with the risks it drives and a
tornado: the total expected loss and P99 with each driver 20% better and 20%
worse. On the demo the economic climate moves the average most and patch
hygiene the 1-in-100 year most. `POST /api/drivers/what-if
{"levels": {"<id>": 0.6}}` shows what a level would do to each risk, the total,
the appetite and the objectives, without changing anything.

```bash
riskmesh drivers --what-if "Patch and access hygiene=0.6"
```

The desktop application and the web app have a *Drivers* page with the
tornado (expected or 1-in-100), the effects and a what-if slider. The Excel
workbook has the sheets *Drivers* and *Driver effects*.

## Decisions: what controls are worth, and what to fund

A control can carry its cost (`implementation_cost` one-off, `annual_cost`,
`lifetime_years`) and its effect: the share of events it prevents
(`frequency_reduction`) and the share of the loss per event it removes
(`impact_reduction`, which also shortens outages). Effects of several controls
on one risk multiply, unless they share a weakness (below).

`GET /api/decisions/controls` values every control on the current estimates:

- a planned control by what it would remove: its effect added to the risks'
  current (residual) estimates;
- an implemented control by what we would lose without it: its effect taken
  out again.

Per control: expected annual loss removed, cost per year (annual cost plus the
implementation cost spread over the lifetime), net, return (ROSI), payback,
how often its risks must happen for it to pay for itself, and the P99 effect on
the total.

**For a rare and large event, start with the decision.** Few data say how likely
such an event is, and P99 then follows from the shape chosen for the losses. So
turn the question around: not how likely is it, but how likely must it be before
the investment pays? A control that costs 500,000 a year and removes a loss of 50
million pays for itself if the event happens at least once in 100 years. Whether
that is realistic is easier to judge. *Decisions* shows it for every control
beside how often its risks are estimated to happen (`needed_frequency`,
`frequency_without`), and *How often must it happen?* answers it for amounts you
type, without a risk in the register:

```bash
riskmesh decisions --must-happen 500000 50000000 0.8   # cost a year, loss, share removed
```

`GET /api/decisions/plan?budget=400000` picks planned (and in-progress)
controls within a first-year budget, by loss removed per unit of cost, each on
top of those already picked (so two controls on one risk are not counted
twice), and shows the expected loss, P90 and P99 before and after, and which
appetites and objective tolerances that changes. Tail figures come from the
analytic engine (risks independent).

### Shared weaknesses: controls that fail together

Two controls that the same subcontractor runs are not two independent barriers:
when one fails, the other tends to fail too. State it as a shared weakness, with
the controls, a degree from 0 to 1 and the reason:

```bash
riskmesh shared-weaknesses --add "Same operator" --control "Backup" --control "Monitoring" \
    --degree 0.5 --because "One team at the hosting supplier runs both" --supplier "Hoster"
riskmesh shared-weaknesses             # what it does to the figures
```

Controls that remove 80% and 70% leave 6% of the loss when they are independent.
At degree 0.5 they leave 13%, and at 1, where they always fail together, 20%:
only the stronger one counts. The list shows each risk's loss a year all three
ways, and the mean, P90 and P99 of all risks, so you can see how much hangs on
the degree. **The degree is a judgement**, and the model card says so.

- Nothing changes until you state one, and deleting it gives the old figures back.
  The estimates in the register are not touched.
- It counts in every calculation after controls, and in what a control is worth:
  a second control with the same weakness is worth less.
- An estimate after controls that you made by hand is left as it is, since it may
  hold this already. Only effects that RiskMesh built in are combined anew.
- Two controls count together only where both reduce the frequency, or both the
  loss. A control can be in one shared weakness.
- The degree alone does not make the bad years of different risks come together.
  State the chance below for that, or use a driver.

**When they fail on several risks at once.** If one subcontractor or one control
fails, every risk it holds down gets worse in the same year. Give the chance that
it happens in a year, and how often is all that is needed:

```bash
riskmesh shared-weaknesses --add "Hoster fails" --control "Backup" --control "Monitoring" \
    --chance 0.05 --because "The hosting supplier runs both; one long failure in about 20 years"
```

- It is **off until you give a chance**. Without one, no figure changes.
- In such a year none of these controls helps on any risk, and it lasts the whole
  year. One control is enough, and the degree can be left out.
- The estimates after controls are taken to be for a year when the controls work, so
  the failures come on top: the expected loss rises by the chance times what the
  controls remove, and the P90 and P99 by more, because the risks get worse together.
  A risk never gets worse than its own estimate before controls.
- Do not count the same thing twice. A control's failure rate, or a loss fitted to
  what happened, may hold some of it already.
- What a control does through a driver is not included.
- The list shows the total without such years and with them. Figures before controls
  do not change.

In the desktop application it is under *Appetite and correlation*, in the
workbook the sheet *Shared weaknesses*, in the API `/api/shared-weaknesses` and
`/api/shared-weaknesses/report`, and `/api/shared-weaknesses/failures` for the years
when they all fail.

A control can also work **through a driver**: `driver_id` and
`driver_reduction` (e.g. patch automation lowers "patch and access hygiene" by
35%). It is then valued on every risk the driver drives, including risks it is
not linked to directly. The plan takes it into account for every control picked
after it, and implementing it lowers the driver's level.

`POST /api/controls/{id}/implement` marks a planned control implemented and
builds its effect into the residual estimates of its risks, recorded in the
audit log, so it is not counted twice afterwards.

```bash
riskmesh decisions --budget 400000
```

The desktop application and the web app have a *Decisions* page; the control
forms and the Excel workbook (*Controls*) have the cost and effect fields.
With insurance, the page and `riskmesh decisions` also list the policies as
alternatives to the controls (next section).

## Insurance: risk transfer

An **insurance policy** covers one or more risks with terms per event and per
year (`docs/MODEL.md`, section 3):

| Field | Meaning |
|---|---|
| `deductible`, `limit` | per event: the insurer pays the loss above the deductible, up to the limit (none: no limit) |
| `aggregate_deductible`, `aggregate_limit` | per year, on what the per-event terms recover: the insurer pays at most the limit, above the deductible |
| `premium` | per year |
| `status` | `IN_FORCE` (in the net figures; a risk in one such policy at most) or `PROPOSED` (an alternative) |

Every analysis then shows the total **gross**, **net** and **net plus
premium** side by side (`insurance` in the report: per policy what it
recovers, its expected loss ratio and cost of transfer, and whether the net
total is within the appetite). Both engines calculate it: the analytic engine
exactly, also a policy with terms per event *and* per year (by counting the
events in the layer and through it); only where too many events a year exceed
the deductible to count is that simulated, with a note. Monte Carlo uses the
same simulated years as the gross figures.

`GET /api/decisions/insurance` values each policy as an alternative to a
control: what it recovers on average against its premium, and what it takes
off the whole organisation's net P99 and TVaR 99. A proposed policy replaces
the policy in force on the same risks. *Cost per P99* (premium less the
expected recovery, per krone off the P99) is also given for each control, so a
policy and a control can be compared on the tail. The investment plan shows
the net figures before and after the plan, and the proposed policies valued on
top of it. The management report has a section on the insurance in force: the
premiums, what they recover in an average year, and the year in a hundred with
and without it (premiums included).

The investment plan chooses the controls that remove more than they cost a
year. With `for_appetite` (`decisions --budget N --for-appetite`, *Also for the
appetite*), and an appetite still breached, every combination is tried, and the
one within the budget that keeps the appetites at the best net benefit is taken
instead, even at a net cost. If there is none, the rest of the budget goes to
what brings the risks closest to the appetite per krone, and the plan says what
the cheapest combination that keeps it costs (`appetite_budget`). With more than
8 controls and policies only the 8 that help the appetite most per krone are
combined (`appetite_search_complete` is then false). Each control is also valued
after the insurance in force (`net_after_insurance`), and the management report
recommends only controls that pay for themselves then.

With `include_insurance` (`--insurance`, *Also insurance*) the plan can choose
the proposed policies too. Everything is then judged on the loss that is left
**after** insurance: a control does not save what the insurer would have paid,
and the appetites are checked net. A policy takes the place of the cover in
force on the same risks and costs the change in premium; of two proposals for
the same risk, at most one is chosen.

The controls' effects are estimates. So each step says what share of its effect
a control must deliver to pay for itself (`break_even`), and `half_effect` says
what the plan gives if every chosen control only does half of what is stated:
the net saving, whether the appetite is still kept, and which controls no longer
pay for themselves.

The demo company has a cyber policy in force on the ransomware and data breach
risks (250,000 deductible and 2,500,000 limit per event, 125,000 a year) and a
property policy its broker has offered for a fire at headquarters, proposed.

```bash
riskmesh insurance add "Crime" --risks "Payment fraud" \
    --deductible 50000 --limit 1000000 --aggregate-limit 2000000 --premium 40000
riskmesh insurance add "Stop loss" --risks "Payment fraud" --aggregate-deductible 1000000 \
    --premium 60000 --status proposed
riskmesh insurance list       # the policies, and gross, net and premium of the total
riskmesh insurance values     # each policy as an alternative to a control
riskmesh insurance update "Crime" --limit 0     # 0: no limit
riskmesh insurance remove "Stop loss"
```

API: `GET/POST /api/policies`, `GET/PATCH/DELETE /api/policies/{id}`. The
desktop application has an *Insurance* page (under *Risk register*); the
*Analysis* page shows the net figures and the curve net of insurance, and the
*Decisions* page the policies next to the controls. The Excel workbook has an
*Insurance* sheet; the policies are in backups and every change is in the
audit log.

## Treatment, review and acceptance

A risk has a **treatment** (reduce it, accept it, transfer it, avoid it) with a
reason, and the dates it was **last reviewed** and is to be reviewed **next**.
Without a next date a review is due after a year.

Choosing to accept is not an acceptance. An **acceptance** records a decision
someone made: who, when, why, what part of the risk, until when, and where it
is written down. We, a customer and a regulator accept apart, and none stands
for another. RiskMesh never accepts or renews anything itself, and no figure
depends on any of this.

Until when it holds and where it is written down are required, and a decision
more than a month old needs a reason for being recorded now. What was accepted
cannot be changed afterwards; only the reference can, with a reason.

The risk's expected loss after controls and its loss in the worst 1% of years
(TVaR 99) are kept with the acceptance. It is up for a new decision when its
date has passed, or when either has risen by more than 5% since. A new decision is a new acceptance, which takes the place
of the same party's earlier one for that risk; the earlier one can still be
seen. One that no longer holds is withdrawn, not deleted.

```
riskmesh acceptances add "Ransomware" --by "The board" --until 2027-12-31 \
    --reference "Board minutes 12/2026" \
    --justification "Costs more to remove than to carry"
riskmesh acceptances list                      # each one, and whether it still holds
riskmesh acceptances withdraw ID --reason "The loss is no longer small"
```

API: `GET/POST /api/acceptances`, `GET/PATCH/DELETE /api/acceptances/{id}`, and
`GET /api/acceptances/reviews` for what someone must decide on. The desktop
application has an *Acceptances* page (under *Risk register*) and the treatment
and dates in the risk's dialog; the Excel workbook has an *Acceptances* sheet.
The overviews for the risk manager and the risk owner show what is due.

## Decision log: what was decided, and why

A risk with an owner and an action plan moves nothing until somebody decides. The
*Decision log* page (under *Reporting*) keeps the decision itself:

- **To decide**: the question, the options with what each costs a year, the
  assumptions, what could make it go wrong, who follows it up, and what it is
  about: risks, controls, suppliers, objectives, and KRIs as early signals.
- **Decided**: the option that was chosen, by whom, why, and when to look at it
  again. At least two options are needed; doing nothing can be one of them.
  From then on it is locked. Only who follows it up, the reference, a
  withdrawal and more controls that carry it out can be recorded.
- **What it was based on** is kept with it: each risk's expected loss after
  controls and its loss in the worst 1% of years (TVaR 99), and where each KRI
  stood.

It is **marked to be looked at** when a risk's loss has risen by more than 5%,
when a KRI has turned red, when its date has passed, or when it should have been
decided by now. A loss that falls is no reason. The overviews of the risk manager
and the owner count them.

To **look back** is to write how the assumptions held, judged on what was known
then and not on how it turned out. The decision stands, with a new date and
today's figures to compare with, or it is to be decided again. The new decision
replaces the earlier one, and both can still be read.

RiskMesh decides nothing, and no figure depends on a decision. A decision to live
with a risk is not an acceptance: record that too. Segregation of duties covers
the deletion of a decision, not who records it: the audit log shows that.

```bash
riskmesh decision-log add "How do we protect the backups?" --option "Offline copy=200000" \
    --option "Do nothing=0" --risk "Ransomware" --assume "Restoring takes a day" --by-date 2027-02-01
riskmesh decision-log decide "How do we protect the backups?" --option "Offline copy" --by "Ann" \
    --reason "Pays if it happens every 20 years" --review-on 2027-08-01
riskmesh decision-log list --look      # only those someone must look at
riskmesh decision-log review "How do we protect the backups?" --note "It took a week" --again
```

API: `GET/POST /api/decision-log`, `GET/PATCH/DELETE /api/decision-log/{id}`,
`POST /api/decision-log/{id}/decide` and `/review`, `GET /api/decision-log/reviews`.
The workbook has a *Decision log* sheet.

## Dependencies: what an item is linked to

"This control failed its test: which risks stand behind it, and which customers
do they reach?" RiskMesh answers from the relations that are already registered,
so there is nothing more to enter. Choose a control, supplier, service, customer,
risk, finding or another item and see:

- **what it touches**: a control's risks, the services they can disrupt and the
  customers who use them; a supplier's services, also as a subcontractor;
- **what stands behind it**: a customer's services, their suppliers and
  subcontractors, the risks, and the controls and findings on them.

Every row has the number of steps (1 is direct) and the way there, such as
"Backup reduces Ransomware; Ransomware can disrupt Portal". A row is marked when
every way goes through a supplier the service has a working backup for. Two
backups that share a failing subcontractor do not cover each other.

Without an item it lists **what failed**: controls whose latest test failed,
suppliers whose latest assurance report has no clean opinion, and both when they
have an open high or critical finding; with how many risks, services and
customers each is linked to, and the risks that no implemented control reduces.
The loss shown is the expected loss of the linked risks, not the cost of the
failure.

A link says that two items are connected, not that one causes the other, and no
figure depends on it. A shared owner or business unit is not a dependency.

```
riskmesh dependencies                                  # what failed, and what it touches
riskmesh dependencies "Offline backups"                # one item, both ways
riskmesh dependencies "Nordic Cloud A/S" --direct      # only the direct links
```

API: `GET /api/dependencies`, `/api/dependencies/items` and
`/api/dependencies/{id}?max_distance=2`. The desktop application has a
*Dependencies* page under *Risk register*: double-click a row to go on from it.
Its *Drawing* tab draws the same links: the item in the middle, what stands
behind it to the left, what it touches to the right, one column per step.

## Objectives: what the risks threaten

An **objective** is something the organisation must achieve: "keep the citizen
portal available", "deliver meter data to the market on time", "grow sales
10%". It has a criticality (`MISSION_CRITICAL`, `IMPORTANT`, `SUPPORTING`), an
owner, a KPI, optionally a business unit and a target date, the services it is
delivered through, and a tolerance: at most `tolerance_probability` chance per
year of losing more than `tolerance_loss` against it.

A risk threatens an objective when

- it names it (`Risk.objective_ids`), or
- it can disrupt a service the objective is delivered through - directly
  (`Risk.service_ids`) or because it comes from a supplier behind that service,
  also as a fourth party (`Risk.supplier_ids`).

Every report (both engines, inherent and residual) then has `objectives[]`:
per objective the annual loss distribution of exactly the risks that threaten
it (expected loss, P90, P99, TVaR, the loss exceedance curve; in Monte Carlo
with the correlations between them) and whether the tolerance is kept. A
threatening risk counts with its whole loss.

`GET /api/objectives/overview` adds the mapping (which risk, and how) and what
a review would ask: objectives without mapped risks ("is it really
risk-free?"), mission-critical objectives without owner, KPI or tolerance,
objectives outside tolerance, and risks that threaten no objective.

```bash
riskmesh objectives
```

The desktop application and the web app have an *Objectives* page, the risk
forms a "threatens objectives" list, and the Excel workbook an *Objectives*
sheet plus a "Threatens objectives" column on *Risks*.

## Data and calibration: observed events and public benchmarks

Estimates are where a risk analysis starts; data is how it stays honest.

**Observations** are events that actually happened: a date, a category
(`"data breach"`, `"hosting outage"` ...), a count and their total loss, and
a level that follows from what the row names:

| Row names | Level | Counts for risks ... |
|---|---|---|
| a supplier | supplier | that name the supplier, or a supplier that subcontracts to it |
| a business unit | unit | of that unit or a unit above it |
| neither | group | of a top-level unit |

An observation counts for a risk when its category is one of the risk's
`evidence_categories` (or the risk's own category), or when it names the risk.
The period the data covers starts with the first entry of each source (an
incident log kept since January 2025 also says when nothing happened). When
that first entry is one of the risk's own events, it only marks the start and
is not counted: otherwise every window would begin with an event and the rate
would be overstated. Better: state when recording began (`since`).

**Benchmarks** are public figures for organisations like ours, e.g. from a
national statistics office, the data protection authority or an industry
report: events per year and/or a loss range per event, with a source, a year
and a `weight` (how much it counts: years of our own data for the frequency,
events for the loss). RiskMesh does not fetch them: you choose the sources
and how far to trust them. The demo's benchmarks are illustrative, not real
figures.

**Calibration** weighs the three (see `riskmesh/domain/calibration.py`):

- frequency, Poisson-Gamma: the estimate is worth `expert_years` years of
  data (default 2), each benchmark its weight, and our data n events in T
  years; the suggestion is the posterior mean, with a 90% interval and how
  much of it rests on the expert, the benchmarks and the data. A negative
  binomial estimate already states how sure the expert is (its shape), so
  that is the prior instead of `expert_years`;
- loss per event (lognormal P10/P90 estimates), credibility weighting on the
  log scale: the estimate counts as 5 events, a benchmark as its weight, each
  observed loss as one. Other loss shapes are compared, not adjusted.

Observed events happen with the controls in place, so the residual estimate
is calibrated when the risk has one. Nothing changes by itself:
`POST /api/risks/{id}/calibration/apply` (or the button in the GUI and web
app) replaces the estimate and records the basis in the audit log.

**The tail of the loss.** A lognormal fitted to P10 and P90 says nothing
reliable about the 1-in-100 event. With at least 50 observed losses per
event, the calibration also fits a generalised Pareto distribution (GPD) to
how far the largest 20% exceed the smallest of them, the threshold u (peaks
over threshold, maximum likelihood). It shows the shape xi with a 90%
interval (0 is like an exponential tail, above 0 a power law), the fitted P99
and P99.9 per event beside the current estimate's, a 90% interval for that
P99, and whether the observed
tail is heavier, lighter or similar (P99 more than 25% apart). The tail can only
be applied when it rests on at least 30 losses above u, about 150 in all; with
fewer it is shown for guidance. `[calibration] tail_min_exceedances` in
`riskmesh.toml` changes that limit (10 or more). Under 30 the fit, and every
analysis that uses it, says that P99 is more uncertain than it looks, and a
change of the limit is recorded in the audit log. It also warns when xi >= 0.5 (infinite variance) or
xi >= 1 (infinite average: then nothing is suggested). `--apply --tail`
(`"tail": true` in the API) makes the loss a **spliced** distribution: the
calibrated lognormal, cut off at u, for the events below it and the GPD above
it, with the observed share above u:

```json
{"dist": "spliced", "body": {"dist": "lognorm_p10_p90", "p10": 10000, "p90": 200000},
 "threshold": 150000, "tail_share": 0.12, "xi": 0.3, "scale": 80000}
```

Its mean, variance and percentiles are exact, so the analytic engine and
Monte Carlo both use it, and scenarios scale it like any other loss.
The desktop application shows the fit with a risk's calibration on the *Data*
page, where *Apply with fitted tail* applies it.

```bash
riskmesh calibrate                       # every risk with evidence: estimate, data, suggestion
riskmesh calibrate "Database outage"     # the details; --apply to accept, --expert-years 4 to trust it more
riskmesh calibrate "Claims" --apply --tail   # the loss gets the fitted GPD tail (30+ losses above u, about 150 in all)
```

**Calibration in the workflow.** A risk says when its observed events
disagree with its estimate: when the estimate lies outside the calibrated 90%
interval of the frequency, or when the tail fitted to its largest losses is
heavier than its own. The interval includes the estimate itself (worth
`expert_years`, or its own negative binomial), so a few years of data never
flag it, and only events of our own count: benchmarks alone flag nothing. The
calibrated value and its interval are one click away (*Calibration…* on the
risk's profile in the desktop application), and *Data > To review* lists the
risks that wait for a decision; the risk manager's overview counts them, and
a risk owner's shows their own. Nothing changes by itself. Someone decides,
with a reason that goes to the audit log:

- *apply the calibrated value* (`apply_calibration` with `reason`), or
- *keep the estimate*, seen and kept (`keep_estimate`).

Either decision is kept with the risk (`calibration_review`: the decision,
reason, who, when and the events it was based on), and the risk stays off the
list until new events are recorded for it. Calibration counts the
observations: when the incident register or the risk events have incidents
for the risk, the review says how many, since an incident that is not also an
observation is not counted.

```bash
riskmesh calibrate --review              # the risks whose observed events disagree with the estimate
riskmesh calibrate --review --all        # also those decided since their last event
riskmesh calibrate "Phishing" --apply --reason "Five years of the incident log"
riskmesh calibrate "Phishing" --keep "The filter catches most; the estimate is of those that get through"
```

API: `GET /api/calibration/review` (`include_kept=true`),
`GET /api/risks/{id}/calibration/check`, `POST /api/risks/{id}/calibration/keep`
(`{"reason": ...}`), and `reason` in `POST /api/risks/{id}/calibration/apply`.

Load many rows through the Excel workbook: the sheets *Observations* and
*Benchmarks* (a workbook with only those sheets leaves everything else as it
is). API: `/api/observations`, `/api/benchmarks`, `/api/calibration`,
`/api/risks/{id}/calibration`. The desktop application has a *Data* page and
the web app a *Data & Calibration* page.

## Threats, threat actors and weaknesses

A cyber risk can say who could cause it, how, and through which weakness. The
design, and what comes next, is in [docs/THREATS.md](docs/THREATS.md).

- A **threat actor** is who could attack or cause harm: a type (`CRIMINAL`,
  `STATE`, `INSIDER`, `HACKTIVIST`, `COMPETITOR`, `ACCIDENTAL`, `OTHER`), a
  motivation, a capability from 1 to 5, and optionally the MITRE ATT&CK group it
  matches (e.g. `G0034`).
- A **threat** is what could happen, e.g. "Ransomware through phishing": the
  actors behind it and the ATT&CK techniques it uses (e.g. `T1566.001`,
  `T1486`).
- A **weakness** is why it could succeed here, e.g. "No MFA on the VPN": a type
  (`TECHNICAL`, `PROCESS`, `PEOPLE`, `SUPPLIER`, `PHYSICAL`), the assets it is
  on and the CVEs it covers. Open scan findings with those CVEs are shown with
  it. It is not a scan finding itself: those are the vulnerabilities.
- A risk names its threats (`threat_ids`) and weaknesses (`weakness_ids`). A
  control names the ATT&CK mitigations it implements (`attack_mitigation_ids`,
  e.g. `M1032`) and the techniques it stops directly (`technique_ids`).

ATT&CK IDs and CVE numbers are checked by their form and written in capitals.
**No figure changes**: frequencies, losses and closed periods stay as they are.
Everything is in the audit log, backups, exports, sandboxes and the Excel
workbook (sheets *Threat actors*, *Threats* and *Weaknesses*, and columns on
*Risks* and *Controls*).

`riskmesh threats` lists them with their risks, and the cyber risks without a
threat. API: `/api/threat-actors`, `/api/threats`, `/api/weaknesses` (list,
create, read, change, delete) and `GET /api/threats/register`.

**The ATT&CK catalogue.** Download MITRE's own file (e.g.
`enterprise-attack.json` from MITRE's ATT&CK STIX data) and run
`riskmesh reference attack enterprise-attack.json --import`. RiskMesh keeps an
extract of it as reference data (tactics, techniques, mitigations and groups,
with the SHA-256 of MITRE's file), shown and checked first like other reference
data. Each upload is a new version of *MITRE ATT&CK Enterprise*. With a
catalogue, technique names are shown, and IDs in use that it does not have, or
that MITRE has revoked or deprecated (with what replaces them), are listed by
`riskmesh threats` and in `GET /api/threats/register`. Nothing is renamed
automatically. `--out FILE` writes the extract, which can be uploaded through
the API like other reference data.

**Coverage.** `riskmesh threats coverage` (optionally `--unit IT` or
`--category cyber`) shows the techniques the threats on the risks use, which
controls in place stop them (directly, through a parent technique, or through
an ATT&CK mitigation in the catalogue) and the gaps first, ordered by the
expected loss of the risks behind them and grouped by tactic. Partly
implemented controls count as partly. It also lists controls whose techniques
no threat uses, and, for an actor linked to an ATT&CK group, the group's other
techniques as something to consider. `--navigator FILE` (or
`GET /api/threats/coverage/navigator`) writes a layer for MITRE's ATT&CK
Navigator: green covered, yellow partly, red gaps. It changes no figure. The
desktop application's *Threats* page has the registers and the coverage, and
the risk and control dialogs carry the links. The demo data has invented
actors, threats and weaknesses with real ATT&CK IDs, so the coverage has gaps,
partly covered and covered techniques to look at.

ATT&CK is a trademark of The MITRE Corporation. No part of its catalogue is
shipped with RiskMesh.

## KRIs and findings: what is measured

Estimates say what could happen; key risk indicators (KRIs), vulnerability
scans and findings say how things stand. RiskMesh keeps the three together and
lets them move the analysis.

- **Raw archive.** Every imported file is kept exactly as received: a
  vulnerability scan, a findings list or reference data, with its source, date
  and SHA-256.
  The archive is never changed, and the same file cannot be imported twice.
  The audit log records each import by its fingerprint, not its bytes.
- **Vulnerability scans.** Import a CSV export from Qualys, Nessus, OpenVAS,
  Defender or anything else with a host, a title and a severity. A report
  header above the columns is fine, and Qualys severities 1-5, words and CVSS
  scores are all understood. Each vulnerability is followed across scans by
  host and QID/plugin: when it was first found, when it was fixed, and whether
  it came back. A host whose name matches an asset is linked to it. With
  `full_scan`, open vulnerabilities on the scanned hosts that a new scan no
  longer reports are marked fixed, when the same source found them: one scanner
  does not close what another found, so give each its own name in `--source` and
  use the same each time. A scan imported late is read in its place. The register is derived from the archive
  and can be rebuilt from it at any time (`riskmesh vulns rebuild`).
- **Findings.** From audits, ISAE 3402 reports, penetration tests and supplier
  reviews: imported from a list (CSV or Excel) or entered by hand. A finding
  has a severity, a status, due and closing dates, and is mapped to an
  ISO/IEC 27001:2022 Annex A control (`A.8.8`) and/or one of our controls.
  Importing a new version of a list updates the findings with the same
  reference and keeps what you set by hand.
- **KRIs.** Built-in metrics are computed from the data as it stood on any
  date, so every KRI has a monthly trend:

  | Metric | Measures |
  |---|---|
  | `patched_within_days` | % of vulnerabilities (of a severity) fixed within N days |
  | `open_vulnerability_age` | average age of open vulnerabilities |
  | `open_vulnerabilities` | open vulnerabilities of a severity or worse |
  | `open_findings` / `overdue_findings` | open findings, and those past their due date |
  | `finding_recurrence` | % of findings on a control that had a finding before |
  | `manual` | readings you add (e.g. a phishing simulation's click rate) |
  | `known_exploited_open` | open vulnerabilities whose CVE is in CISA's KEV catalogue (counted from the day it was listed) |
  | `expected_exploited` | open vulnerabilities expected to be exploited in the next 30 days: the sum of their EPSS scores |

  **Nothing found is not the same as nothing there.** A KRI about vulnerabilities
  has no value, and the status *no data*, without a scan, or when the newest is
  more than 45 days old; change the limit on the KRI (`max_scan_age`) to fit how
  often you scan. The two last ones also need their catalogue. The KRI says what
  is missing, and the management report names it.

  Green and red thresholds give a status. A KRI can tell about a driver: give
  the driver level at the green and at the red threshold, and the KRI's value
  suggests a level in between. Applying it (`riskmesh kris --apply "<driver>"`)
  changes every risk the driver drives and is recorded with the KRIs as the
  reason.
- **Trend and forecast.** What a KRI's own history says of what comes: a signal
  to look into. No figure depends on it. *Trend and forecast…* on the *KRIs*
  page, or `riskmesh kris --outlook ["<KRI>"]`.
  - *The trend* is a linear regression: the change a month with its 90%
    interval, widened because months resemble the ones before them. From 12
    measurements.
  - *The forecast* (six months, or four quarters) comes with an 80% interval and
    the chance that the KRI is red then. Every method with enough measurements is
    tried on this KRI's past, seeing only what was known at the time: keeping its
    pace, a weighted average and linear regression from 12, a random forest from
    36 and gradient boosting from 48. One is used only when it was at least 5%
    closer than the guess that the KRI stays where it is, by more than chance.
    Otherwise that guess is the forecast. The interval is made of the errors the
    method really made.
  - *Whether incidents follow it*: a Poisson regression of the incidents in a month
    on the KRI the month before, for the risks its driver drives (all incidents
    without a driver). From 24 months and 10 incidents. A relation is not a cause.
  - *Unusual months*: an isolation forest over all KRIs, from two KRIs with 24
    months in common.

  - *A change of level*: when the KRI began to behave differently (CUSUM), also
    when it went back again, and the months it can have been. From 24 months, with 6 on each side.

  A KRI measured by hand counts in the months it was measured; a missing one in
  between is filled in, and it says so. The API is `GET /api/kris/{id}/outlook` and
  `/api/kris/unusual-months`.
- **Time to close.** The average age of what was closed looks too good, because
  the slow ones are still open. *Time to close…* on the *KRIs* and *Findings*
  pages (`riskmesh time-to-close [--findings]`) counts an open one for as long as
  it has been open (Kaplan-Meier) and shows the share closed within 14, 30 and 90
  days with a 95% interval, in all and by severity, and whether those of the last
  half year are closed faster than the earlier ones (log-rank test). From 20; a
  share is shown only while 5 have been followed that long. A vulnerability is
  followed to the last scan that saw it, and is as old as the scan says. One that
  was open already at the first scan counts from that scan: those closed before it
  are not known, and leaving that out would make the early ones look slow.
- **Exploited vulnerabilities.** A scan says how bad a weakness is; CISA's
  catalogue of known exploited vulnerabilities (KEV) and FIRST's daily EPSS
  scores say whether it is being exploited. Upload both as reference data: the
  EPSS file as FIRST publishes it (`epss_scores-YYYY-MM-DD.csv.gz`), of which
  only the scores of the CVEs in your scans are kept, so import it again after
  a scan with new CVEs. A vulnerability with several CVEs has the chance that
  at least one is exploited. `riskmesh vulns exploitable` (and *KRIs >
  Exploited vulnerabilities…*) lists the open ones in KEV first, then by EPSS,
  with the totals; the two KRIs above can move a driver, such as exploitation
  pressure, and with it the frequency of its risks. EPSS gives today's scores
  only, so a KRI's earlier months use them too.

  ```
  riskmesh reference import known_exploited_vulnerabilities.json
  riskmesh reference import epss_scores-2026-12-16.csv.gz
  riskmesh vulns exploitable
  ```

  Or fetch them: `riskmesh reference fetch all` (*Fetch EPSS and KEV* on the
  *Reference data* page, `POST /api/reference-data/fetch/{epss|kev}` for an
  administrator) gets the newest KEV catalogue and EPSS file from where CISA and
  FIRST publish them, or from the addresses in `[reference]` (`epss_url`,
  `kev_url`: an internal mirror, for example), and stores each as a new version
  when it has changed and has no errors; unchanged data is not stored again.
  Https only; the proxy of the environment (`HTTPS_PROXY`) is used. The API
  only fetches from the addresses in the settings. To fetch every night on
  Windows, with the install script's folders:

  ```powershell
  $exe = Join-Path $HOME "RiskMesh\venv\Scripts\riskmesh.exe"
  $cfg = Join-Path $HOME "RiskMesh\data\riskmesh.toml"
  Register-ScheduledTask -TaskName "RiskMesh EPSS and KEV" -Trigger (New-ScheduledTaskTrigger -Daily -At 06:00) -Action (New-ScheduledTaskAction -Execute $exe -Argument "--config `"$cfg`" reference fetch all")
  ```
- **Control failure rates.** Failed tests and findings against a control (by
  the control or its ISO 27001 references) give the share of the time it does
  not work: a Beta-Binomial estimate with a starting point from the control's
  effectiveness rating. A finding counts as a failed check and a partial test
  as half. Stored on the control, the failure rate weakens its effect in
  Decisions: a control that cuts events by 50% but fails 20% of the time cuts
  them by 40%.
- **The risks follow their controls.** When a control was implemented with
  *Implement* (its effect built into its risks), its risks follow it: a new
  failure rate or reduction moves their estimates after controls, and a
  control that is retired, set back to planned or deleted has its effect
  taken out again (all in the audit log). A control marked implemented by
  hand was, presumably, in the expert's mind: `riskmesh residual-check` (and
  the risk manager's to-do list) lists the risks whose estimate after
  controls is more than 25% off what their implemented controls imply, or
  lower than before though no control acts on them.
- **One estimate: before or after the controls?** A risk with a single estimate does
  not say. Until you do, the effect of its implemented controls is not in the
  figures, and the *Decisions* page, the *Analysis* page, the management report and
  `riskmesh residual-check` say so. Choose *Before or after controls…* on the
  *Decisions* page, or `riskmesh residual-check --before "<risk>"` (their effect is
  counted from now on) or `--included "<risk>"` (the estimate was made with them in
  place, and nothing moves). A control added later is asked about again.
- **An estimate the controls contradict is said, or explained.** The value of
  the controls, the investment plan and the management report rest on the
  estimates after controls. While the implemented controls contradict one, they
  name it. When the estimate is right anyway, say why: `riskmesh residual-check
  --explain "<risk>" "<why>"`, *Explain an estimate* on the *Decisions* page or
  `POST /api/risks/{id}/explain-residual`. The reason is kept on the risk and in
  the audit log, is shown in the management report, and holds until the estimate
  or what the controls imply has moved by more than 5%. With `residual_check =
  "require"` in `[audit]`, no period can be closed until each is corrected or
  explained; the default is `"warn"`.

```
riskmesh vulns import qualys-2026-11.csv --source Qualys --date 2026-11-15
riskmesh findings import isae3402-2025.xlsx --type isae3402 --source "ISAE 3402 2025"
riskmesh assurance extract soc2-2025.pdf soc2-2025.json   # a supplier's report: PDF -> draft to review
riskmesh assurance import soc2-2025.json --pdf soc2-2025.pdf
riskmesh kris                      # values, status, trend, suggested driver levels
riskmesh kris --outlook            # trend, forecast and whether incidents follow
riskmesh time-to-close             # share closed within 14, 30 and 90 days
riskmesh compare                   # how often at each supplier, sharing what is known
riskmesh best-sets                 # which planned controls, at each first-year cost
riskmesh failure-rates             # tests and findings per control
```

Suppliers' assurance reports (ISAE 3402, SOC 2) are read from their PDF on
this computer into a draft you review before it is imported, and findings lists
from your own audit are read with their title row, grey closed rows and control
references: see [docs/ASSURANCE.md](docs/ASSURANCE.md).

The web app has a *KRIs & findings* page with the indicators, findings,
vulnerabilities, control failure rates and the archive (each file can be
downloaded as it was received). The API is under `/api/kris`, `/api/findings`,
`/api/vulnerabilities`, `/api/control-failure-rates` and `/api/import-files`.

## Reference data: figures, catalogues and structures

Reference data is JSON files to compare the analysis with. **It is not used in
any calculation**: storing a file changes no risk, estimate, benchmark, scale
or appetite. The type follows from the names at the top of the file, not from
the file name:

| Type | Names | Contains |
|---|---|---|
| External figures | `sources`, `reference_classes` | figures per event with their sources, and the scenarios they fit (`mapping`: `direct`, `proxy`, or `skip` with a reason) |
| CISA KEV | `catalogVersion`, `vulnerabilities` | known exploited vulnerabilities, as published by CISA |
| FIRST EPSS | `epss`, `scores` | the chance of exploitation in 30 days of the CVEs in your scans, made from FIRST's CSV |
| Scenarios | `scenarios` | an id, a title and a description of each |
| Control areas | `areas` | scenarios grouped by area, with ISO/IEC 27001:2022 Annex A references |
| Scenario overlap | `types`, `groups` | the type of each scenario, and groups that may be the same loss |
| Scoring scale | `likelihood`, `consequence`, `levels` | thresholds, and a level for each score |

`tests/test_reference.py` has a small, invented example of each.

- **Checked first.** You see errors, warnings and what changed before anything
  is stored. A file with errors is refused, for example when a source or class
  is unknown, a scenario is in two areas, a score has no level, the KEV count
  does not match, a name is used twice in the same object, or a converted
  amount does not fit the file's exchange rate. Only exactly the file that was
  checked is stored when its SHA-256 from the check is given, as the web app
  and the command line do. The figures are not checked against their sources.
- **Versions.** Files are kept in the raw archive as received. The same type
  and name makes a new version; earlier ones are never changed. The current
  version has the newest data, not the latest upload. KEV and external figures
  can state the date themselves. For the others, give it with the upload
  (otherwise it is today). A wrong date cannot be edited later.
- **What it cannot be used for.** A figure that is only a mean needs a chosen
  and explained spread before it can be a prior. KEV and EPSS say which
  vulnerabilities are exploited somewhere, not how often you are hit.
  A scale does not change the one in `[scoring]`, which also turns ISO 27005
  assessments into amounts.
- **Access.** Editors upload, and everyone who can read the workspace can see
  and download the files. Keep a customer's files in that customer's
  workspace. They are in JSON exports and database backups, but not in Excel
  exports or in the customer's report or workbook.

```
riskmesh reference check figures.json --name "External figures"
riskmesh reference import figures.json --name "External figures" --source "Our analyst"
riskmesh reference list
riskmesh reference show <id>
```

API: `/api/reference-data` (`/preview`, `/import` and `/{id}`). `/import` needs
the `sha256` that `/preview` returned and stores only that file, so nothing is
stored that was not checked first. The desktop application has a *Reference data* page that checks a file, shows
its errors, warnings and changes, and stores exactly the file it checked; the
parked web app has one too.

## Incidents: the reporting clock

An **incident** records when we became aware of it (`detected_at`, local time
`YYYY-MM-DDTHH:MM`), the services it hits (`service_ids`), the suppliers where
it started (`supplier_ids`; every service behind them counts as hit, also
through subcontractors), whether it is significant under NIS2
(`nis2_significant`: true, false or null for not assessed yet), and the risk
that materialised.

From that RiskMesh derives the deadlines:

| To | Deadline |
|---|---|
| CSIRT / authority (NIS2 art. 23, if significant) | early warning 24 h, incident notification 72 h, final report one month after the notification |
| Each affected customer | its contractual `notification_hours` from detection, or "no deadline agreed" |

Customers under DORA get a note: they must classify the incident themselves
and, if it is major, report within 4 hours of classifying it (no later than 24
hours after becoming aware), so they need our information early. Each deadline
is `pending`, `due_soon` (within 12 h), `overdue`, `sent` or `late`. Recording
a notification (`POST /api/incidents/{id}/notifications {"key": ...}`) stamps
the time; the final NIS2 report then counts from the actual notification. A
closed incident stops the clock: anything not sent shows as `not_sent`.

```bash
riskmesh incidents        # open incidents and every deadline not met yet, soonest first
```

The desktop application and the web app have an *Incidents* page with the
register, the next deadlines across all incidents and a "sent now" button per
deadline. Incidents are in the Excel workbook and the audit log. A working aid,
not legal advice: check the national NIS2 rules and the customers' contracts.

## One customer: scoped analysis and extracts

Every analysis can be scoped to one customer instead of a business unit: pass
`unit_id` = `customer:<id>` (CLI: `riskmesh simulate --customer "East Savings Bank"`;
web app: *…or one customer* on the analysis page). The analysis then covers only
the risks that can hit the customer's services, directly or through the
suppliers behind them, with every engine, correlation, driver and objective. It
gives two perspectives:

- **ours** (`customer:<id>`): our loss from the risks to the customer's
  services;
- **theirs** (`customer-own:<id>`, `--their-loss`): the customer's own loss, from
  the outages those risks cause times the customer's
  `own_loss_per_outage_hour`. Risks that take nothing down are left out and
  listed under `scope.left_out`.

Scoped runs are stored and reproducible like any other. The assurance report
shows only the customer's own perspective (expected, P50, P80, P99): ours
includes what we would owe other customers. `GET
/api/customers/{id}/export.xlsx` (`riskmesh excel export file.xlsx --customer
...`) writes a workbook **for the customer**: its own agreement, and names and
basic data of its services, suppliers, risks and controls. It has no people,
costs, loss figures, assessment inputs, causes of incidents, internal ids or
descriptions and notes; the columns are listed in `CUSTOMER_SHEETS`
(`riskmesh/services/excel.py`). Names can reveal something too, so read the
workbook before you send it. It cannot be imported.

To start a separate analysis of a customer, add `--internal-analysis`. That
workbook has everything the analysis needs (estimates, costs, people, incidents,
drivers ...), without what belongs to other customers only, and can be imported
into an empty workspace. It is **internal**: never send it to the customer. It
is only available on the command line.

## Management report

`riskmesh report board.docx` (or `.pptx`, `--language da`, `--unit ID`) writes
what the figures say for management and the board: a summary in sentences, the
key figures with and without controls (rounded, each with its 90% range from
the uncertainty of the estimates), appetite (within, outside or uncertain), the largest risks, the units,
who causes the bad years, the controls worth doing next, the change since the
last closed period and how far the figures can be relied on. Also *Reports >
Management report…* in the desktop application and `GET
/api/reports/management`. See [docs/MANAGEMENT_REPORT.md](docs/MANAGEMENT_REPORT.md).

## Risk register for reading

`riskmesh register register.xlsx` (or `.csv`, `--unit`, `--risk`, `--language da`) writes one row per risk with
its owner, controls, expected loss before and after controls, P50, P80, P90 and scores, all from one stored
run. The total is the run's own, because percentiles cannot be added up. It is for reading: the imports refuse
it. Also *Risks > Risk register…* in the desktop application and `GET /api/register`. See
[docs/RISK_REGISTER.md](docs/RISK_REGISTER.md).

## Customer assurance report

One report per customer, in English or Danish, as a Word document or a page to print or save as PDF
(`GET /api/customers/{id}/report.docx` or `report.html`, `?language=da`; data at `/report`):

- the services we deliver to it (criticality, RTO, RPO) and the suppliers
  behind them, by rank for DORA customers;
- the risks to those services, with how likely each is (1-5 and the chance of
  at least one event a year), and the controls with their latest test, or that
  they have none, and where it was made;
- the open findings on those controls, services and suppliers, and what the
  suppliers' own auditors say: opinion, controls with deviations, and what the
  report does not cover;
- what it does not show: how many other controls and open findings there are;
- our expected penalty exposure to the customer from outages (expected,
  1 in 10, 1 in 100), and the customer's own loss from outages if its loss per
  outage hour is set;
- our objectives for those services;
- incidents in the last 12 months that hit the customer, and whether we
  notified it in time;
- open points: what a review of the chain or the contract would flag, told
  from the customer's side.

It has no figure that depends on other customers: no expected loss or level of
a risk, no total of our loss and no objective's tolerance, since each of them
includes what we would owe other customers that use the same services, and no
counts of other customers.

The footer carries the audit chain entry the report was made from, the latest
closed reporting period and a SHA-256 fingerprint of the report's content, so
the copy a customer holds can be checked against what we issued. Everything
in it is visible to the customer: decide whether internal figures such as
objectives and planned controls belong in what you send.

```bash
riskmesh third-party report "East Savings Bank" report.docx --language da
riskmesh third-party report "East Savings Bank" report.html
```

In the desktop application: *Third parties*, choose a customer, *Customer report…*. In the web app: Third
parties → a customer → *Assurance report*.

### A customer that fetches its own report

A customer can fetch its report itself, with a token that opens that report and nothing else. The customer
never gets figures nobody has read: the report above is calculated from the data as it is now, so what the
customer fetches is a copy that somebody read and released.

1. **Prepare a draft.** The report as it is now is stored. It does not change when the data does.
2. **Read it**, exactly as the customer gets it.
3. **Release it** (administrators). With segregation of duties it must be someone other than the one who prepared
   it. The customer can fetch it from then on, until a newer one is released.
4. **Give the customer a token** (administrators). It is shown once and lasts at most 366 days.

In the desktop application: *Customer report…*, then *Customer's own access…*. On the command line:

```powershell
riskmesh third-party release prepare "East Savings Bank"
riskmesh third-party release read "East Savings Bank" --file draft.docx --language da
riskmesh third-party release publish "East Savings Bank"
riskmesh third-party token create "East Savings Bank" --name "Their security team" --days 180
```

The customer sends the token as `Authorization: Bearer <token>` to `/api/customer-report` (data),
`/api/customer-report.html?language=da` or `/api/customer-report.docx?language=da`. A workspace other than the
default is named with `?workspace=<id>`. A browser cannot send the token by itself, so the customer needs a program
or a script:

```powershell
Invoke-WebRequest https://risk.example.com/api/customer-report.docx?language=da -Headers @{ Authorization = "Bearer $token" } -OutFile report.docx
```

- **A mistake:** `release withdraw … --reason "…"`. The customer then gets nothing until another report is released,
  not the one before it. A copy it already has stays with it.
- **The audit log** has each draft, release and withdrawal, each token made and revoked, and the first time a token
  fetches a release. `riskmesh audit verify` finds a report or a token that was changed outside RiskMesh.
- **Only with a login:** with `[auth] mode = "none"` these addresses answer 404, and in a sandbox nothing is released.
- **Deleting a customer** revokes its tokens. Tokens are not in a backup: make new ones after a restore.
- **From the internet:** let the proxy in front pass only `/api/customer-report`, `/api/customer-report.html` and
  `/api/customer-report.docx` from outside. Then the customers' way in is not also a way to the login page.

### Your logo on reports, workbooks and charts

Name a PNG or JPEG file (at most 1 MB and 4000 pixels a side) in
`riskmesh.toml`; a relative path is relative to that file:

```toml
[branding]
logo = "our-logo.png"

[workspaces.acme]
logo = "acme-logo.png"   # replaces [branding] logo in this workspace; "" = none
```

The logo then appears at the top of the customer assurance report (inside the
page, so it stays one file you can save or print), on the *Read me* sheet of
the Excel workbooks (the full export, the customer workbook and the DORA
extract) and, through `GET /api/branding/logo` (404 when none is set), on the
web app's charts. A workspace without its own `logo` uses `[branding]`.
RiskMesh checks the file when it loads the configuration and reads it again
each time it is used, so a new logo needs no restart; a file that has since
become unusable is left out (and logged) rather than stopping a report. The
logo is not part of the report's content, so it does not change its
fingerprint. Only the configuration names the file; no request can.

## DORA: what a financial customer's register needs from us

A financial entity's register of information covers its ICT providers and the
chain behind them. For a customer we are rank 1, our suppliers rank 2 and
their subcontractors rank 3 and beyond. `GET /api/customers/{id}/dora`
(and `/dora.xlsx`) collects it per customer:

- the provider (us): the top company unit's `lei` and `country`;
- the services the customer uses, with `ict_service_type`, criticality,
  RTO/RPO and `data_locations`;
- every provider in the chain with LEI or company number, country, ultimate
  parent, data locations, certifications and exit plan (sheet *Providers
  (B_05.01)*), and who serves whom per service (*Supply chain (B_05.02)*);
- the contract terms and the last 12 months' incidents that hit the customer;
- `gaps`: what is still missing (an LEI, a country, a service type ...).

LEIs are checked (ISO 17442 check digits). The workbook follows the register
templates but is not the regulatory file format: it is the basis the customer
reports from. Check the columns against the current EBA taxonomy.

```bash
riskmesh third-party dora "East Savings Bank" --xlsx dora-east.xlsx
```

In the web app the customer's dependency panel (Third parties) shows the
chain, the gaps and a download button for DORA customers; the desktop
application has *DORA register extract…* on the Third parties page.

## Risk appetite and correlation

### Correlation: bad years that come together

Two risks can share a cause: the same attackers, a shared platform, an
economic downturn. A **correlation** (`risk_a_id`, `risk_b_id`, `coefficient`
from -0.99 to 0.99, `rationale`) says how strongly their bad years tend to
coincide (0.1-0.3 weak, 0.3-0.6 moderate, above 0.6 strong; negative means
one tends to be good when the other is bad).

**A correlation comes on top of the drivers.** Risks of the same varying
driver (see *Drivers*) already have bad years together. A correlation adds
dependence to that, between the risks' own bad luck; it never removes what the
drivers give, and a coefficient of 0 leaves the risks as with their drivers
alone.

The Monte Carlo engine simulates every risk on its own as before, with its
drivers' shock in each year, and then reorders the simulated years of the
correlated risks (Iman & Conover, a Gaussian copula on ranks). A risk with a
varying driver is only reordered among years in which its driver multiplier is
almost the same (at most 1,000 years that differ by at most 2%), so

- each risk keeps exactly its own distribution and expected loss,
- each loss stays in a year with almost the same driver shock, so the
  dependence of the drivers is kept. A risk with several drivers is sorted by
  the multiplier of its expected loss: that, and its correlation with the
  drivers' other risks, are kept, but how it splits into frequency and loss per
  event can differ within a stratum (with frequency on one driver and loss on
  another, by a factor of 10 or more),
- risks that are in no correlation are not touched, and risks without a
  varying driver are reordered as before (among all the years),
- the total gets a heavier tail.

How close this comes: with a coefficient of 0 the total of driven risks agrees
with the drivers alone within the simulation's own noise. Against an
independent calculation of exactly this meaning (chains, a full matrix with a
negative coefficient, several drivers, frequency and loss sensitivities,
Bernoulli and negative binomial risks), P50-P99 of the total agreed within the
noise of 1 million years (0.1-0.2%), and TVaR within 0.4%. A correlation can
only act among the years of a stratum, so with few years it is weaker than its
coefficient: with 10,000 years percentiles of a correlated pair were about 1%
off, with 1,000 years several percent. In a driver's most extreme years
(roughly the worst 0.1-1%) the strata are small and a correlation adds less:
with a weak driver and 0.3 between ten risks, TVaR came out 0.4% too low.

**Before `monte_carlo-3` and `closing-3`** the years of a correlated risk were
reordered among all the years. That removed the dependence a shared varying
driver gives, even with a coefficient of 0.01: with ten risks of one strong
driver (a factor 2.5 in a bad year) and 0.01 between neighbours, P99 of the
total came out 47% too low. Ordinary Monte Carlo analyses had this since
drivers came in, and periods closed with `closing-1` or `closing-2` too (see
*Periods closed with `closing-1` or `closing-2`*). Only sums were affected, not
each risk's own figures or any expected loss, and only where a correlated risk
had a varying driver. In the demo, four risks have both.

Pairwise estimates do not always fit together (A~B and B~C strong, A~C strongly
negative); then the nearest consistent set is used and the report says
`"adjusted": true`. The report's `correlation.pairs` also shows the correlation
of the simulated annual losses (`achieved`), drivers included. It is lower than
the coefficient when a risk has many loss-free years, since those zeros tie,
and higher when the two risks share a driver.

The analytic engine adds up independent risks. With correlations set it still
calculates, but the report carries
`"correlation": {"applied": false, ...}` and the GUI and web app say so and
offer Monte Carlo. With `vary_drivers` (the `full` mode) it includes the same
copula exactly where it can, through common factors (see *Drivers that vary,
without simulation*), and then says `"applied": true`.

### Tail dependence: the t-copula and tail stress

The Gaussian copula links correlated risks less in the very worst years than
practice suggests: the further out in the tail, the more their worst years
come apart. Two options put more of them together, on top of the same
coefficients, without changing any risk's own losses:

- **t-copula** with `degrees_of_freedom` (2-100, default 4): each year, the
  scores of a group of correlated risks are divided by one common random scale,
  so a bad year is bad for all of them. The fewer the degrees of freedom, the
  stronger; with 0.5 and 4, a quarter of one risk's very worst years are also
  the other's (the Gaussian copula: none).
- **Tail stress** (0-1): in 10% of the years every correlation of a group moves
  that part of the way towards 1 (0.5 with a stress of 0.4 becomes 0.7).

```toml
[analysis]
copula = "t"             # gaussian (the default) | t
degrees_of_freedom = 4
tail_stress = 0.2
```

The same with `riskmesh --copula t --df 4 --tail-stress 0.2 simulate ...` (any
command), `PUT /api/analysis/copula` (admin; until the server restarts) and
*Calculation > Tail dependence…* in the desktop application (this session).
Monte Carlo and closings apply them as they reorder the years. The analytic
engine with dependence integrates them out too (the t-copula's scale is one
more dimension, the stressed years a second set of levels); where it cannot
within 800 levels, the figures are simulated and the note says why. The report
says which copula was used (`correlation.copula`), and so do `riskmesh bounds`
and the model card. The Gaussian copula without stress stays the default and
gives exactly the figures it gave before; a run with another copula records it
in its settings and is never reused for another, and closed periods keep their
figures. The degrees of freedom and the stress are assumptions, not estimates:
compare with the Gaussian copula before relying on either (docs/MODEL.md,
section 6).

### Risk appetite: a tolerance curve

An **appetite** is a set of points "at most this chance per year of losing more
than this amount", for the whole organisation or for one business unit
including its sub-units:

```json
{"name": "Group risk appetite",
 "points": [{"loss": 1000000, "probability": 0.25}, {"loss": 5000000, "probability": 0.05},
            {"loss": 20000000, "probability": 0.005}],
 "statement": "Losing more than 5m at most once in 20 years"}
```

A larger loss cannot be accepted more often than a smaller one. Every report
(both engines, inherent and residual) checks each appetite in its scope against
the loss exceedance curve of that scope. `appetite[]` gives per point the
accepted and the actual chance, whether it is `breached`, and the curve itself
for plotting. A report for one unit only includes the appetites for that unit
or units below it.

```bash
riskmesh portfolio                        # correlations and appetites
riskmesh simulate --engine monte_carlo    # ... with "Appetite: ... within / OUTSIDE"
```

API: `/api/correlations` and `/api/appetites` (CRUD). The desktop application
has an *Appetite* page, and the web app an *Appetite & Correlation* page. Each
appetite is shown as its tolerance curve over the curve with controls, with a
table of accepted vs actual chances. The *Analysis* pages draw the appetite on
the loss exceedance curve. Correlations and appetites are part of the Excel
workbook (sheets *Correlations* and *Appetite*, tolerance written as
`1000000 @ 25%; 5000000 @ 5%`), the JSON export and the audit log.

Both are inputs to a stored run's fingerprint only when set, so runs made before
they existed stay valid. Changing a correlation or an appetite marks runs as
"data changed". Deleting a risk deletes its correlations. Deleting a unit deletes
its appetite, so it never silently becomes organisation-wide.

## Audit trail (tamper-evident)

Every change made through RiskMesh appends one entry per affected entity:

| Field | Meaning |
|---|---|
| `seq` | 1, 2, 3, ... without gaps |
| `user_id` | the logged-in user; without login `[user] name` or `anonymous` (API), the login name or `--user` (CLI, GUI), with the login name added when it is another: `Anna (login abc123)` |
| `source` | `api`, `cli`, or `import:<file>:sha256:<hash of the imported content>` |
| `reason` | why: `X-Change-Reason` header (URL-encoded) or `--reason` |
| `correlation_id` | the request's id: the caller's `X-Correlation-ID` (or the trace id of a W3C `traceparent`), else a new one, sent back in the answer. A sync has one id, which it sends to ContractMesh and AssuranceMesh, so one action can be followed in all three logs |
| `on_behalf_of` | whom a calling application says it acts for (`X-On-Behalf-Of`): recorded as its statement, never a right. A sync names the person who runs it to the others |
| `changes` | field-level `{field: [before, after]}` |
| `state_hash` | SHA-256 of the entity after the change |
| `prev_hash`, `hash` | SHA-256 chain: each entry's hash covers all its fields and the previous hash |

`GET /api/audit-log/verify` or `riskmesh audit verify` checks that

* no entry was altered, removed, inserted or reordered (hash chain and `seq`), and
* the stored data equals the last audited state of every entity, i.e. nothing
  was changed, added or deleted directly in the database.

With the SQL backend the database refuses `UPDATE` and `DELETE` on the audit
table (triggers on SQLite; one on PostgreSQL, both tested in CI).
The JSON and Neo4j backends cannot block edits, but `verify` detects them.

`verify` also says what it cannot show: without anchors (below), or for the
entries after the newest anchor, a removal of the newest entries leaves an
intact chain. It then says *NOT PROVEN* and notes how many entries are not
covered. For a scheduled job the exit code tells them apart: 0 intact and
shown to be complete, 3 nothing wrong found but not proven, 2 failed. An API
key in the storage that the log does not know, or that was changed since it
was issued, is an error too.

The log also records what is not data: a `SETTINGS` entry with the first
change made under other settings than before (scales, copula, segregation,
anchoring, the program's version and build), a `RESTORE` entry when a backup
is restored, and a `SYNC` entry for each fetch from ContractMesh or
AssuranceMesh. `riskmesh audit log` and `GET /api/audit-log` filter by user
(`--by`), action, and days (`--since`, `--until`).

### Evidence and segregation of duties

A control test's recorded result (passed, failed, partial) is evidence:
changing or deleting it needs a reason (the *Reason* field of the dialog, the
`X-Change-Reason` header in the API), also when it would disappear with its
control. So does deleting a finding or an acceptance. Neither a result nor the
closing of a finding can be dated in the future. A test also says who did it,
how, on how many items, how many failed, and where the evidence is.

With `segregation_of_duties = true` in `[audit]` a second person is needed:

- who records a test result cannot change or delete it;
- who records a finding cannot close, accept or delete it, nor create it closed;
- who records an acceptance is not the one who accepts, and for our own
  acceptances the risk's owner does not accept their own risk;
- who prepared a period's figures cannot close it, who closed it cannot reopen
  it, and who reopened it cannot close it again. If the closer's account was
  made by the one who prepared the figures, the period says so.

The rules hold on every way in: the applications, the API, the workbook and
imports that add to the data. They do not stop an administrator who makes a
second account; the log and the remark show it. It is off by default, because it needs more than one
user. Without a login, two names stated on the same computer login count as one
person; turn login on (`[auth] mode`) for names that have been checked.

### Anchors: proof from outside the chain

The chain alone cannot reveal that its *newest* entries were removed. An
**anchor** fixes "entry #n had hash H" in two independent ways (configure one
or both in `[audit]`):

* **Signature** (hybrid: Ed25519 and ML-DSA-65): `riskmesh audit keygen`
  creates a key; set `signing_key`. Keep the key file away from the database. The key is written
  as a new file readable only by you (on Linux and macOS), never through a
  symbolic link, and an existing key is only replaced with `--force`.
* **RFC 3161 time stamp**: set `tsa_url` (e.g. `https://freetsa.org/tsr` or a
  qualified EU/Danish TSA). It must be an https address: plain http is refused
  when the settings are loaded, except for a TSA on this computer
  (`localhost` or a loopback address). Only the chain-head hash is sent. The authority's
  signature cannot be back-dated, so this is the stronger proof; it can be
  checked independently with `openssl ts -verify`.

An anchor is stored in the same database as the chain, so whoever can write
that database can also store a key or a time-stamp certificate of their own
next to a signature of their own. What says which key and which authority are
the real ones must therefore live **outside the database**, in `[audit]`:

* `trusted_keys`: the full fingerprints (64 hex digits) of the signing keys you
  accept. `keygen` and `riskmesh audit anchors` print them. Your own
  `signing_key` is always trusted; list the fingerprint where the key file is
  not available, e.g. on the machine that only verifies.
* `tsa_ca_file`: a PEM file with the CA certificate(s) of your time-stamp
  authority. A time stamp must then be signed by a time-stamping certificate
  that leads to one of them; one that does not is refused when the anchor is
  made.

`verify` always checks the signatures, the time stamp's own signature, its
signed attributes and certificate, and that the stored time is the stamped
one. Without `trusted_keys` or `tsa_ca_file` it can only show that an anchor
is consistent in itself, not who made it, and it says so with a warning.
Revocation of the authority's certificate (CRL/OCSP) is not checked.

Each signed anchor records its signature algorithm (`signature_algorithm`),
and the algorithm is part of the signed statement, so it cannot be changed or
removed without `verify` failing. Anchors made before the field existed have
none and are verified as Ed25519. An algorithm this RiskMesh does not know is
an error, never skipped.

New keys are **hybrid**: an Ed25519 key and an ML-DSA-65 key (the
post-quantum signature standard, FIPS 204) in one file, and each anchor is
signed by both (`ed25519+ml-dsa-65`). Both signatures must hold, so an anchor
stays sound as long as either algorithm is unbroken, also once a quantum
computer can forge Ed25519. The fingerprint names the pair. Once an anchor is
signed hybrid, a later anchor signed with Ed25519 alone is reported as a
downgrade. An Ed25519 key made before still works and its anchors still
verify; to move to hybrid, run `keygen` for a new key and add its fingerprint
to `trusted_keys` next to the old one. ML-DSA needs `cryptography` 48 or newer
with OpenSSL 3.5 or newer (the wheels on PyPI have it); without it, `keygen`
says so, and a hybrid anchor is reported as not checkable, never passed.

Each anchor is also held against the `ANCHOR` entry that made it, which keeps
the anchor's fingerprint. `verify` therefore reports an anchor whose record
was deleted, one that was emptied or changed afterwards, one that is not in
the audit log at all, an anchor with neither a signature nor a time stamp, and
a `key_id` that is not that of the stored key. Anchors made before the entry
kept the fingerprint are held to the entry's anchored entry and hash. Someone
who can rewrite the whole chain can also remove the `ANCHOR` entry: only a copy
of the anchors kept outside the database stops that:

```
riskmesh audit anchors --export anchors.json   # keep it where the database's writers cannot change it
riskmesh audit verify --against anchors.json   # the log must contain every anchor in the copy
```

A backup that lacks anchors the storage has is older than they are, or was
rewritten. `restore --force` refuses it unless you add `--accept-lost-anchors`,
which the log records.

Anchors are made with `riskmesh audit anchor` / `POST /api/audit-log/anchor`
and automatically when a period is closed. Where users sign in (`[auth] mode`),
a period cannot be closed without one, until anchoring is set up;
`[audit] require_anchor` overrides that. `verify` then also reports removed
newest entries, anchors signed by a key that is not trusted, and time stamps
that are unsigned, from an authority that is not trusted, or for another hash.
`riskmesh demo` and `reset_all()` start a new chain.

## Excel workbook

All data can be downloaded as one Excel workbook, edited and uploaded again;
with no data yet the download is an empty template.

* One sheet per kind of data (organisation, people, assets, suppliers,
  services, customers, risks, controls, insurance, risk events, control tests) and a
  *Read me* sheet that explains the columns.
* References are names (with drop-down lists); the ID column keeps the link
  to stored rows, and an ID can be used wherever a name is not unique. Lists
  are separated by `;`, yes/no columns take yes or no.
* A frequency is either *events per year* or *chance per year %*; a
  distribution is a model (`lognormal`, `pert`, `triangular`, `uniform`,
  `fixed`) and its numbers (low P10 / high P90, min / most likely / max, or
  fixed). Numbers may be typed as `250000`, `250.000` or `2,5`.
* Upload checks the whole workbook first and reports every problem with sheet,
  row and column. A preview shows what would be created, changed or removed
  before anything is stored; the import itself is recorded in the audit log
  with the workbook's SHA-256.
* Merge (default, editors) adds and updates rows and keeps everything else.
  Replace (administrators) also deletes stored rows that are missing from a
  sheet. Sheets removed from the workbook are never touched.

```bash
riskmesh excel export riskmesh.xlsx
riskmesh excel import riskmesh.xlsx --dry-run     # only show what would change
riskmesh excel import riskmesh.xlsx               # shows the changes and asks before storing
```

API: `GET /api/export.xlsx`, `POST /api/import.xlsx?dry_run=true&replace=false`
with the file as the request body. The desktop application has *Import from
Excel* and *Export to Excel* in the File menu, the web app an *Excel workbook*
page.

## Periods and reporting

Closing a period freezes its figures. They are calculated first, which can take
minutes; then the period is closed:

```powershell
py -m riskmesh period prepare         # optional: calculate now, close later
py -m riskmesh period close 2026-Q4 --note "Q4 risk assessment"   # also 2026-11 or 2026
py -m riskmesh period compare 2026-Q3 2026-Q4
py -m riskmesh period trend --metric p99
py -m riskmesh period export facts.csv
py -m riskmesh period accuracy        # closed figures that may be inaccurate (read-only)
py -m riskmesh period backtest 2025   # the forecast tested against the year after it (read-only)
py -m riskmesh period transitions 2025-Q3 2025-Q4   # moves between heat-map levels (read-only)
py -m riskmesh period transitions --type quarter   # every consecutive pair of closed quarters
```

Closing writes a flat **fact table** for the total, every business unit (incl.
sub-units), every category and every risk - expected loss with and without
controls, P50/P90/P99/TVaR, 1-5 scores, number of controls, recorded events and
actual losses in the period - records the facts' SHA-256 in the audit trail (so
`verify` detects later edits) and anchors the chain if configured. The figures
come from a stored run ("Period 2026-Q4"). Reopening (admin,
`riskmesh period reopen 2026-Q4 --reason "..."`) needs a reason and does not
delete what was reported: the facts, the model card and who closed it are kept
as an earlier version of the period (`versions`; `period_facts(key,
version=1)`), `verify` checks that they are unchanged, and the reason is in the
audit log.

A period that has not begun cannot be closed. Closing one before it has ended,
or more than two months after, needs a reason (the note), and the period is
marked with it, since the figures are those of the day it is closed. The 1-5
scales are kept with the period; a comparison of two periods says when they
were changed in between, and when a period was reopened.

### Backtesting the forecast

`riskmesh period backtest 2025` (API `GET /api/reports/backtest?period=2025`)
tests a closed period's forecast against what happened in the **year after the
period's end**, so the forecast was made before the events it is tested
against. It uses the figures after controls of the run the period was closed
with. The incidents are those of the incident register that name the risk that
materialised (*Risk that materialised* in the desktop application), with the
date they were detected and their financial impact, and the risk events of type
incident (the desktop application's *Risk events* page; not near misses or audit
findings). An incident in both, on the same
risk and day, counts once, with the register's amount when it has one; the
*From* column shows where each risk's incidents come from. Register incidents
that name no risk are not counted, and a note says how many there are. Until
that year is over it only shows what has happened so far.

* **Risks with an incident.** Each risk had, according to the forecast, a
  probability p of at least one loss event in the year. The number of risks
  that had an incident is compared with the Poisson-binomial distribution of
  those probabilities: expected count, 90% interval and a two-sided p-value.
* **Risks with a loss over their P90 / P99**, as in a backtest of value at
  risk: under the forecast that happens with probability 10% (1%) for each
  risk, or with the probability of any loss when the percentile is 0.
* The **Brier score** of the probabilities, a **calibration table** (risks
  given 10-30% had an incident how often?) and where the actual total loss
  lies in the forecast (below P50, P50-P90, P90-P99 or above P99).
* Risks that had incidents but were not in the forecast are listed: the
  register did not foresee them.

The tests assume independent risks; correlated risks make clusters of
incidents more likely than the test allows. With few risks or rare events they
can only find large errors, and the output says so. Losses are not tested when
the data has been converted to another currency since the period was closed.

The desktop application shows both the backtest and the transitions (below) on
its *Forecast checks* page.

### Transitions between heat-map levels

`riskmesh period transitions A B` (API `GET /api/reports/transitions?a=A&b=B`)
counts how the risks moved between the five levels of the 5x5 heat map (the
score likelihood x impact, after controls; `--inherent` for before) from one
closed period to another, with new and removed risks, and lists the risks
that got worse or better. With `--type quarter` (or year, month;
`period_type=` in the API) the moves of every consecutive pair of closed
periods of that type are added up, and the risks whose scores and expected
losses were exactly the same in every period are listed: estimates that never
change may not have been reviewed. It uses the frozen figures of the periods.

### How closed figures are calculated (`closing-4`)

Nobody chooses an engine, the number of years or the random numbers for a
closing. The method is fixed, and every period shows which one was used.

* **Monte Carlo gives P50-P99 and TVaR**, with the correlations between risks
  and the drivers' year-to-year variation; the correlations come on top of the
  drivers (see *Correlation*). The analytic engine, used before `closing-1`,
  cannot apply them: on the demo its P99 is about 8% lower.
  Expected losses and scores are calculated as before.
* **All years count together.** The years are simulated in blocks of 100,000:
  1 million years before and 1 million after controls, and then 2 and at most 5
  million of each while a figure that must be accepted (see below) is uncertain.
  P90 is the smallest simulated loss that at least 90% of all the years do not
  exceed; the same goes for the other percentiles. It is always a loss that was
  simulated, never a value between two. The analytic engine uses the same
  definition. It is exact for the simulated years: only the years around each
  percentile are kept, but if one were outside them, the calculation would stop
  instead of guessing. TVaR is the mean of exactly the worst 1% of the years.
  The mean, standard deviation, maximum and exceedance curve are also those of
  all the years. The random numbers are the same in every period, so a risk that
  has not changed has the same events.
* **Uncertainty of every figure.** P50, P80, P90, P95 and P99 have a 99.9%
  interval, for the total, each unit and each risk, before and after controls. It
  comes from the ranks of the years and assumes nothing about the losses, so it
  also holds where the losses jump: with a 10% chance of losing exactly 1
  million, P90 is 0 or 1 million by chance, and its interval is 0 to 1 million.
  The level covers all the times a closing looks at the figures. Reordering
  correlated risks makes the years of their sum depend on each other, so there
  the interval is the wider of that one and one from the differences between the
  blocks, which is approximate. A limit can be unknown. TVaR has an approximate
  interval from the blocks; its upper limit can be above the largest possible
  loss. The intervals are only about the simulation, not about whether the
  estimates are right, and each holds on its own: among thousands of figures, a
  few will miss.
* **When a figure is uncertain.** A percentile is uncertain if a limit is
  unknown, or more than about 3.6% from it (where the curve is smooth, this is a
  standard error of 1%). A percentile of 0 is only certain if the interval is
  exactly 0 to 0. TVaR is uncertain if a limit is more than 10% away, or if the
  largest year alone is more than 5% of the sum of the worst 1%.
* **Which uncertain figures stop a closing.** P99 of the total and every unit,
  before and after controls, and P50 and P90 of the total after controls. An
  administrator can accept exactly those figures, of exactly that calculation,
  with a reason. It is kept with the run and in the audit log, and each period
  needs its own acceptance. All other uncertain figures are only marked,
  because they are common: an ordinary risk with a chance of exactly 10% always
  has an uncertain P90. More years do not help close to a jump.
* **Where uncertainty is shown.** Comparisons mark an uncertain P99, trends and
  the CSV every simulated figure of the period, and the list of periods the
  number of uncertain figures. The desktop app, the command line and the API
  show them too. For periods closed with the analytic engine or `closing-1` it
  is *not known*, except for figures that were accepted as uncertain. The SQL
  views (`v_period_...`) have the figures without their uncertainty, so use
  the CSV when it matters.
* **The two engines must agree.** A separate simulation without correlations
  and driver variation is compared with the analytic engine: P50, P90 and P99 of
  the total and every unit, before and after controls. If they disagree, the
  period cannot be closed, and nobody can override that. While the analytic
  engine is as accurate as it promises, at most 1 closing in 10,000 is stopped
  by chance. The comparison does not find everything. It cannot see errors in
  the correlations, the driver variation or TVaR (they have their own reference
  tests), errors in both engines, or small errors. On the demo it found figures
  that were 5% too low; for P99, or where the curve is flat, an error of 5% can
  be missed. Errors of 13-15% were found in all tests.
* **Prepare, then close.** Preparing runs in the background, changes no period
  and lets others work. Only one heavy closing calculation, a preparation or a
  recalculation of a closing's run, runs at a time: one for each storage, and
  one for each API server, whatever the number of workspaces. Another one is
  refused (409 or 503) instead of waiting in a queue. Servers with different
  storages do not know about each other. The calculation can be stopped within a
  block and stops with the server. One whose process was killed can be started
  again after 15 minutes without a sign of life. Closing is quick. It needs a
  calculation that fits the data, method and package versions (RiskMesh,
  Python, numpy and scipy) as they are at that moment. Otherwise it must be
  prepared again. One preparation can be used for several periods while nothing
  changes. Recalculating a closing's run needs an administrator in the API and
  the desktop app, and changes no period or run. Its result is shown until
  the next preparation or recalculation. The command line has no such check of
  its own: whoever can run it against the storage can do it.
* **Limits.** At most 20,000 expected events a year in all and 1,000 risks, both
  before and after controls. Busy risks are simulated some years at a time, so
  they take time but not memory. Above a limit, the message says what can be
  done, such as describing the busiest risks by their loss in a whole year. Risks
  and units that the analytic engine cannot calculate cannot be closed either.
  The closing stops with an explanation.

**After insurance.** With insurance in force, a closed period also keeps the
total and every unit net of it: the expected loss, P99 and TVaR (`eal_net`,
`p99_net`, `tvar99_net`), and the year's `premium`, which is not part of the
losses. They come from the same simulated years as the gross figures, with the
correlations and the drivers. What a policy pays in a year is shared among the
units by what their risks had recovered under it, so the units add up to the
total. (A report on one unit applies a policy's annual terms to that unit's risks
alone, so it can differ.) Uncertain net figures are marked, but do not have to be
accepted. The gross figures are the same as with `closing-3`. Periods closed
before `closing-4` have no net figures.

**Time and memory.** Measured on a desktop PC (Intel i7-10700KF, 8 cores). Other
tests ran beside some of these, so treat the times as a guide. Memory is the
peak of the whole process, measured by Windows; a server needs its other memory
too. *Every stage* is with a test portfolio made so that some P99s stay uncertain.

| Portfolio | Years before and after controls (each) | Time | Memory |
|---|---|---|---|
| 200 risks | 1 million | 1.5 minutes | 0.5 GB |
| 200 risks, every stage | 5 million | 5 minutes | 0.6 GB |
| 1,000 risks | 1 million | 7 minutes | 1.2 GB |
| 1,000 risks, every stage | 5 million | 24 minutes | 1.4 GB |
| 1 risk, 2,900 events a year | 1 million | 5 minutes | 0.2 GB |
| 1 risk, 10,000 events a year | 1 million | 18 minutes | 0.2 GB |
| 1 risk, 20,000 events a year | 1 million | 35 minutes | 0.2 GB |
| 3 risks, 19,990 events a year, with a driver and a correlation | 1 million | 37 minutes | 0.3 GB |

The table was measured with `closing-2`. With `closing-3`, the 200 risks took
85 seconds, and 90 seconds when the 20 correlated risks also had drivers
(`closing-2`: 85 seconds), with the same memory.

A portfolio near 20,000 events a year that needs every stage was not measured.
It simulates five times as many years, so expect up to about 3 hours. Nor was one
near both limits. The longest time without a sign of life was 7.4 seconds, with
1,000 risks.

```powershell
py -m riskmesh period close 2026-Q4 --accept 12 --reason "Accepted by the risk committee on 1 December"
```

(`12` is the number of the run whose uncertain figures are accepted.) In the API,
`POST /api/periods/{key}/prepare` starts the calculation and answers at once,
`GET /api/periods/{key}/preparation` shows how far it is, the figures that must
be accepted (`uncertain`, with the limits `low` and `high`, which can be null)
and the other uncertain ones (`also_uncertain`). `POST /api/periods/{key}/close`
closes the period. **This is a change for API clients:** closing without a
calculation that fits gives 409 instead of calculating. To accept uncertain
figures, send `{"accept": {"run_id": ..., "figures": [...], "reason": ...}}`.

`POST /api/runs/{id}/reproduce` of a **closing's** run is also new for clients.
It needs an administrator (403), starts in the background and answers 202; `GET
/api/runs/{id}/reproduction` shows how far it is and the result. If the run
cannot be recalculated, for example because the data has changed, it answers 200
with the reason at once. Other runs work as before.

**Earlier periods are not changed.** Comparing a period closed with the analytic
engine with one closed with `closing-1` or later splits the change in P99
of the total, units and risks in two: the change in the **risk** (both periods by
the analytic engine) and the change of **method**. Each of these closings keeps
its analytic figures for this. If the earlier period was closed with an older
version of that engine, the first part also contains errors that were corrected
since, and they cannot be separated. Trends, the list of periods and the CSV
show the method of each period. In the `v_periods` view, `engine` is `analytic`
or `closing`.

**Periods closed with `closing-1`.** It used the average of the blocks'
percentiles. Where the curve is smooth that makes little difference. At a jump,
or where the curve is flat, the figure could be an amount that cannot occur: with
a 10% chance of losing exactly 1 million, P90 became for example 500,000,
somewhere between 0 and 1 million. Only P99 of the total and units was checked,
so P50, P80 and P90, and every figure of single risks, were never marked as
uncertain. Its TVaR was also an average of blocks. Periods closed with it keep
their figures. `riskmesh period accuracy` lists them with the signs that can
still be seen, and what cannot be decided from what was stored. It only reads,
and no signs is not a guarantee. Do not reopen these periods to correct them
(see *Figures from before `analytic-3`*). A comparison of two closing methods
does not split the change in P99: both include the correlations and the
drivers, so real changes in those would look like a change of method.

**Periods closed with `closing-1` or `closing-2` with correlations and
drivers.** Both reordered a correlated risk among all the years, which removed
the dependence that its varying drivers gave with the other risks of those
drivers (see *Correlation*). Where a correlated risk had a varying driver, P50-P99
and TVaR of the total, and of units that contain it with other risks of the
same driver, may be too low; each risk's own figures and all expected losses
are not affected. On the demo it made no difference that could be seen: on
the same data, P99 of the total after controls was 6.64 million with both
`closing-2` and `closing-3`. With ten risks of one strong driver and weak
correlations between them it was 47% too low. The run does not store the
drivers. `riskmesh period accuracy` lists these
periods with the correlated risks that have a varying driver; if the drivers
have changed since the period was closed (the audit log shows it), it says
that this cannot be decided. It only reads. Do not reopen these periods to
correct them. A comparison with such a period says so in its note.

The comparison of two periods explains the change in expected annual loss
after controls as a **bridge**: new risks, removed risks, changed estimates
(inherent loss of continuing risks) and the change in control effect; plus a
risk-by-risk table and heat-map moves. The web app has a *Reports* page
(trend, waterfall, comparison) and the desktop app a *Reports* tab.

**Power BI / Excel.** With the SQL backend these read-only views are always
up to date: `v_periods`, `v_period_total`, `v_period_unit`,
`v_period_category`, `v_period_risk`. They do not show which figures are
uncertain; the CSV does. Connect Power BI to the database with a
read-only user, or use the CSV from `GET /api/reports/facts.csv` /
`riskmesh period export`.

```powershell
py -m riskmesh --reason "annual review" import --merge backup.json
py -m riskmesh audit log --limit 10
py -m riskmesh audit verify
```

## Connecting the Lovable front end

The web app should call this API instead of connecting to Neo4j from the
browser. Main endpoints (all under `/api`, full list at `/docs`, which is off when there is a login unless `[api] docs = true`):

| Page | Endpoint |
|---|---|
| Dashboard | `GET /api/dashboard` |
| Organisation chart, risk overview | `GET /api/business-units/risk-summary`, `GET /api/business-units/tree` |
| Risks | `GET/POST /api/risks`, `PATCH/DELETE /api/risks/{id}` (includes derived `scores`) |
| Controls, control events | `/api/controls`, `/api/control-events` |
| Risk events | `/api/risk-events` |
| Audit log | `GET /api/audit-log` |
| Assets, persons | `/api/assets`, `/api/persons` |
| Advanced analytics | `POST /api/simulations`, `POST /api/simulations/compare`, `POST /api/simulations/tail` |
| Closing a period | `POST /api/periods/{key}/prepare`, `GET /api/periods/{key}/preparation`, `POST /api/periods/{key}/close` |
| Recalculating a closing's run (administrators) | `POST /api/runs/{id}/reproduce`, `GET /api/runs/{id}/reproduction` |
| Import/Export, Excel upload | `GET /api/export`, `POST /api/import?replace=false` |
| Form values | `GET /api/meta` |

The web front end (Lovable) lives in https://github.com/mfalck/riskmesh-web. It
is parked for now (see *Clients* at the top); the API is unchanged for it.

Start the API with the app's origin allowed:

```powershell
$env:RISKMESH_CORS_ORIGINS = "https://doserman.lovable.app"
py -m riskmesh serve
```

For use by others, host the API (see *Running a server*) and turn on login.

## Users, roles and login

Set `[auth] mode` in `riskmesh.toml` (or `RISKMESH_AUTH_MODE`):

| mode | |
|---|---|
| `none` | no login (default): for one person on their own machine; the API is open to anyone who can reach it |
| `local` | RiskMesh accounts with passwords (scrypt-hashed) |
| `oidc` | single sign-on via Microsoft Entra ID or any OpenID Connect provider |
| `local+oidc` | both |

Without login and without an API key, the API protects itself against web pages
the user visits. It only answers requests for `localhost` or a loopback address
(and the names in `[api] allowed_hosts`), so a page that points its own domain
at 127.0.0.1 (DNS rebinding) gets HTTP 421. A change (POST, PUT, PATCH,
DELETE) that a browser sends from another site gets HTTP 403 unless that site is
in `[api] cors_origins`. Programs that send no `Origin` header, such as the CLI,
curl and scripts, are not affected.

Each entry in `cors_origins` (and `RISKMESH_CORS_ORIGINS`) must be an origin as
browsers send it: `http` or `https`, a host and an optional port, such as
`https://app.example.com` or `http://localhost:8080`. A trailing slash is
dropped. `"*"`, a path, a query or a fragment is refused when the settings are
loaded, because `"*"` would let every web site call the API.

Roles: **viewer** (see everything, run analyses), **editor** (also change
risks, controls, events, assets, organisation), **admin** (also users, API
tokens, and replacing all data on import). There is always at least one admin.

```powershell
py -m riskmesh users create-admin martin        # asks for a password
py -m riskmesh --user martin users create anna --role editor
py -m riskmesh --user martin users token reportbot --name "Power BI"   # API token for scripts, shown once
```

**The command line signs in too.** With login on, `riskmesh` asks for the
password of the user in `--user` (default: `[user] name`, or the computer's login
name). Scripts put an API token in the environment variable `RISKMESH_TOKEN`
instead, and so do users of single sign-on; a password is never given on the
command line. The audit log records that user alone, and the roles are those of
the API: a viewer can see and calculate, an editor can change, and users, backups,
closing periods and replacing all data need an administrator. Everyone can change
their own password. Only while there is no active administrator can `users
create-admin` and `restore` be used without a login.

The desktop app and the command line work directly on the storage. So the login
decides who is recorded and what these programs allow. It does not stop somebody
who can change the configuration or open the database or data file by other means:
keep those from people who should not have that access, and let them use the API.
For the same reason, a lost password of the only administrator is reset by the one
who runs the server, with login off for that one command; it is then recorded with
the computer's login name:

```powershell
$env:RISKMESH_AUTH_MODE = "none"; py -m riskmesh users password martin; Remove-Item Env:RISKMESH_AUTH_MODE
```

Clients send `Authorization: Bearer <token>`: a login session from
`POST /api/auth/login` (expires after `session_hours`) or an API token. The
audit log records the authenticated user, by name and by id - a client can no
longer choose the name, and a name given to a new user later is not mixed up
with the earlier one. Admins manage users in the web app (*Users*) or via
`/api/users`.

*Sign-ins are logged* to the `riskmesh.security` log: who, from which address,
and whether it worked, for passwords and single sign-on, and every request
refused for a missing login or role. Passwords, tokens and request bodies are
never in it. Send it to your log system; `riskmesh serve` writes it to standard
error.

*A misspelt setting stops RiskMesh.* A key in `riskmesh.toml` that RiskMesh does
not know is refused with its place and the key that was probably meant, so a
typo cannot leave login off.

*Guessing passwords* is limited to 5 wrong ones per user and address in a minute,
and in 15 minutes to 50 per user (from any address) and 100 per address. All
workers of a server count together; several servers each have their own count.
Behind a reverse proxy, set `FORWARDED_ALLOW_IPS` to the proxy's address, or all
users count as one address. Never set it to `*` when others can reach the API
directly: they could then choose their own address.

*API tokens* expire after a year unless something else is chosen (`--days 0` or
`"days": null` = never); tokens made earlier are not changed. A password change
ends the sessions, but not the API tokens. It says how many still work; end them
too if someone else may have had access (`users password NAME --revoke-tokens`,
or `"revoke_api_tokens": true`). A new username may not differ from another only
in capital letters.

**Single sign-on (Entra ID).** Register an app in Entra ID with the redirect
URI `https://<your-api>/api/auth/oidc/callback`, create app roles
`RiskMesh.Admin`, `RiskMesh.Editor`, `RiskMesh.Viewer`, assign them, and fill
in `[auth.oidc]` (issuer `https://login.microsoftonline.com/<tenant>/v2.0`,
`client_id`, the client secret in `RISKMESH_OIDC_CLIENT_SECRET`,
`frontend_url`). Users are created on first sign-in and their role follows the
claims on every login. RiskMesh does not learn when the provider closes a user,
so a single sign-on session lasts 8 hours (`[auth.oidc] session_hours`) and such
a user's API tokens at most 30 days; deactivate the user in RiskMesh to end them
at once. The API handles the code exchange (with PKCE), so the
client secret never reaches the browser.

The issuer must be an https address; plain http is only accepted for a
provider on the same computer, e.g. a Keycloak for development. The provider's
metadata (`/.well-known/openid-configuration`) is used only if it names exactly
the configured issuer (a trailing slash aside) and all its addresses (sign-in,
token, keys) are https; otherwise single sign-on stops with an error and the
log says why. The log never contains the provider's answers, only the HTTP
status and the OAuth error code (such as `invalid_grant`).

A sign-in can only be completed in the browser and the tab that started it. It is
kept in a cookie, so it works with any number of workers, but the web app must use
the same API address as `redirect_uri` (`127.0.0.1` and `localhost` are different
addresses). Use https for both: the cookie is better protected then. Update the API
before the web app; single sign-on does not work with a new web app and an old API.

**Desktop app.** With login enabled it asks for a local account. It works
directly on the database, so its login decides who is recorded and what the
window allows; it is not a barrier for someone who can open the database file.
Single-sign-on accounts are for the web app.

## Running a server

```powershell
copy .env.example .env      # set POSTGRES_PASSWORD, RISKMESH_DB_PASSWORD and RISKMESH_ADMIN_PASSWORD
docker compose up -d --build
```

New to Docker? [docs/DOCKER.md](docs/DOCKER.md) goes step by step from
installing it on Windows or Linux to a test installation with TLS in front and
a first security scan.

This starts PostgreSQL, the API (two worker processes, login on, first admin
from `RISKMESH_ADMIN_USER`/`RISKMESH_ADMIN_PASSWORD`) and a daily `pg_dump`
into `./backups`. The admin password is only used while there are no users,
but it stays in the container's environment (`docker inspect` shows it): after
the first login, change the password in RiskMesh, so the one in `.env` no
longer opens anything. Extra settings go in `./config/riskmesh.toml`. The API can only
be reached from the same computer unless `RISKMESH_BIND` says otherwise.

`riskmesh serve` refuses to listen on anything but this computer (`127.0.0.1`,
`::1`, `localhost`) while login is off and no API key is set, because anyone who
could reach it could read and change everything. This includes the Docker image,
which listens on `0.0.0.0` inside its container. If a reverse proxy in front does
the login, set `RISKMESH_ALLOW_OPEN=1`; it then starts with a warning. Starting
uvicorn yourself bypasses this check.

**Limits.** Analyses run in two threads per worker and other figures in four, so
they do not stop other requests. At most 40 in each group (15 per user) can run or
wait; more get HTTP 503. A simulation can have up to 20 million events per risk,
300 million in all, and 100 million years times risks. Requests can be up to 2 MB,
uploaded files 20 MB (reference data 5 MB) and a JSON import 200 MB. A workbook can be up to 100 MB
unpacked, with 100,000 rows and 300 columns per sheet, and a CSV file 200,000 rows,
300 columns and 5 million cells; a row that is far too wide is refused before it is
built. The command line and the desktop app read a file only up to the same limits
(20 MB for CSV and Excel files, 200 MB for a JSON import, 5 MB for reference data),
and a file that is too large is refused before it is read as CSV or Excel.
The structure of a workbook is also checked, without loading it into memory first.
A JSON file to import or restore (API, command line or desktop app) must be UTF-8
with one value per name: a name used twice in the same object is refused, since
one of its values would be lost. Numbers must be finite everywhere: NaN, Infinity
and numbers too large for a float are refused (HTTP 422), in a file and in a form.
Imports and other changes still run one at a time in each worker, so a large import
delays that worker's other requests. If the data changes during an analysis, it is
run again, so a stored run always fits its data.

**The database role.** The API does not log in to PostgreSQL as the superuser
the image creates (`riskmesh`), but as `riskmesh_app`: it owns RiskMesh's
tables, and can create no roles or databases, nor run commands on the database
server. The audit log is the exception: it belongs to the superuser, and
`riskmesh_app` can only read it and add to it. The one-off service `db-setup`
(`docker/db-setup.sh`) sets this up before the API starts, on every `up`, and
`db-protect` runs the same script after the API has made its tables; the
superuser is only used by them and by the backups. **A setup from before this**
needs `RISKMESH_DB_PASSWORD` in `.env`; the next `docker compose up -d` then
moves the existing tables to the new role.

**Packages.** The image has exactly the packages in `requirements.lock`, checked
against their checksums. CoreMesh is not on PyPI, so it is always taken by the address
and checksum of its GitHub release, never by name. Images and CI actions are locked too. Locked versions get
no security updates by themselves: take in Dependabot's proposals, run
`python tools/lock.py` regularly, and let CI build and test the result. CI also
looks up every locked version in the OSV database of known vulnerabilities
(`tools/check_packages.py`), checks each one's licence against an allowed list and
keeps a software bill of materials (CycloneDX, the `sbom` artifact of each run;
`tools/sbom.py`), and scans the commits it is given for keys and tokens
(`tools/check_secrets.py`); any of them fails the build. It also scans the built
image, operating-system packages included, with Grype and fails on a high or
critical vulnerability that has a fix. The package and image checks also run
every Monday, so a vulnerability found later is reported even when nothing is
pushed.

**Releases.** Pushing a version tag (`v1.0.0`, the version in `pyproject.toml`)
makes a draft GitHub release with the wheel and source package, two software
bills of materials in CycloneDX format (the Python packages from
`requirements.lock`, made by `tools/sbom.py`, and the whole image, made by
Syft) and `SHA256SUMS`. Look at it and publish it yourself; nothing is sent to
PyPI or a container registry.

**Backups.** A backup is only saved once `pg_dump` has succeeded and the file is
complete. Backups older than 30 days are deleted, but only after a new one has
succeeded, and the newest 7 complete ones are always kept. A failed backup is
tried again every hour, and `docker compose ps` shows the backup service as
unhealthy after 26 hours without a successful one: monitor that. Check regularly
that a backup can be restored (it uses a temporary database, not your data):

```powershell
docker compose run --rm backup once
docker compose run --rm backup check
```

Only the file's owner (root in the container) can read the backups, because they
contain password hashes. They are not encrypted: also keep encrypted copies
somewhere else, as these are on the same server as the database.

Put a TLS-terminating reverse proxy (Caddy, nginx, Azure App Gateway, ...) in
front before exposing it to the internet. Let the web server that hosts the web
app send `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff`; the API
sends its own security headers.

**Several users at once.** With the SQL backend any number of API workers,
desktop apps and CLI sessions can work on the same database: every change runs
in one transaction that holds the database's write lock, so data and the audit
chain stay consistent (tested with parallel processes on SQLite and
PostgreSQL). The JSON file backend is for one process: a second one gets a
clear "in use" error instead of overwriting changes.

**Upgrades.** On start-up the SQL backend creates new tables and adds new
columns automatically and records the schema version; a database written by a
newer RiskMesh is refused. Data in JSON files and Neo4j picks up new fields
with their defaults.

**Backups.** Besides database dumps:

```powershell
py -m riskmesh backup riskmesh-backup.json      # data, audit trail, runs, users (no logins or API keys)
py -m riskmesh restore riskmesh-backup.json     # into empty storage; verifies the audit chain
```

A RiskMesh backup can be restored on a different backend (e.g. JSON to
PostgreSQL) with the audit chain intact. It contains password hashes: keep it
as confidential as the database. Login sessions and API keys are not restored,
also not from older backups that contain them: after a restore users log in
again, and scripts need new API keys (`riskmesh users token`). The audit trail
cannot vouch for a stored token, so one added to an edited backup would
otherwise work. Database dumps (`pg_dump`) still contain the token hashes.
Analysis runs are verified like the data: a run whose figures were changed, or
one that is not in the audit trail, is not restored (runs made before version
1.0 did not record their state and are not checked). `backup` writes the file
whole or not at all, never through a symbolic link.

`restore` checks the whole backup before it keeps anything: its format, its
checksum, the audit chain, the data against the chain and the head the backup
names. A backup that fails is refused and the storage is left as it was (also
with `--force`). The checksum alone proves nothing, since whoever rewrites a
backup can compute it again. To recover a system whose own verification
already failed, `--accept-failed-verification` restores such a backup anyway
and reports what failed.

## License

Apache License 2.0 - see [LICENSE](LICENSE) and [NOTICE](NOTICE).
