# RiskMesh roadmap

RiskMesh follows a few principles, after Graeme Keith (Stochastic):
risk management should be **actionable** (decisions are built into the model),
**causal** (it predicts the effect of interventions), **stochastic** (risks are
uncertainties) and **simple, but adequate** (granularity aligned to decisions,
empirically adequate). Every item below is checked against them.

## Where we are (version 1, on main)

- Quantified risks with two engines: an exact analytic engine and Monte Carlo. Every run is reproducible through the run register and its fingerprint.
- Assessment methods as plugins: quantitative, ISO/IEC 27005 (likelihood x consequence 1-5) and FAIR.
- Portfolio view: correlations, drivers (common causes with what-if and tornado), scenarios, risk appetite and objectives with tolerances.
- Decisions: what each control is worth, investment plans within a budget, and controls that work through drivers.
- Data: observations and public benchmarks calibrate the estimates with Bayesian updating.
- Third parties: suppliers and fourth parties, common-shock outages, stress tests, the DORA register extract and the customer assurance report.
- An organisation that changes: permanent department numbers, history with effective dates, splits and mergers, the organisation on any date, trends on the old or current structure, and matrix dimensions where a risk counts once in each total.
- Governance: tamper-evident audit trail, signed anchors, closed reporting periods, roles, SSO and the incident register with NIS2 deadlines.
- Clients: the desktop application (primary), the CLI and the REST API, plus the Excel workbook for bulk data. The web app is parked in its own repository.
- Checking the forecasts: backtests of closed periods against the incidents that followed, transition matrices between heat-map levels, the concentration of the bad years, and a generalised Pareto tail fitted to observed losses.
- Sandboxes: temporary analyses of a workspace in storage of their own, marked in every report, with chosen results moved back after a preview.
- Dependence without simulation where it can be integrated out: drivers that vary from year to year, and correlations written as common factors (conditional FFT), with exact tail contributions. Monte Carlo covers the rest, with stratified draws and honest error margins. Pages are exact while browsing and full for reports, and the server prepares the full figures in the background.

## Version 1 - done

Built in this order:

1. **Better numbers**
   - P80 in all reports, with P50 and P80 as the headline figures. P99 and TVaR move to the tail section and appetite. The percentiles shown are configurable.
   - A negative binomial frequency: a Poisson whose rate is itself uncertain. Experts can give a range of events per year, and calibration suggests it directly from the Poisson-Gamma posterior.
   - ISO 27005 uses Poisson by default. It keeps P(at least one event) per level and allows repeats. Bernoulli remains an option, and stored assessments keep their method version.
   - NIS2 significance: a per-event threshold (amount, outage hours), giving the expected significant incidents per year and the chance of at least one. This links to the incident register.
2. **Customer scope**
   - Run an analysis for exactly one customer's part of the graph: its services, the suppliers behind them, and the risks to them.
   - Two perspectives: our loss at the customer, and the customer's own loss per outage hour.
   - Extracts for that customer only: the report with the analysis figures, and an Excel workbook for the customer (its agreement and basic data only). The internal data for a separate analysis is a separate workbook on the command line.
3. **Split `RiskService`**
   - Turn the mixins into explicit application services per area: organisation and risks, third parties, portfolio, decisions, evidence, incidents, reporting and admin.
   - Then make mypy blocking in CI.
4. **Workspaces**
   - Independent analyses with watertight separation, one repository (file, database or schema) per workspace, e.g. per consulting engagement.
   - Workspace switch in the clients, and user access per workspace.
   - No tenant column inside a shared database.
5. **KRIs and findings**
   - Import vulnerability scans (e.g. Qualys CSV) and findings lists (audit, ISAE 3402, penetration tests) into an immutable raw archive: one file per import, with source, date and id.
   - KRIs with trends, such as critical patches within 14 days, age of open critical vulnerabilities and finding recurrence.
   - KRIs suggest driver levels, and findings mapped to ISO 27001 controls give control failure rates.

## Before version 1 was released - done

