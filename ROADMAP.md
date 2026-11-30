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
- Governance: tamper-evident audit trail, signed anchors, closed reporting periods, roles, SSO and the incident register with NIS2 deadlines.
- Clients: REST API, CLI, desktop application and web app, plus the Excel workbook for bulk data.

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
   - Extracts for that customer only: the report with the analysis figures, and an Excel workbook of the customer's part.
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

## Next

1. **Temporary, independent analyses (sandboxes)**
   - Run a risk analysis that is marked as not affecting the overall picture: a project, an acquisition target, a proposed change or a workshop's what-if.
   - Start it empty or as a copy of the main analysis (or part of it). Changes in it never touch the main analysis: not its data, reports, closed periods, appetite, KRIs or audit trail.
   - Clearly marked in every client and report as "temporary - not part of the overall risk picture", with an owner, a purpose and an expiry date. It is archived or deleted when done.
   - Optionally move chosen results (e.g. risks or controls) into the main analysis afterwards. The move is recorded in the main audit trail, with the sandbox as its source.
   - Built on workspaces: a sandbox is a temporary workspace of its own, not a flag inside the main data, so the separation stays watertight.
2. **An organisation that changes**
   - Today: one hierarchy with one parent per unit, as it is now. Units have an internal id and an optional free-text `code`, but no history.
   - A permanent department number per unit, visible in all clients, reports and the Excel workbook. It is unique, survives a change of name or parent, and is never reused. An organisation's own numbers (e.g. from HR) can be kept next to it.
   - Renaming, moving, splitting, merging and closing a unit are recorded as events with an effective date. Predecessors and successors can be traced both ways, and a closed unit is kept rather than deleted.
   - A split or merge asks where each risk, control, asset and owner goes. Nothing moves silently.
   - The organisation as of any date. Closed periods keep the structure they were reported on, and trends can be shown on either the old or the current structure.
   - Matrix organisations: besides its line parent, a unit can belong to other dimensions (e.g. project, product, geography or legal entity). Each dimension has its own roll-up, and a risk counts only once in each total.
3. **Databases: MySQL alongside PostgreSQL**
   - Today: PostgreSQL is supported and tested in CI, next to SQLite, JSON files and Neo4j.
   - Add MySQL on the same terms: an install extra, the full test suite against a real server in CI, and a documented setup. Decide whether MariaDB is supported too.
   - The same guarantees as on PostgreSQL: one writer at a time for the audit chain, database protection of the audit log, and room for large archived files (MySQL's plain TEXT stops at 64 KB).
   - PostgreSQL: a guide for production use (backup, restore, upgrades and least-privilege database users), and a tested way to move data between backends with the audit trail intact.
4. **Translated user interface**
   - Today: the texts are in English and written directly in the code, while the web app formats numbers the Danish way.
   - Buttons, menus, forms, messages and help texts in the desktop and web apps come from language files. English and Danish first; a new language needs a file, not code.
   - The language is chosen per user, with a default in the configuration. Dates and numbers follow the chosen locale.
   - Reports, such as the customer assurance report, can be made in the reader's language, independently of the user's.
   - Stored values, API fields and the audit trail are not translated, so data and fingerprints do not depend on the language. Excel files can be read back whatever language they were exported in.
   - CI checks that no translation is missing.
5. **Currency**
   - Today: `[scoring] currency` can be set (default DKK), but nothing uses it. Amounts are shown without a currency.
   - The currency (e.g. DKK, EUR, USD, as ISO 4217 codes) is set per workspace and shown with every amount in all clients, reports and exports. Periods and runs record the currency they were made in.
   - Changing the label never converts amounts. A conversion is a separate, audited action with a stated rate and date, and it covers everything in money, including the impact bands, the NIS2 threshold and appetite. Closed periods stay as reported.
   - Defaults that depend on the currency, such as the NIS2 threshold (EUR 500,000) and the impact bands, must be confirmed when the currency is chosen.
   - Later, if needed: entering single amounts in another currency with the rate and its source. Exchange-rate uncertainty would be modelled as a driver.

Smaller items to fit in along the way:

- **Methods, part 2**
  - A web form built from a method's fields.
  - Threats, vulnerabilities and threat actors as objects, with MITRE ATT&CK on threats.
  - A bow-tie view.
- **Control objectives**: from a provision (NIS2 art. 21, DORA) to a measurable target, its evidence and who is responsible, linked to controls and to the customer contracts that demand it.
- **Reports**: Word and PowerPoint, and a read-only token for one customer's report.
- **Desktop application**
  - A scenarios page.
  - Driver fields in the control dialog.
- **Release**
  - Version tag, CHANGELOG, PyPI package and Docker image.
  - CONTRIBUTING.md and SECURITY.md.
  - A decision on whether the web app becomes open source.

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
- **Control portfolio optimisation under a tail constraint**: e.g. the cheapest set of controls that keeps P80 within appetite. It goes beyond the greedy investment plan.
- **Hierarchical Bayesian calibration**: units, customers and benchmarks share strength according to how alike they are.
- **Driver networks**: drivers that affect each other, with interventions propagated through the network.
- **Global sensitivity analysis** (e.g. Sobol): which assumptions drive the result, including their interactions.
- **Trends and change points in KRIs**: an early signal of emerging risk to look into, not a score.
- **Machine learning only where data is plentiful** (e.g. vulnerability scans), for triage and suggestions, never as the estimate itself.

## Deliberately not planned

- **Composite indices** ("overall risk score", "risk momentum"). RiskMesh expresses risk as probabilities and money, and measurements act through drivers.
- **Black-box predictions of findings or breaches from sparse data.** They are hard to defend to auditors and supervisors.
- **A rewrite onto another framework.**
