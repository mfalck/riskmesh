# RiskMesh roadmap

Where RiskMesh is heading, in order of priority. It is a plan, not a promise: priorities move as
users and data teach us more. Each item says why it matters, what is there already and what done
looks like.

Status: December 2026.

## Guiding principles

- **Honest numbers.** Every figure says how it was calculated and how uncertain it is. A precise
  number from uncertain inputs is a false number.
- **Exact where possible, simulated where needed.** The analytic engine (FFT, conditional FFT)
  is the default; Monte Carlo covers what it cannot, and says why.
- **One model, several views.** Calculations, notes and decisions live in the service layer;
  the desktop application and the web app present them. A feature is built once.
- **Explainable.** Every figure can be followed down to the risks, inputs and method behind it.

## Done recently

- Exact tail contributions (Euler) and standard errors on simulated figures.
- Fast while browsing, full for reports (`[analysis] interactive / reports`).
- Drivers that vary from year to year, without simulation (conditional FFT).
- Correlations without simulation where they can be integrated out (common factors), with Monte
  Carlo for tangles of strong correlations.
- Stratified Monte Carlo draws (as precise as 2-5 times as many years) with safe error estimates.
- Remembered heavy figures, and the server prepares the full figures in the background.

## Now: the next steps (highest value)

### 1. Input uncertainty in the results

**Why.** Today the error margins cover the simulation only. The real uncertainty is in the
estimates: a "1 in 50 years" may well be 1 in 20 or 1 in 100. A board should see P99 as a range,
not a point, and know which estimates are worth improving.

**There already.** `domain/calibration.py` gives a 90% interval for a calibrated frequency
(Poisson-Gamma) and pools the spread of loss estimates (credibility).

**Done looks like.** Each estimate can carry its own uncertainty (from calibration, or "how sure
are you?"). The engine propagates it: the outer layer draws parameters, the inner layer is the
exact FFT per parameter set (or quadrature, like the drivers). Reports show P99 with a range
("P99 4.2 m, plausibly 3.1-6.0 m"), split into the part from the inputs and the part from the
simulation. A value-of-information list ranks the estimates whose uncertainty moves P99 the most.

### 2. Sensitivity of each input (tornado per risk)

**Why.** The tail split says which risks drive the bad years; it does not say which *inputs*
do. Effort on estimates should go where the result is most sensitive.

**There already.** A tornado for drivers (`services/drivers.py`).

**Done looks like.** A tornado over every risk's frequency, P10 and P90 (and correlation
coefficients), on the total's P99/TVaR and on appetite breaches, exact and fast with the
analytic engine. It shares its machinery with item 1.

### 3. Risk transfer: insurance and limits

**Why.** "What do we lose after insurance, and is the premium worth it?" is one of the most
frequent ERM questions, and a natural fit for the engine.

**Done looks like.** Policies with deductible, limit per event, aggregate deductible and limit,
and premium; mapped to risks. The net loss per event is a transformation of the loss
distribution (exact in the FFT); aggregate terms apply to the annual loss. Gross vs net vs
premium in reports, appetite on net, and a comparison of alternative programmes (the cost-benefit
logic of `domain/decisions.py` applies).

### 4. Calibration from incidents, closer to the workflow

**Why.** The Bayesian calibration exists, but it is a step a user must remember. Incidents
should visibly move the estimates they bear on.

**Done looks like.** Each risk shows "your own data suggests ..." when its incidents disagree
with the estimate, with the calibrated value and its interval one click away, and a periodic
review list. Nothing changes without a decision, as today, but nothing is forgotten either.

## Next

### 5. Backtesting

Each period's forecast against the realised losses: how often the actual annual loss exceeded
P90/P99 (Kupiec and Christoffersen tests), and per risk, observed against expected events. It
closes the loop between estimates and incidents, and is what an auditor or a supervisor asks
for. It builds on closed periods, which already keep what was reported.

### 6. Tail dependence

The Gaussian copula has no tail dependence: in the very worst years risks are less linked than
practice suggests. Add a t-copula (few degrees of freedom) as an option, and a "stress the
correlations in the tail" switch. The common-factor form of the exact engine extends to it (a
t-copula is a Gaussian one with a common scale factor, one more dimension to integrate).

### 7. Heavy tails for single events

Lognormal estimates can understate the largest losses. Offer a spliced loss distribution: the
expert's body with a Pareto (GPD) tail above a threshold, with guidance on choosing it, and show
how much the tail choice moves P99.5. (A GPD can already be chosen as a scipy distribution, but
not as a body plus a tail.)

### 8. Reverse stress testing and scenarios at the top

Which combinations of events take the loss beyond capital or appetite? Find the most likely
ones (the tail split at the breach level gives the starting point) and present them as
scenarios the board can discuss.

## User interface

### 9. A configurable overview (widgets)

**Why.** Board, risk manager and risk owner need different first pages.

**Done looks like.** The dashboard becomes a set of widgets the user can show, hide and arrange:
appetite status, the largest contributors to the bad years, the loss exceedance curve, KRIs in
red, incidents since last time, overdue reviews, estimates to recalibrate (item 4), and
input uncertainty (item 1). A default layout per role, so nobody starts from an empty page, and
the layout saved per user. Workflows (estimating a risk, closing a period) stay guided pages,
not widgets: there the order matters, and everyone should see the same figures in a meeting.
Every widget can be followed down to why its figure is what it is.

### 10. Two interfaces, one model

The desktop application and the web app both stay. To keep the double maintenance small:

- **Logic in the service, never in a view.** Notes, warnings, choices of engine and texts that
  explain a figure come from the service or the API (as the calculation notes already do), so a
  new feature is mostly built once and presented twice.
- **A parity list.** A short table of which features exist in which interface, kept in the repo,
  and checked when a feature lands. Deliberate differences are fine (the desktop application is
  where one closes a period on a single machine; the web app is where many people work), silent
  ones are not.
- **Shared contract tests.** The web app's types follow the API's schemas; a test fails when a
  response changes shape that the web app reads.
- **Widgets as data.** The overview's widgets (item 9) are defined once in the service (what they
  show and their figures); each interface only draws them.
- Later, if useful: the desktop application can work against a server's API (client mode), so a
  team shares one database and one set of prepared figures.

## Later

- **Multi-year view.** Losses over 3-5 years with trends in frequency and size (planning, not
  only the next year).
- **Capital and performance.** Risk capital allocated to units by the Euler contributions, and
  risk-adjusted return per unit where revenue is known.
- **Model governance pack.** A generated model documentation and validation report per closing:
  methods, versions, checks, backtests (item 5), known limits.
- **Expert elicitation.** Guided estimation with calibration questions and pooling of several
  experts' estimates (the credibility weighting in `domain/calibration.py` is the basis).

## Suggested order

1. Input uncertainty (1) and sensitivity per input (2): they change what the figures mean.
2. The widget overview (9), which also gives items 1, 2 and 4 their place.
3. Insurance and limits (3).
4. Calibration in the workflow (4) and backtesting (5).
5. Tail dependence (6), heavy tails (7) and reverse stress tests (8).

Item 10 is a way of working that applies to all of them, starting now.