**A security review of the whole program: the server, web app, desktop app, CLI and installation - done.** No critical or high findings are open; what was accepted, and what was not covered, is in [SECURITY.md](SECURITY.md#security-review-before-version-1). An independent penetration test is still recommended.

- **Scope.** The review starts with a short threat model (what must be protected, from whom, and what RiskMesh does not protect against) and covers one named commit. Later changes to the areas below are reviewed again before the release.
- **What is reviewed**
  - Access: login, sessions, API tokens, single sign-on, roles on every API call, and limits on login attempts.
  - Separation: workspaces, and everything that leaves the system. Every extract and report for a customer is checked to contain only what it should.
  - Files and input: Excel, CSV and JSON imports (size, zip bombs, spreadsheet formulas in exports), text shown in the web app and in HTML reports, and file names.
  - Integrity: the audit trail, anchors and signing keys, closed periods, the organisation's history, the raw archive, and backup and restore.
  - Data: database access and least privilege, secrets, encryption in transit and at rest, personal data, and what ends up in logs and error messages.
  - Operation: safe defaults (login is off by default), CORS and HTTP headers, the Docker image, and the load a single request can cause.
  - Supply chain: known vulnerabilities in Python and npm packages, locked versions, a software bill of materials (SBOM), the CI workflow's permissions, and secrets in the git history.
- **How.** Manual code review and tests of misuse, with automated checks (static analysis, dependencies and secrets) that stay in CI. Each finding gets a severity, a way to reproduce it and, once fixed, a test that fails without the fix.
- **Done when** no critical or high findings are open, and any others are fixed or accepted in writing with a reason. SECURITY.md describes how to report a vulnerability, the supported versions and a secure setup.
- **Independence.** A review by those who built the program, including with AI, does not replace an independent one. An external penetration test is recommended before RiskMesh holds real customer data or is reachable from the internet.

**The calculations corrected and checked against independent ones.** A first check found that the core engine agrees with an independent simulation, and the following to correct before version 1:

- **FAIR - corrected in method version 2.** Version 1 could overstate the expected loss (8 times in one example) and understate the tail. Stored assessments keep their figures until they are updated, and are shown with the old and new figures side by side. No installation used method version 1 for real data, so there are no affected assessments to go through. An installation that did would have to go through them and the decisions based on them.
- **Changes to risks assessed with a method - corrected.** Implementing a control on an ISO 27005 or FAIR risk used to lose its effect. It is now a visible adjustment on top of the method's figures, a new assessment needs a decision about the adjustments, and calibrations and changed estimates are refused instead of lost. No installation ran the old code with real data, so there are no lost effects to decide. An installation that did would have to decide each lost effect found in the audit log, and check risks where a calibration or an edit in a form may have been lost, because those are not listed. Editing a method's inputs in the web and desktop forms is part of *Methods, part 2*.
- **Closing method `closing-2`.** `closing-1` averaged the percentiles of blocks of years. At a jump in the losses this gave amounts that cannot occur, without a warning. It also refused portfolios above about 3,000 events a year, and let viewers start heavy recalculations. `closing-2` uses all the years together, gives every percentile an interval, and allows 20,000 events a year. Periods closed with `closing-1` keep their figures, and `riskmesh period accuracy` lists the signs that can still be seen. Which uncertain figures must be accepted before closing is decided: P99 of the total and every unit, before and after controls, and P50 and P90 of the total after controls (see the README).
- **Closing method `closing-3`.** `closing-1` and `closing-2`, and ordinary Monte Carlo since drivers came in, reordered a correlated risk among all the years, which removed the dependence that a shared varying driver gives: with weak correlations between risks of one strong driver, P99 of the total came out up to 47% too low. A correlation now comes on top of the drivers: a risk is only reordered among years with almost the same driver shock. Periods closed before keep their figures, and `riskmesh period accuracy` lists those whose correlated risks had a varying driver.
- **The web app and `closing-3` - done.** Closed periods include the correlations and the drivers' year-to-year variation, and each period shows its method (see the README). The web app closes a period in the two steps (prepare in the background, then close), shows uncertain figures with their intervals (and where a limit is not known), lets administrators accept exactly those with a reason, and shows the method, the uncertain figures and the acceptances of each closed period. Recalculating a closing's run is offered to administrators only and is followed in the background. Analyses outside closing still use the engine that is chosen, and the pages with dependence show the API's note on what their figures include or leave out.
- **P50/P80 as input - done.** Experts can give P50 and P80 (or other percentiles, optionally with a minimum below which no event costs anything) for the loss of one event, with the fitted curve, its mean and its P99 shown at once, because the tail is an assumption that two points cannot confirm. P50/P80 of a whole year's loss is a different kind of input: it does not say how often events happen or what one costs, so it is never treated as the loss of one event.
- **Reference cases with known answers - done** (`tests/test_known_answers.py`, see the README). They found two things, both corrected: the analytic engine's percentiles with a driver that varies a narrow loss (P99 was 15% low in the case; now split as finely as the risk needs, `conditional-3`), and Monte Carlo's TVaR and percentiles where many years have the same loss (now the worst 1% exactly and never an amount between two years, `worst-share-1`).
- **A document that explains the model from the estimate to the total - done** ([docs/MODEL.md](docs/MODEL.md)): the year, the estimates, controls, drivers, outages, dependence, the figures, the engines and closing, with the assumptions, limitations, verification and versions.

**Realistic demo data - done** (`riskmesh demo --dataset demo-history`, see the README), for people to explore and for testing.

- A fictional organisation with a coherent story over 2-3 years: departments that are split and merged, suppliers and customers, risks assessed with different methods, controls and tests, incidents and near misses, scans, findings, KRIs with trends, and closed periods. It includes problems to find, such as a risk above appetite, an overdue finding and a supplier that many services depend on.
- Everything is invented: no real companies, people, domains, addresses or vulnerabilities at a named organisation. It is clearly marked as demo data in every client and report, and kept in its own workspace so it is never mixed with real data.
- The estimates state their reasoning, and any public figures their source. They are examples, not benchmarks to copy. The data is the same every time it is made, with dates relative to the day it is loaded, so it does not go out of date.
- A small set for tests, the full story, and a large set (e.g. 500 risks) for measuring performance. A guided tour shows what to look at.

## Next

1. **Temporary, independent analyses (sandboxes)** - design in [docs/SANDBOXES.md](docs/SANDBOXES.md).
   Done: making them (empty, a copy, or chosen units), the register in the workspace, access with its users,
   expiry, archiving and deleting, in the API, CLI and web app, the mark in every report and file name, and moving
   results back with a preview (see the README), and the threat model in SECURITY.md. The desktop app
   makes, opens, extends, archives and deletes them and moves results back too.
   - Run a risk analysis that is marked as not affecting the overall picture: a project, an acquisition target, a proposed change or a workshop's what-if.
   - Start it empty or as a copy of the main analysis (or part of it). Changes in it never touch the main analysis: not its data, reports, closed periods, appetite, KRIs or audit trail.
   - Clearly marked in every client and report as "temporary - not part of the overall risk picture", with an owner, a purpose and an expiry date. It is archived or deleted when done.
   - Optionally move chosen results (e.g. risks or controls) into the main analysis afterwards. The move is recorded in the main audit trail, with the sandbox as its source.
   - Built on workspaces: a sandbox is a temporary workspace of its own, not a flag inside the main data, so the separation stays watertight.
2. **Databases: MySQL alongside PostgreSQL**
   - Today: PostgreSQL is supported and tested in CI, next to SQLite, JSON files and Neo4j.
   - Add MySQL on the same terms: an install extra, the full test suite against a real server in CI, and a documented setup. Decide whether MariaDB is supported too.
   - The same guarantees as on PostgreSQL: one writer at a time for the audit chain, database protection of the audit log, and room for large archived files (MySQL's plain TEXT stops at 64 KB).
   - PostgreSQL: a guide for production use (backup, restore, upgrades and least-privilege database users), and a tested way to move data between backends with the audit trail intact.
3. **Translated user interface** - the desktop application is done: English and Danish, chosen in the configuration or per person, the texts in a language file per language, and a CI check that the application shows no text without a translation. Left: messages from the service (errors and notes) are still English, numbers and dates follow the Danish form whatever the language, and reports in the reader's language.
   - Today: the texts are in English and written directly in the code, while the web app formats numbers the Danish way.
   - Buttons, menus, forms, messages and help texts in the desktop and web apps come from language files. English and Danish first; a new language needs a file, not code.
   - The language is chosen per user, with a default in the configuration. Dates and numbers follow the chosen locale.
   - Reports, such as the customer assurance report, can be made in the reader's language, independently of the user's.
   - Stored values, API fields and the audit trail are not translated, so data and fingerprints do not depend on the language. Excel files can be read back whatever language they were exported in.
   - CI checks that no translation is missing.
4. **Currency**
   - Today: `[scoring] currency` can be set (default DKK), but nothing uses it. Amounts are shown without a currency.
   - The currency (e.g. DKK, EUR, USD, as ISO 4217 codes) is set per workspace and shown with every amount in all clients, reports and exports. Periods and runs record the currency they were made in.
   - Changing the label never converts amounts. A conversion is a separate, audited action with a stated rate and date, and it covers everything in money, including the impact bands, the NIS2 threshold and appetite. Closed periods stay as reported.
   - Defaults that depend on the currency, such as the NIS2 threshold (EUR 500,000) and the impact bands, must be confirmed when the currency is chosen.
   - Later, if needed: entering single amounts in another currency with the rate and its source. Exchange-rate uncertainty would be modelled as a driver.
5. **Risk assessments in and out of Excel**
   - Today: all data can be exported to, and imported from, a workbook in RiskMesh's own layout. It is made for editing data, so it has the inputs but not the results. Closed periods are available as CSV and, with the SQL backend, as read-only views for Power BI. `riskmesh assess` analyses a sheet of three-point estimates as FAIR assessments in a workspace of its own.
   - **In - done** ([docs/SHEET_IMPORT.md](docs/SHEET_IMPORT.md)): the sheet as it is, columns recognised or chosen and saved, a preview, the file archived, each risk traced to its row, levels converted only on a confirmed scale, scores and colours kept as drafts, and a template to send out. Left: text levels, and several events per row. The plan as it was:
   - **In: upload existing assessment sheets as they are.** Choose the sheet and match its columns to RiskMesh's fields. The mapping can be saved and used again for the same template.
   - Before anything is stored, a preview shows new and changed risks, possible duplicates, unknown departments and owners, and every row that cannot be read. Departments are matched by number first, then by name.
   - The file goes into the raw archive with its SHA-256, and each risk can be traced to its file, sheet and row. A new version of a sheet updates the same risks and keeps what the sheet does not contain.
   - A 1-5 score is not a number of events or an amount. It is only converted on a scale that has been chosen and confirmed (e.g. the ISO 27005 method), and the risk is marked as converted from a score until someone has assessed it. A colour or a combined score (e.g. "12") is never converted, because it does not say what the likelihood and the consequence were. Such risks are kept as drafts outside the analysis until they are assessed.
   - A simple template for those who only assess risks, with a few columns, drop-down lists and help texts. It can be limited to one department, so it can be sent out and uploaded again.
   - **Out: a readable risk register.** For the whole organisation, a department or chosen risks: a description, owner, controls, inherent and residual expected loss, P50, P80 and P90, and the 1-5 score. It also has the date, the currency, the run and its fingerprint, so the figures can be traced and reproduced. It says that percentiles cannot be added up. It is for reading: figures changed in it are not imported. The person exporting sees what is included, and each export is recorded in the audit trail.
   - **Where reporting tools take over.** RiskMesh does the calculations and delivers finished, traceable figures. Dashboards, layout and combining with other data belong in a reporting tool such as Power BI. RiskMesh supplies it with documented, stable data (the views, CSV and API), also for current figures and not only closed periods. It does not get its own report designer, and reporting tools do not recalculate the risk figures.

6. **Use of reference data**
   - Today: external figures, the KEV catalogue, scenarios, control areas, overlap and scoring scales can be checked, uploaded and kept as versions. They are not used in any calculation.
   - **Show it with the risks.** A risk gets a scenario id, because a category would link a figure to too many risks. It then shows its external figures, control area and possible overlaps. Vulnerabilities in the KEV catalogue are marked, and a KRI can count them. An older scale can be shown next to RiskMesh's own. Scenarios can become drafts, which stay outside the analysis until they have been assessed.
   - **Priors.** A person approves each one for each risk, with the figure and its version, the link (direct or by proxy), the spread, the weight and the reason. Figures before and after are shown first. A mean is never used as a median, and a spread is never made up. Scenarios that were skipped on purpose stay skipped.
   - The approval asks whether the expert already used the figure, so it does not count twice. The same source used for several risks is not independent evidence.
   - An approved prior stays on its version until someone approves a newer one. The estimate only changes when someone also applies the suggestion. The audit trail records both.
   - Overlaps are never merged automatically, and KEV is never used as a frequency.

7. **The risk model: risks, events and consequences**
   - Today: a risk is the record in the register (owner, unit). It can have several kinds of events under it, each with its own frequency and loss per event, independent of each other; the risk's figures are derived from them, and a risk without events is its own single event. It can have its own place in each matrix dimension, e.g. where a line unit and a project meet, and counts once in every total. Tail contributions show which risks, units and categories cause the bad years, and `riskmesh approx` approximates the total and each category from their exact mean and variance (lognormal and gamma), beside Monte Carlo. `riskmesh heatmap` and `GET /api/heatmap` give the quantitative heat map: each risk by expected events a year and loss per event on log scales, with lines of equal expected annual loss, and a version with each risk's TVaR contribution as y. Consequences that are not money are stated on stored scales (a description per level, an amount rising by a fixed factor), and reports show their expected annual amount beside the economic loss and the total including both. A dimension can place accountability; each risk then has one owner in it, and `riskmesh owners` shows the risks with none or with several.
   - Done in this item: several consequences per event (added per event), controls on chosen events (combined as 1 - product, scaled by the share of the time they work and, for a control partly in place, counting only the rest), and estimates of today with the figures before controls derived.
   - **Still to do:** events for risks assessed with a method (e.g. a FAIR assessment per event), grouping the rows of `riskmesh assess` into risks with events, and the period a consequence's losses are counted over.
   - **Consequences that are not money**, further: per kind of event once events have their own consequences, and in the closed periods' figures.
   - **Risks that may describe the same loss.** Shown from the overlap reference data, so the register stays without double counting. It needs the scenario id on risks (item 6).
   - **What the model does not cover.** Uncertainties that act through prices and parameters (market prices, inflation, interest rates) do not add up like losses from events. They can be in the register for ownership and reporting, marked as outside the calculation and modelled elsewhere, and are never added to the totals.

8. **Quantitative methods: what the numbers still leave out** (December 2026 review)
   - **Input uncertainty in the results - done.** Each risk's estimates have a source (data, structured judgement, judgement) that sets their uncertainty, or factors of their own, and calibration's 90% interval narrows a frequency where incidents allow; the factors are drawn outside and each draw is exact inside, and the figures are shown as ranges with the share of draws that breach each appetite (`riskmesh uncertainty`). Left: the ranges in the reports and the analysis runs, uncertainty shared between risks (one expert's estimates too low together), and the dependence inside each draw. This is the groundwork for *value of information* in version 2.
   - **Sensitivity of each input - done for the risks' estimates.** Every risk's frequency and loss per event, on the total's mean, P80 and P99 and on appetite, exact with the analytic engine (`riskmesh sensitivity`, the *Sensitivity* page). Left: the correlation coefficients, which need the dependence engine or simulation. Local and quick; the global analysis (Sobol) stays in version 2.
   - **Risk transfer: insurance and limits - done.** Policies with deductible, limit per event, aggregate deductible and limit, and premium, mapped to risks (`domain/insurance.py`). Net of insurance per event is a transformation of the loss of one event (exact on the FFT grids); aggregate terms act on the annual loss, and both together are exact by counting the events in the layer and through it (simulated only where too many events exceed the deductible to count). Gross, net and premium side by side in every report, appetite on net, and proposed policies compared with the controls (cost per P99). Still to do: several layers on one risk, insurer default, and net figures in a closing.
   - **Calibration in the workflow - done.** When a risk's observed events disagree with its estimate (outside the calibrated 90% interval of the frequency, or a heavier loss tail), the risk says so, with the calibrated value and its interval one click away and a review list. Applying the value or keeping the estimate is a decision with a reason in the audit log, and a kept risk stays off the list until new events are recorded. Still to do: count the incident register and the risk events of type incident in the calibration itself (today it counts the observations and names the others).
   - **Backtesting - done.** A closed period's forecast against the incidents of the year after it: the risks with an incident against the forecast's probabilities (Poisson-binomial), the risks with a loss over their own P90 and P99 (as in a Kupiec test), the Brier score, a calibration table and where the actual total lies. Transition matrices show how the risks moved between heat-map levels and which estimates never changed, and the tail contributions state how concentrated the bad years are. It counts the incident register's incidents that name a risk, and the risk events of type incident, once each. Still to do: an independence test of the exceedances over several years (Christoffersen).
   - **Tail dependence - done.** The Gaussian copula links risks less in the very worst years than practice suggests. A t-copula with chosen degrees of freedom as an option, and tail stress (in 10% of the years the correlations move towards 1), in Monte Carlo, closings and the exact engine (the t-copula's scale is one more dimension to integrate; what it cannot integrate is simulated, with a note). Chosen in the configuration, the CLI, the API and the desktop application; the bounds and the model card name the copula. Still to do: estimating the degrees of freedom from joint incidents, and other copulas (e.g. a Gumbel copula, with dependence in the upper tail only) if a case needs them.
   - **Dependence bounds and the simulation's steadiness - done.** The total's P99 and TVaR with independent risks, as modelled and with full correlation, the TVaR / P99 ratio, and several seeds with their spread and the difference from the exact figure (`riskmesh bounds`). Input uncertainty and the sensitivity of each input (above) are done, and so is the model card (`riskmesh model-card`): what the figures rest on, how far they are checked, and the conditions for using them, derived by fixed rules. A closed period keeps its card, and the customer report carries its conditions.
   - **Heavy tails for one event - done.** With 50 or more observed losses, calibration fits a GPD to the largest 20% and compares its P99 and P99.9 with the estimate. A `spliced` loss (lognormal body cut off at the threshold, GPD tail) can be applied, and it is exact in both engines. Still to do: a mean-excess plot to choose the threshold, and a tail for risks with few losses of their own (from benchmarks).
   - **Reverse stress tests.** The most likely combinations of events that take the loss beyond appetite or capital, from the tail split at the breach, presented as scenarios to discuss.
   - **Risks that grow over time: a multi-year horizon** (design draft with a worked PQC example: [docs/HORIZON.md](docs/HORIZON.md)). Today a risk has one frequency and the model gives the loss of one year, which fits risks that are much the same from year to year. It does not fit risks whose chance rises over time, or whose cause and loss fall in different years. Post-quantum cryptography is the clear case: data taken today is lost when a quantum computer can break today's cryptography, and the question is *when* to migrate, which one year cannot answer. Climate, AI regulation and ageing systems are similar.
     - A projection over a chosen horizon (e.g. 10 years). A risk can have a frequency per year, entered as a path or derived from an uncertain arrival date (a distribution for the year the threat arrives, which gives the hazard of each year).
     - Exposure that builds up: what is exposed each year (e.g. data with a long confidentiality life, taken now) is lost when the threat arrives. A control stops the build-up from the year it is in place (migration, shorter retention), so its value depends on when it is done.
     - Results per year and over the horizon: the cumulative probability, the total loss with and without controls, and its present value at a stated discount rate. Exact with the analytic engine where the years are independent; Monte Carlo draws the arrival year once per trial, so the years are linked as they should be.
     - *The cost of waiting*: the present value of starting a control one year later, so the timing is a decision with a figure, as in Mosca's inequality (confidentiality life + migration time against time to the threat), with the time to the threat uncertain instead of one year.
     - Shown as a curve per year beside the one-year figures, which stay what reports, appetite and closed periods use. The horizon's inputs are stored with the risk and recorded in the run register like any other input.
     - Suppliers and their readiness: a supplier's or service's planned migration year as a control on the risks that depend on it, so a late supplier shows as a cost.
9. **Interfaces: the desktop application first**
   - Decided December 2026: the desktop application is the primary client, and the web app is parked in its repository. New features are built for the desktop application, the CLI and the API. The API stays for integrations and reporting tools.
   - Notes, warnings, the choice of engine and texts that explain a figure still come from the service, never from a view, so the web app (or another client) can be taken up again without rewriting the logic.
   - The desktop application's gaps are closed: scenarios, risk events, KRIs and findings, reference data, control tests, assets, users and sandboxes all have pages. Left out on purpose: single sign-on (it is for the API) and splitting or merging units (the CLI).
   - Several people on one set of data: the SQL backend (PostgreSQL) with the desktop application. Roles and the audit trail work there. Single sign-on is for the API, so desktop users sign in locally.
   - If the web app is taken up again: a parity list of which features exist in which client, and contract tests on the API responses it reads.
   - **An overview of RiskMesh's own figures, per role.** Started: a fixed view per role (management, risk manager, risk owner) on the overview page ([docs/ROLE_DASHBOARD.md](docs/ROLE_DASHBOARD.md)). Left: the dashboard becomes a set of panels to show, hide and arrange: appetite, the largest contributors to the bad years, the loss exceedance curve, KRIs in red, incidents since last time, overdue reviews, estimates to recalibrate, input uncertainty. A default per role (board, risk manager, risk owner) and the layout saved per user. The panels are defined once in the service and drawn by each client. Every figure can be followed down to the risks, inputs and method behind it. Workflows (estimating a risk, closing a period) stay guided pages. This is not a report designer: combining with other data and free layout stay in reporting tools (item 5).
   - Later, if useful: the desktop application against a server's API, so a team shares one database and one set of prepared figures.

Suggested order for items 8 and 9: input uncertainty and sensitivity per input (they change what the figures mean), the overview per role, insurance and calibration in the workflow, the multi-year horizon, and last tail dependence and reverse stress tests. Backtesting and heavy tails are done. The way of working in item 9 applies from now on.

Smaller items to fit in along the way:

- **Methods, part 2**
  - A web form built from a method's fields.
  - **Threats, vulnerabilities and threat actors as objects, with MITRE ATT&CK on threats - done** ([docs/THREATS.md](docs/THREATS.md)): actors, threats and weaknesses linked to risks and controls in the API, CLI, Excel workbook and desktop application, the ATT&CK catalogue as reference data, and the coverage view with gaps first and an ATT&CK Navigator layer. No figure changes. The web app does not have them yet.
  - A bow-tie view.
- **Control objectives**: from a provision (NIS2 art. 21, DORA) to a measurable target, its evidence and who is responsible, linked to controls and to the customer contracts that demand it.
- **Reports**: Word and PowerPoint - done for the management report ([docs/MANAGEMENT_REPORT.md](docs/MANAGEMENT_REPORT.md)); left: the customer report in Word, and a read-only token for one customer's report.
- **Desktop application**
  - The gaps in item 9 are done.
  - Driver fields in the control dialog.
- **Release**
  - PyPI package and Docker image (the version tag and CHANGELOG are done).
  - CONTRIBUTING.md (SECURITY.md is part of the security review above).
  - The web app is parked; whether it is taken up again, and as open source, is decided later.

## Version 2 - advanced analyses

An advanced analysis belongs in RiskMesh only if it

1. answers a decision question, not "here is a score";
2. is causal and explainable, working through drivers, controls and risks;
3. shows its uncertainty as intervals and distributions;
4. is empirically adequate, saying whether data or experts carry the result;
5. is reproducible, stored in the run register with its fingerprint.

Analyses are plugins, like assessment methods, so version 2 does not change
the core.

Candidates, roughly in order of value:

- **Value of information**: which estimate is worth improving because it could change a decision (EVPI/EVSI per estimate). The first one to build.
- **Control portfolio optimisation: the Pareto front.** The investment plan today picks greedily on one measure (the expected annual loss saved per unit of cost). That misses sets that work better together through drivers and shared risks, and it hides the choice between cutting frequent small losses and cutting the tail.
  - The front of control sets that no other set beats on all of cost, remaining expected annual loss and the tail (TVaR99 or P99.5), with the knee where the next unit of money buys little.
  - Appetite as a constraint, not a fourth objective: e.g. the cheapest set that keeps P80 within appetite is a point on the front. Sets above appetite are shown greyed out.
  - Today's greedy plan shown as a point, with how far it is from the front.
  - Computed with the exact analytic engine, so a set dominates another for a reason and not because of Monte Carlo noise. All sets for up to about 20 candidate controls; beyond that a search (e.g. NSGA-II), shown as an approximate front.
  - Uncertainty shown honestly: sets close to the front can be equally good once the estimates' uncertainty is counted, so each set says how robust its place is. The front shows the choice; the decision is recorded as today.
- **Hierarchical Bayesian calibration**: units, customers and benchmarks share strength according to how alike they are.
- **Driver networks**: drivers that affect each other, with interventions propagated through the network.
- **Global sensitivity analysis** (e.g. Sobol): which assumptions drive the result, including their interactions.
- **Trends and change points in KRIs**: an early signal of emerging risk to look into, not a score.
- **Machine learning only where data is plentiful** (e.g. vulnerability scans), for triage and suggestions, never as the estimate itself.

## Later - follow-up and governance

Ideas for later versions, not decided yet. They belong here when they connect
to the risks: what a task, control or policy changes should be visible in the
analysis. Where an organisation already has a system for it, RiskMesh connects
to that system rather than replacing it.

1. **Follow-up workflow for findings and remediation** (a later version)
   - Today: findings have a severity, status, owner and due date, but no tasks, steps or approvals.
   - Tasks for findings, vulnerabilities, incidents, risks and controls, each with a responsible person, a deadline and evidence. One task can solve several findings. Audits group the findings that came from them.
   - A few simple, configurable steps, e.g. planned, in progress, ready for review, verified and closed. Each step can require approval by a role or a person. Every approval is recorded in the audit trail with who, when, why and exactly which version was approved. If the content changes afterwards, it must be approved again.
   - Separation of duties: nobody approves their own work, and whoever did the work cannot verify that it solved the problem. Deputies can be appointed for a limited time. Approvals need login, because without it nobody can be sure who approved.
   - Extended deadlines and accepted risks need a reason, an approval and an end date, after which they are taken up again. The original deadline is kept.
   - Reminders and escalation, and KRIs such as overdue tasks and time to close.
   - Closing a task does not lower a risk by itself. It can suggest a new control status, failure rate or driver level, which someone must accept. Tasks can be prioritised by the risk they reduce.
   - **No licences required.** The whole workflow, including approvals, is built into RiskMesh under the same licence (Apache 2.0) and works without any other system. A few fixed kinds of steps do not need a separate workflow engine, and approvals stay in the same transaction and audit trail as the data.
   - Links to other task systems are optional plugins with an open, documented interface (API and webhooks). An open source system (e.g. OpenProject) comes first, and commercial ones such as Jira or ServiceNow are for those who already have them. There is a clear rule for which system decides what, and approvals made elsewhere are shown as such.
   - A BPMN engine is only considered if the steps turn out not to be enough. It must be open source, maintained and free to use in production, and its licence is checked first.
2. **Governance: policies, internal controls and guardrails** (longer term)
   - It builds on *Control objectives* (above) and on the workflow for approvals. Those come first.
   - Policies and standards with versions, owners, approval, effective and review dates, and the units they apply to. Approved versions are never changed. Confirmation that people have read them is optional. Exceptions are approved, limited in time and linked to the risk they create.
   - A line that can be followed all the way: from a requirement (e.g. NIS2, DORA or ISO 27001) to policy, control objective, internal control, test and evidence, finding and risk. Gaps are shown in both directions. One control can meet several requirements, so it is tested once.
   - Internal controls with a frequency, a test plan, samples and evidence. Whether a control is well designed and whether it works in practice are assessed separately. The results update its failure rate and with it the analysis.
   - Guardrails: rules that can be checked automatically, e.g. "no critical vulnerability open for more than 14 days" or "no risk above appetite without an approved plan". Each has an owner, a version and tests, and first runs without consequences. It can then warn, or require approval for a change inside RiskMesh. A missing or outdated data source is shown as "unknown", never as compliant.
   - RiskMesh checks guardrails in other systems (e.g. cloud or CI) by reading their results. It does not change or block anything in them: enforcement stays there.
   - No overall compliance score: what is met, not met, unknown or exempted is shown, with the evidence. Having a policy or a control is not shown as proof that it works.

## Deliberately not planned

- **Composite indices** ("overall risk score", "risk momentum"). RiskMesh expresses risk as probabilities and money, and measurements act through drivers.
- **Black-box predictions of findings or breaches from sparse data.** They are hard to defend to auditors and supervisors.
- **A rewrite onto another framework.**
