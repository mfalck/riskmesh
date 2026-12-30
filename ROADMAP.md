# RiskMesh roadmap

As of 30 December 2026. RiskMesh is one of four programs. What concerns contracts, controls, findings, follow-up and
policies, and the order across the programs, is in
[the shared roadmap](https://github.com/mfalck/coremesh/blob/main/ROADMAP.md). This one is about the risks and the
calculation. What was built and when is in the [CHANGELOG](CHANGELOG.md).

RiskMesh follows a few principles, after Graeme Keith (Stochastic):
risk management should be **actionable** (decisions are built into the model),
**causal** (it predicts the effect of interventions), **stochastic** (risks are
uncertainties) and **simple, but adequate** (granularity aligned to decisions,
empirically adequate). Every item below is checked against them.

## Where we are

Version 1.0.0 was released on 13 December 2026. On `main`:

- **Calculation:** an exact analytic engine and Monte Carlo, checked against each other and against cases with known
  answers. Every run is reproducible. Correlations, drivers, a t-copula and tail stress for dependence.
- **Assessment:** quantitative, ISO/IEC 27005 and FAIR, several kinds of events per risk, consequences that are not money,
  threats and weaknesses with MITRE ATT&CK, and an assessment sheet of your own read from Excel.
- **How sure the figures are:** input uncertainty as ranges, also for estimates with a shared basis and in the management
  report, sensitivity of each input, which estimate is worth improving before a decision, dependence
  bounds, a model card, calibration against incidents, and backtests of closed periods. Every analysis says whether enough
  years were simulated, which assumptions do not fit together, and whether each risk's tail is fitted to losses or only
  assumed ([docs/MODEL.md](docs/MODEL.md)). A tail fitted to losses shows a 90% interval for the P99 of one event, and can
  only be used with 30 losses above its threshold, about 150 in all, unless the configuration sets another limit.
- **Early signals:** the trend and forecast of a KRI, whether incidents follow it, and unusual months, changes of level, and how long
  vulnerabilities and findings stay open.
- **Decisions:** what each control is worth, how often its risks must happen before it pays, investment
  plans, insurance, appetite, risk acceptances and treatment. Reports lead with P50, P80 and P90; P99 and TVaR stand apart,
  because few data reach that far.
- **Third parties:** outages through suppliers and fourth parties, stress tests, the DORA register, major incidents and the
  customer report.
- **Reports to read:** the management report in Word and PowerPoint, the customer report in Word, and a risk register in
  Excel and CSV ([docs/RISK_REGISTER.md](docs/RISK_REGISTER.md)), in Danish and English. A customer can fetch the report
  released to it with a token of its own.
- **Governance:** the audit log with signed anchors, closed periods, roles, single sign-on, segregation of duties,
  incidents with NIS2 deadlines, and sandboxes for temporary analyses.
- **Together with the others:** suppliers, services and customers from ContractMesh, and controls, tests, findings and
  assurance reports from AssuranceMesh, with `riskmesh sync`.
- **Clients:** the desktop application (primary, in Danish and English), the command line, the API and Excel. The web app is
  parked in its own repository; new features are not built for it.

## Being built

1. **What AssuranceMesh concludes about a control counts.** Today `riskmesh sync` brings whether a control is in place, its
   tests and its findings, but not the conclusions on design, implementation and operation, so a control that is in place but
   does not work lowers the risk until someone gives it a failure rate. The rule being built: with AssuranceMesh, a control
   lowers a risk only while it is concluded effective. Exceptions need a reason, a name and an end date.

## Next

1. **The multi-year horizon** ([docs/HORIZON.md](docs/HORIZON.md)), for risks whose chance rises over time, such as
   post-quantum cryptography. The inputs and the exact projection are built, but no client shows them yet. Left: the results
   and the cost of waiting in the command line and the API, a page with the curves, and an example in the demo data.
2. **Currency** ([docs/CURRENCY.md](docs/CURRENCY.md)). The currency is kept per workspace, taken from the configuration, and
   shown with every amount. Left: choosing and confirming it for a new workspace, and converting everything at a stated rate
   with a preview.
3. **Use of reference data.** Risks have scenario ids, possible overlaps between them are shown, and known exploited
   vulnerabilities are marked and counted. Left:
   - A risk shows the external figures for its scenarios.
   - Priors: a person approves each figure for each risk, with its version, spread, weight and reason, and says whether the
     expert already used it. A mean is never used as a median, and a spread is never made up.
   - Overlaps are never merged automatically, and the exploited list is never used as a frequency.
4. **What the figures still leave out**
   - Reverse stress tests are built (*What breaks the limit*). Left: a combination it finds kept as a scenario to discuss.
   - The sensitivity of the correlations.
   - Uncertainty ranges stored with the analysis runs.
   - Insurance: several layers on one risk, and an insurer that does not pay.
   - Calibration that counts the incident register itself. Today it counts the observations and names the others.
   - A test that breaches in several years are independent (Christoffersen), when there are several years to test.
   - The interval of a fitted tail carried into the year's P99 and TVaR. Today it is shown for one event only.
   - A plot to choose where a heavy tail starts, and a tail for risks with few losses of their own.
   - The t-copula's degrees of freedom estimated from incidents that came together.
   - A control that fails for several risks in the same year. Shared weaknesses count controls that fail together on one
     risk; across risks it takes a driver today. Waits for the control conclusions above, and for a decision on how long a
     failure lasts. It will be off until it is chosen.
   - Events that come in clusters. An uncertain rate or a driver covers part of it; more needs incidents with dates.
   - Whether whole distributions fitted, not only P90 and P99 (PIT and QQ plots), when there are enough closed periods.
5. **The risk model**
   - Kinds of events for risks assessed with a method, e.g. a FAIR assessment per event.
   - The rows of `riskmesh assess` grouped into risks with events.
   - The period a consequence's losses are counted over, and consequences that are not money in closed periods.
   - Uncertainties that act through prices (inflation, interest rates) can be in the register for ownership, marked as outside
     the calculation. They are never added to the totals.
6. **The desktop application**
   - The overview as panels to show, hide and arrange, with a default per role. Today each role has a fixed view.
   - A control's effect through a driver in the control's own dialog.
   - Messages from the service in Danish, and numbers and dates in the reader's form.
   - A bow-tie view.
   - Text levels ("high") and several events per row in an imported assessment sheet.

## Smaller, or when needed

- **MySQL or MariaDB** on the same terms as PostgreSQL, if someone needs it.
- **A guide to PostgreSQL in production**, and a tested way to move data between backends with the audit log intact.
- **Encryption of stored data**: a design is in [docs/ENCRYPTION.md](docs/ENCRYPTION.md).
- **A PyPI package and a published Docker image** (today the image is built from the source, also in a GitHub codespace), and CONTRIBUTING.md.
- **The desktop application against a server's API**, so that a team shares one database and one set of figures.

## Version 2: advanced analyses

An advanced analysis belongs in RiskMesh only if it

1. answers a decision question, not "here is a score";
2. is causal and explainable, working through drivers, controls and risks;
3. shows its uncertainty as intervals and distributions;
4. is empirically adequate, saying whether data or experts carry the result;
5. is reproducible, stored in the run register with its fingerprint.

Analyses are plugins, like assessment methods, so version 2 does not change
the core.

Candidates, roughly in order of value:

- **More on the best sets of controls** (the front of cost and net saving is built: *Best sets…*).
  - The tail (TVaR99 or P99.5) as a further measure, and the cheapest set that keeps the appetites marked on the front.
  - How robust each set is when the uncertainty of the estimates is counted: sets close to the front can be equally good.
  - A chart of the front, with the plan within the budget shown as a point on or below it.
- **Hierarchical Bayesian calibration of losses**: as is done for how often something happens (*Compare…*), also for what it costs.
- **Driver networks**: drivers that affect each other, with interventions propagated through the network. *Common causes* has the drivers and their risks, but no links between drivers.
- **Global sensitivity analysis** (e.g. Sobol): which assumptions drive the result, including their interactions.
- **Machine learning only where data is plentiful** (e.g. vulnerability scans), for triage and suggestions, never as the estimate itself.
  - Which vulnerabilities will not be fixed in time: the logistic regression is built (*Fixed too late*). Next a random forest or gradient boosting, if it does better.
  - Which hosts or suppliers stand out from the others: an isolation forest.

The methods themselves are there (`riskmesh/domain/trees.py`, no new package), used for the forecasts of KRIs. What is left
needs real scans over some months to be tried on. Each method says how much data it needs, and shows a result only when it
does better on the organisation's own history than a simple guess. With less data it says what is missing.

## Moved to the shared roadmap

These were planned for RiskMesh before the work was divided, and belong with the contracts and the controls: control
objectives, the follow-up workflow for findings with tasks and approval, policies, and rules checked automatically. A
change there reaches RiskMesh as a control's status or a test result, and never changes a risk by itself.

## Deliberately not planned

- **Composite indices** ("overall risk score", "risk momentum"). RiskMesh expresses risk as probabilities and money, and measurements act through drivers.
- **Black-box predictions of findings or breaches from sparse data.** They are hard to defend to auditors and supervisors.
- **Copulas fitted to our own losses, vine copulas and attack graphs.** They need far more data than an organisation has, and
  would look more exact than they are.
- **A rewrite onto another framework.**
