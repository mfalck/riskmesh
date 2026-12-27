# RiskMesh roadmap

As of 25 December 2026. RiskMesh is one of four programs. What concerns contracts, controls, findings, follow-up and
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
  report, sensitivity of each input, dependence bounds, a model card, calibration against incidents, and backtests of
  closed periods.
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
   - Reverse stress tests: the likeliest combinations of events that take the loss beyond appetite, as scenarios to discuss.
   - The sensitivity of the correlations.
   - Uncertainty ranges stored with the analysis runs.
   - Insurance: several layers on one risk, and an insurer that does not pay.
   - Calibration that counts the incident register itself. Today it counts the observations and names the others.
   - A test that breaches in several years are independent (Christoffersen), when there are several years to test.
   - A plot to choose where a heavy tail starts, and a tail for risks with few losses of their own.
   - The t-copula's degrees of freedom estimated from incidents that came together.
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
  - Linear regression for the trend, e.g. "patching gets 1.5 days slower a month", with an interval that allows for months that resemble each other.
  - A forecast some months ahead: a random walk, with and without drift, and exponential smoothing.
  - Whether events follow a KRI: Poisson or negative binomial regression, since events are counts. A relation is not a cause.
- **Machine learning only where data is plentiful** (e.g. vulnerability scans), for triage and suggestions, never as the estimate itself.
  - Which vulnerabilities will not be fixed in time: logistic regression first, then a random forest or gradient boosting if it does better.
  - Which hosts or suppliers stand out from the others: an isolation forest.

These are an optional extra for organisations with more data than most, so the core gets no new dependencies. Each
method says how much data it needs, and shows a result only when it does better on the organisation's own history than a
simple guess (e.g. "the same as last month"). With less data it says what is missing.

## Moved to the shared roadmap

These were planned for RiskMesh before the work was divided, and belong with the contracts and the controls: control
objectives, the follow-up workflow for findings with tasks and approval, policies, and rules checked automatically. A
change there reaches RiskMesh as a control's status or a test result, and never changes a risk by itself.

## Deliberately not planned

- **Composite indices** ("overall risk score", "risk momentum"). RiskMesh expresses risk as probabilities and money, and measurements act through drivers.
- **Black-box predictions of findings or breaches from sparse data.** They are hard to defend to auditors and supervisors.
- **A rewrite onto another framework.**
