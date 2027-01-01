# The RiskMesh model: from estimate to total

This document explains how RiskMesh turns the estimates in a risk register
into annual loss figures: what is assumed at each step, what each engine
calculates and how exactly, and where the model stops. It is meant for the
people who must trust the figures: risk managers, auditors, a model
validation function. The README says how to use the features. This document
says what they mean.

Each step names the module that implements it. The formulas here are
checked against the code and against `tests/test_known_answers.py`, whose
cases follow from formulas written out independently of the engines.

## Contents

1. [The year](#1-the-year)
2. [From estimate to distribution](#2-from-estimate-to-distribution)
3. [Controls: before and after](#3-controls-before-and-after)
4. [Drivers: common causes](#4-drivers-common-causes)
5. [Outages: one event, many losses](#5-outages-one-event-many-losses)
6. [Dependence between risks](#6-dependence-between-risks)
7. [The figures](#7-the-figures)
8. [The engines](#8-the-engines)
9. [Closing a period](#9-closing-a-period)
10. [Assumptions](#10-assumptions)
11. [Limitations](#11-limitations)
12. [How the model is verified](#12-how-the-model-is-verified)
13. [Versions](#13-versions)

---

## 1. The year

The unit of everything is **one year's loss**. A risk has a number of
events a year, N, and each event has a loss of its own, X1, X2, ...,
drawn independently from the risk's loss distribution. The year's loss of
the risk is

```
S = X1 + X2 + ... + XN          (S = 0 in a year without events)
```

This is a compound distribution, not "probability times impact". A risk
with 0.5 events a year has years with two or three events, each with its
own loss. Everything that follows is about getting the distribution of N,
the distribution of X and the way risks depend on each other right, and
then reading figures from the distribution of the total.

The expected annual loss is E[S] = E[N] x E[X]. It is exact by a formula and
never depends on the engine. Percentiles and TVaR need the whole
distribution, which is what the engines calculate.

The total of a unit, or of the organisation, is the sum of its risks' annual
losses in the same year. Unless something makes them depend on each other
(sections 4-6), they are independent.

## 2. From estimate to distribution

### The number of events

| Estimate | Distribution of N | Meaning |
|---|---|---|
| `poisson`, `rate` | Poisson(rate) | events happen independently at a constant rate; repeats in a year are possible |
| `bernoulli`, `p` | 0 or 1 | at most one event a year, with probability p |
| `negbin`, `rate`, `rate_p90` | Poisson with a gamma-distributed rate (negative binomial) | "typically `rate`, up to `rate_p90`": the rate itself is uncertain, so more years have many events. The mean is `rate`; the shape follows from the two figures |

### The loss of one event

| Estimate | Distribution of X |
|---|---|
| `lognorm_p10_p90` (`p10`, `p90`) | lognormal with these as its 10th and 90th percentiles |
| `lognorm_min_p50_p90` | lognormal shifted to start at `min`, through the median and P90 |
| `lognorm_percentiles` (`min`, `p_low`, `low`, `p_high`, `high`) | lognormal shifted to start at `min`, through any two percentiles, e.g. P50 and P80 |
| `pert`, `triangular` (`min`, `mode`, `max`) | PERT (shape 4, as classic PERT) or triangular |
| `uniform`, `fixed` | as named |
| a `scipy.stats` name with parameters | that distribution (continuous, finite mean) |

Two points fix a lognormal. Everything above them, including P99 of a single
event and therefore much of the annual tail, is an **assumption of the
lognormal**, not something the expert said. With P50 = 40,000 and
P80 = 90,000, one event's P99 is 376,000; move P80 to 200,000 and it is 3.4
million. The forms therefore draw the curve with its mean and P99 as soon as
two points are entered (`POST /api/impact/preview`).

A P50 or P80 of a **whole year's** loss is never used as the loss of one
event: it says neither how often events happen nor what one costs.

### Several kinds of events, several consequences

- **Events under a risk** (`events`) are independent kinds of events with their
  own frequency and loss. With Poisson rates their sum is exactly a Poisson
  with the summed rate and a loss that is a mixture of the events' losses,
  weighted by their rates. With uncertain rates (`negbin`) the combined risk has
  the same mean and variance as the sum.
- **Several consequences per event** (`consequences`) happen together: the
  event's loss is their sum (`sum`), never separate events. The expected loss
  is the same either way, but the bad years are worse.
- **A consequence in a share of the events only** (`probability`, above 0 and
  at most 1): e.g. ransomware where 30% of the attacks also leak data. In each
  event the consequence happens with that probability, independently of the
  other consequences; its amount is then 0 or its loss. The analytic engine
  thins its points (`Part.thinned`), Monte Carlo draws it, so both are exact
  for the same model. With a Poisson rate the events with the consequence are
  again a Poisson number (rate times probability), which is what the
  known-answer test checks.

### Assessment methods

A method translates its own inputs into the same frequency and loss
(`riskmesh/domain/methods.py`); from there on nothing differs.

- **ISO/IEC 27005.** A likelihood level becomes the middle (geometric) of its
  band, as a Poisson rate with the same chance of at least one event a year (or
  a Bernoulli probability with `frequency_model: "bernoulli"`). A consequence
  level becomes a lognormal with its band as P10-P90. The figures are
  indicative: they are as precise as the bands.
- **FAIR.** Threat event frequency (TEF) and vulnerability are three-point
  estimates (PERT), unknown but constant within a year and independent of
  each other. The number of loss events is a Poisson with the uncertain rate
  TEF x vulnerability, represented as a negative binomial with its exact mean
  and variance. Each event has the primary loss and, with probability
  P(secondary), also the secondary loss. In version 3 each loss is a lognormal
  that starts at the minimum, peaks at the most likely value and has the
  maximum as its 95th percentile (a PERT when the most likely value is at an
  end of the range, or on request); in version 2 each is a PERT.

## 3. Controls: before and after

Every risk has figures **before controls** (inherent) and **after controls**
(residual). The residual estimates are either given directly or derived
from the controls' effects:

- A control reduces the frequency and/or the loss per event by a share.
  Several controls on the same events combine as 1 - (1 - a)(1 - b), so they
  never remove more than all of it.
- Controls that tend to fail together, for example because the same supplier
  runs them, can be stated as a **shared weakness** with a degree d (0-1). They
  then remove (1 - d) times what independent controls would, plus d times what
  the best single one does: with 80% and 70%, 94% at d = 0, 87% at 0.5 and 80%
  at 1. Frequency and loss are combined apart, and on a risk with events per
  event. The stored estimates are not changed: the difference is put on where
  the risks enter a calculation, and only on effects RiskMesh has built in. An
  estimate after controls made by hand, or from what happened, is left as it
  is. A control added or taken out is valued with what it shares.
- A shared weakness can have a **chance per year that all its controls fail**
  (`domain/common_failure.py`); without one, nothing of this is in the figures. With
  chance p, a year is either ordinary or, with probability p, one where none of
  those controls acts on any risk, the whole year. In a failed year a risk's events
  and loss per event are those with the controls' effects taken out, at most its
  estimate before controls. The stored residual estimate is read as the ordinary
  year, so the average frequency and loss are raised to the mean over both kinds of
  years, and the year's multiplier has mean 1, as a driver's. The analytic engine
  adds up over every combination of failures (at most 6 that act together), Monte
  Carlo draws them. On a risk with several kinds of event, the multiplier is the
  risk's as a whole. Failures of different weaknesses are independent of each other,
  of the drivers and of the correlations.
- A control that fails part of the time (`failure_rate`) lowers the frequency
  by its effect times the share of the time it works. A reduction of the loss
  (and of the outage) is drawn per event instead: the reduced loss where the
  control works and the whole loss where it fails, a mixture. Scaling the loss
  by the average gives the same expected loss but too thin a tail. Taking the
  control out again gives back exactly what was there. In an estimate made by
  hand with the control in place the two cases are not known, so the average
  is undone. A loss of more than 50 outcomes uses the average too, and the
  loss and the outage of one event draw the failure separately.
- A control that is partly in place (`in_place`) is partly in today's
  estimates already; only the rest counts when it is implemented.
- With `estimates_after_controls`, the experts' figures are today's, and the
  figures before controls are derived from them by undoing the controls'
  effects.

A control on the loss scales the loss distribution. Where a distribution
cannot be scaled that way, the change is refused rather than ignored.

### Controls not concluded effective

With AssuranceMesh, a control's effect is multiplied by 1 while it is concluded to
work and by 0 otherwise, whatever its implementation status says
(`riskmesh/services/control_assurance.py`). `riskmesh sync` works the state out from
the latest conclusions and moves the figures.

| State | When | Its effect |
|---|---|---|
| Effective | operating effectiveness is effective, and neither design nor implementation is ineffective | counts, less its failure rate |
| Partly effective | operating effectiveness is partly effective | 0%, unless a failure rate says how often it fails |
| Not effective | any of the three is ineffective | 0%, and no override |
| Not assessed | no conclusion, not enough evidence, or not applicable | 0% |
| Out of date | a test failed since, an earlier version of the control, past its review, older than `max_conclusion_age_days` (365), or no recent proof that it ran | 0% |

- A conclusion on a weak basis, or with places that are not assessed, still counts
  and is named.
- **Recent proof.** A conclusion may be a year old, but the last proof that the
  control ran may not, when it runs often: 90 days for one that runs
  continuously, daily, weekly or monthly, 185 for a quarterly and 365 for a
  half-yearly one. The others have the conclusion's limit only. Proof is a
  test in operation, or evidence with a period; AssuranceMesh says how often the
  control runs and the last day there is proof for (`proven_until`), in the place
  where it is oldest. Without such a day, that of the conclusion counts. The
  limits are ours; `max_proof_age_days` changes them.
- **Not assessed is not the same as not working.** Both count 0%, but the
  management report, *Not concluded effective…* and `if_they_work` in
  `GET /api/unproven-effects` say how much lower the expected loss would be if
  they did work, for each state by itself. Together it is less than the sum when
  they act on the same risks.
- **An override** needs a reason and a last day. It holds only for the state, and
  the doubts, it was given on.
- **What follows**: the effect that *Implement* or *Before controls* built into a
  risk, and the driver level the control moved. Putting an effect back gives exactly
  the estimate that was there. A driver level that somebody has set since is left, and
  named: nobody can say what of it is the control's.
- **What does not follow**: an estimate after controls entered by hand, and one
  made with the controls in place (its figure *before* controls is derived, and
  falls instead). When it is more than 25% below what the verified controls support,
  the residual check names it. *Without the effect* takes the whole effect out, but
  never to more than an estimate before controls that was entered. The totals treat
  the risks as independent, before insurance.
- **Time**: a conclusion or its proof becomes too old, and an override runs out, between syncs.
  The figures move at the next sync, or with `riskmesh unproven-effects --apply`.
  Until then it is said, and closing a period needs a reason.
- **Plans**: a planned control is valued by the effect it is expected to have.
- Only controls whose conclusions have been read are affected: not those of a RiskMesh on
  its own, and not with an AssuranceMesh that does not serve them.

On each control `assurance` keeps the state, the assessments it rests on, and
`effective_factor_source`: `assurance_conclusion`, `manual_failure_rate` or
`override_note`. The audit log has every change of it.

### Annual caps on penalties

One event never costs a customer's penalty above the lower of its cap per
event and its cap for the year. A cap for the year also joins the risks behind
the penalties, which the analytic engine cannot take off the totals. When the
penalties of a year are above the cap with a chance of more than 0.1%, reports
in the full mode, the value of a control, the investment plan and insurance
are therefore simulated; the expected loss a cap takes off is exact. In the
exact mode the cap is left out, the figures are an upper bound, and a note
says so. The ranges from the uncertainty of the estimates and the sensitivity
of each input leave it out too.

Where a policy has terms per event, the penalties above the cap come off what
the insurer pays as well, at most all of it. That is the least the insurer
pays, so the net loss is not understated.

### Insurance: risk transfer (`riskmesh/domain/insurance.py`)

A policy transfers part of the losses of the risks it covers. It does not
change a risk's estimates: every report shows the total **gross** (before
insurance, as before), **net** (after it) and **net plus premium** (the cost
of the risk with the policy). With X the loss of one event:

- **Per event**, with deductible d and limit L, the insurer pays
  R(X) = min(max(X - d, 0), L) and the organisation keeps X - R(X). No limit
  is L = infinity. An event's loss here is all of it: the ordinary loss and
  its outage consequences together, and for a risk with several kinds of
  events, whichever happened.
- **Per year**, with aggregate deductible D and aggregate limit A, the insurer
  pays min(max(Y - D, 0), A), where Y is what the per-event terms recover from
  all the events of the policy's risks in the year. Without per-event terms Y
  is the covered risks' gross annual loss: a stop-loss cover.
- **Premium** P: a certain cost per year, added to the net loss.

A risk is covered by one policy in force at most (layers of one programme
are written as one policy). A **proposed** policy is not in the net figures:
it is an alternative, valued in the decisions like a control (README,
*Insurance*). In the decisions a policy's value is the change in the whole
organisation's net expected loss, P99 and TVaR 99 with it and without it (a
proposed policy replaces the policy in force on the same risks), against the
change in premium. Since the premium is usually above the expected recovery,
the cost of transfer (premium less expected recovery) is the price of the
smaller tail, and *cost per P99* (that price per krone taken off the total's
P99) compares it with a control's.

The appetite is checked on the net total as well (the organisation's
appetites, not a unit's). In a report on one unit, a policy's annual terms
apply to its risks in that unit only.

## 4. Drivers: common causes

A driver is a cause behind several risks (patch hygiene, the economic
climate, a hosting platform). Each risk follows it with a frequency
sensitivity f and a loss sensitivity i (elasticities: 1 = in proportion).

**Level.** A driver at level L multiplies the risk's frequency by L^f and its
loss per event by L^i, and the hours of its outages by the same L^i, as a
control's effect on the loss does. This is how an intervention or a scenario is tried
out. The stored estimates do not change.

**Variation from year to year.** A driver with `uncertainty` u (the multiplier
in a 1-in-10 bad year) has one standard normal shock Z per year, shared by all
the risks it drives, with spread sigma = ln(u) / 1.2816. In that year a driven
risk has

```
frequency x exp(af Z - af^2/2)
loss of every event x exp(ai Z - ai^2/2 - af ai)       af = f sigma, ai = i sigma
```

(`risk_model.driver_multipliers`). The corrections make the multipliers
average 1, frequency times loss together, so **the expected annual loss stays
the estimate**: the variation only makes bad years come together, for a
reason one can name. Given the shocks, the risks are independent.

All the events of a year share the year's loss multiplier. A driver is a
condition of the year, not of the event.

## 5. Outages: one event, many losses

A risk can take services down for a duration D (a distribution in hours).
One event then costs

```
loss of the event + sum over services of cost/hour x D
                  + sum over customers of min(cap, penalty/hour x max(0, D - grace))
```

with **one** D per event, shared by every service and customer it hits,
including through suppliers and subcontractors. That is a common shock: the
penalties of three customers of the same supplier come together in one event,
and the tail shows the concentration instead of averaging it away.

A service that fails over to a backup is down min(D, failover hours). With a
chance q that the failover fails, one more number U, uniform on [0, 1), is drawn
per event: the service is down for the whole of D when U < q. U is shared by
the services of the event, so their failovers fail together as far as their
chances allow (the lower chance implies the higher). That is the cautious end:
each service's own chance is exact, and the tail is the heaviest of the joint
distributions with those chances. Independent failures would make it lighter.

A second supplier can be described in two ways, which do not give the same
figures: as a control with a reduction (a rough share, for a plan), or as a
backup on the service (the failover above, for one in place). Use one of them,
not both.

**Impact tolerance.** The events a year that take a service down for longer than
its tolerance: for each risk that hits it, the events a year times the chance
that the service's downtime (after a failover, when there is one) is above the
tolerance. The risks are added as independent.

**Major incidents under DORA** (`riskmesh/services/significance.py`). From the
same events: an incident is major when it hits a critical service and meets two
of three modelled criteria: the clients affected (all who use the service), the
duration, and the economic impact. A critical service that is down for more than
2 hours meets the first two, so the 24-hour limit decides nothing at the default
thresholds. Data losses, reputation and geographical spread are not modelled.

## 6. Dependence between risks

Three things make risks depend on each other:

1. **Drivers that vary** (section 4): a shared shock scales them together.
2. **Outages** (section 5): one duration hits many services and customers.
3. **Correlations**: a coefficient between two risks' bad years, with a
   rationale.

A correlation is a **Gaussian copula on the risks' annual losses**: each
risk's annual loss keeps its own distribution exactly, and their ranks are
joined through normal scores with the given correlations. The correlation is
between ranks of the annual losses, not between the losses themselves. A risk
with many loss-free years has a lower correlation of losses than its
coefficient (the zeros tie).

**A correlation comes on top of the drivers.** It joins the risks' own bad
luck, given their drivers; a coefficient of 0 leaves the risks as their
drivers make them. Pairwise coefficients that do not fit together are replaced
by the nearest consistent set, and the report says so (`adjusted`).

### Tail dependence: the copula (`riskmesh/domain/dependence.py`)

The Gaussian copula has no tail dependence: the further out in the tail, the
more two correlated risks' worst years come apart, which is weaker than
practice suggests in the very worst years. Two options change that, on top of
the same coefficients, and neither changes a risk's own annual loss (its
expected loss and percentiles); only how its bad years coincide with others':

- **The t-copula** with `degrees_of_freedom` ν (2 to 100, default 4). In each
  year the normal scores of a group of correlated risks (risks linked by
  correlations, directly or through others) are divided by one common
  √(W/ν), W chi-squared with ν degrees of freedom. A year with a small W is
  bad for all of them together. Its tail dependence coefficient (the share of
  one risk's very worst years that the other shares) is
  2 t<sub>ν+1</sub>(−√((ν+1)(1−ρ)/(1+ρ))): for ρ = 0.5 and ν = 4 about 0.25,
  where the Gaussian copula's is 0. As ν grows it becomes the Gaussian copula.
- **Tail stress** s (0 to 1, default 0). In 10% of the years (drawn for each
  group of correlated risks) the group's correlation matrix moves s of the way
  towards all ones: ρ + s(1 − ρ) for every two risks of the group, also those
  without a coefficient of their own. That is a valid correlation matrix for
  any s. The worst years of the total come mostly from the stressed years; the
  average correlation over all years rises by 0.1·s·(1 − ρ).

Groups of correlated risks stay independent of each other, as do risks
without correlations. The Gaussian copula without stress is the default, and
gives exactly the figures it gave before the options came in. The choice is
`analysis.copula`, `degrees_of_freedom` and `tail_stress` in the
configuration, `--copula`, `--df` and `--tail-stress` on the command line,
`GET`/`PUT /api/analysis/copula`, and *Calculation > Tail dependence* in the
desktop application. A run records a copula other than the default in its
settings, so a run with another copula is never reused; closed periods keep
their figures. The dependence bounds and the model card name the copula.

Everything else is independent: risks without a shared driver, outage or
correlation; events under a risk; the losses of the events in a year (given
the year's driver shocks).

**How much it matters** (`riskmesh/domain/bounds.py`, `riskmesh bounds`). The
total's P99 and TVaR are shown with independent risks, as modelled, and with
full correlation (comonotonic: every risk's bad year in the same year, whose
P99 and TVaR are the sums of the risks' own). Full correlation's TVaR is an
upper bound for any dependence, because TVaR is subadditive; the P99 is not
bounded by it with heavy tails, and the independent total is not a lower
bound when a correlation is negative. Where the modelled total lies in this
band shows how much the dependence assumptions carry the result.

The same check moves every pair of risks a share s of the way to full correlation,
r + s(1 - r), for s = 10%, 25% and 50%, and gives the P90, P99 and TVaR of each step.
That is a weighted average of two valid correlation matrices, so it is valid too.
The steps use the chosen copula, and all of them are exact or all are simulated
with the same draws, so the differences between them are not noise between engines.
They are a sensitivity, not an estimate.

## 7. The figures

All figures are read from the distribution of the annual loss of a risk, a
unit or the total, before or after controls.

| Figure | Definition |
|---|---|
| Expected loss | E[S] |
| Standard deviation | of S |
| P50, P80, P90, P95, P99 | the q-th percentile: the **smallest loss that at least q of the years do not exceed**. It is always a loss that can occur, never an amount between two. Where the losses jump (a fixed amount, a single possible loss), it is one of the two amounts at the jump |
| TVaR 99 | the mean of **exactly the worst 1% of the years**. Years at P99 count with the share that is needed to make up 1% |
| Exceedance curve | P(S > x) for a range of x |
| Max | the loss exceeded once in a million years (analytic) or the largest simulated year |
| Tail contribution | each risk's share of TVaR 99: its expected loss in the worst 1% of the years of the total. The contributions add up to TVaR |

P50 and P80 (a typical year, and one year in five) are the robust figures; P99 and
TVaR rest on the least certain parts of the estimates (the tails of the loss
distributions and the drivers' uncertainty) and should be read as such. The
overview and the management report therefore use P50, P80 and P90 as the key
figures (*a bad year* is P90, one in ten, everywhere) and show P99 and TVaR apart.

### What the tail figures rest on (`riskmesh/domain/soundness.py`)

A report comes with `checks`: warnings, and per risk what its tail rests on.
They change no figure, are not stored with the run, and are made again each
time it is shown. Of a run whose data has changed since, only the simulation is
judged, and a closing's run states its own precision instead.

| Tail | The losses above what was estimated |
|---|---|
| `fitted` | a generalised Pareto tail fitted to observed losses, still as it was applied. Above the largest of those losses it is an extrapolation |
| `entered` | the same form, with figures entered by hand or changed since |
| `assumed` | that of the distribution chosen, also when data stands behind the points it goes through |
| `bounded` | none: the loss has a highest value (PERT, uniform, fixed) |

A risk with several losses, or that takes services down, counts as the first of
`assumed`, `entered`, `fitted` and `bounded` that one of them has. The share of
the expected loss with each is shown.

| Warning | When | What to do |
|---|---|---|
| `too_few_years` | under 10,000 simulated years: no error can be given for P99 and TVaR 99 | more years, or the analytic engine |
| `imprecise` | the 90% interval from the simulation is wider than 10% of P99 or TVaR 99 to each side | four times the years halve it |
| `thin_tail` | a fitted tail in use that rests on fewer than 30 losses above its threshold (or than `tail_min_exceedances`, if that is higher). One applied before the number was kept: its share of the events counted then | calibrate again when more losses are recorded |
| `infinite_variance` | a loss whose tail has no finite variance (a Pareto tail with ξ of 0.5 or more) | cap the loss |
| `double_count` | two risks in the figures have the same scenario, or scenarios in one group of the scenario overlap reference data. Says the most that can be counted twice of the expected loss: all but the largest of each set | merge them, or correct their scenarios if they are different losses |
| `at_most_once` | a yearly probability (`bernoulli`), but two or more dates with an event within 365 days. The incidents and the observations are counted apart, as they can be the same events | give a rate |
| `joined_twice` | two risks with a positive correlation that also follow the same driver with variation | let the correlation be only what the driver does not explain |
| `copula_without_pairs` | a t-copula or tail stress, but no correlated risks | nothing: it has no effect |
| `dependence_left_out` | correlated risks, added up as independent | Monte Carlo |
| `estimate` | an estimate that looks like a slip: a loss or frequency far off the scale, or higher after controls than before | correct it |

`double_count` can only see risks that have scenarios. Any id will do, also
without reference data: give two risks that may be one loss the same. All risks
are still counted.

The limits (10,000 years, 10%) are ours. That there is no warning does not say
that the estimates are right. The number of years is set in `riskmesh.toml`:

```toml
[analysis]
engine = "monte_carlo"
n_trials = 100000        # 100 to 1,000,000; under 10,000 is too few for P99 and TVaR 99
seed = 42
```

**How often must it happen?** A control that costs C a year and saves s each time
its risk happens pays for itself from C / s events a year. Its expected saving is
proportional to the frequency, so for a control in the register this is its cost
over its benefit, times the frequency without it. With several risks it is their
total frequency, with their proportions kept. An annual penalty cap, and a
probability (at most one event a year), make it approximate.

The same definitions hold in every engine (Monte Carlo since
`statistics: worst-share-1`, see section 13).

## 8. The engines

### Analytic (`riskmesh/domain/compound.py`)

The annual loss of each risk is calculated without simulation: the loss of one
event is put on a grid, and the compound distribution is obtained with the fast
Fourier transform of its probability generating function. Independent risks
are added up the same way.

- **Accuracy.** The mean and standard deviation are exact. Every percentile is
  within 0.5% of the exact amount; where the curve is so flat that the amount
  is not well defined, the probability of exceeding it is within 1% instead.
  A series of grids, each ten times finer than the one before, covers small
  and very large losses together. Each result is calculated twice with
  different steps, and the grids' mean and variance are compared with the
  exact ones; if they do not agree, finer grids are used. **If that is not
  enough, the calculation stops** with an error naming the risk, instead of
  returning a figure that may be wrong.
- **Repeatability.** No randomness: the same data always gives the same
  figures.
- **Insurance.** The per-event terms map the points of one event's loss
  (before the grids) to what is kept and what is recovered, which are then
  compounded like any loss; so the net and the recovered annual loss have the
  accuracy of the gross. Aggregate terms on a policy without per-event terms
  map the covered risks' annual loss (their exact sum) point by point. A
  policy with terms per event *and* per year needs what is kept and what is
  recovered in the same year together. An event is below the deductible d, in
  the layer, or through it (above d + L); given how many of each risk's events
  are in the layer and how many go through it, what is kept and what is
  recovered are independent sums, so the net is a mixture over those counts of
  exact sums, with g(y) = y - min(max(y - D, 0), A) applied to the layer
  amounts point by point. A Poisson number of events splits into independent
  Poisson numbers of each kind; given its counts above d, a negative binomial
  is a negative binomial below d (its gamma rate given the counts is gamma
  again); one event at most has four states. Combinations less likely than
  10^-10 together are left out, and the mean is exact (gross less what the
  insurer pays, whose distribution is the annual terms applied to the exact
  recovered loss). Where there are too many events above the deductible to
  count in a few seconds (more than 200 sums of layer amounts or 60 states of
  what is kept), that report's insurance figures are simulated (100,000 years,
  seed 42) and say so, as are they when the report includes the dependence
  between the risks.

### Analytic with dependence (`riskmesh/domain/conditional.py`)

Given the drivers' shocks, risks are independent; given a few common factors,
so are correlated risks. So the engine calculates the total at a set of shock
levels and weighs the results together (a mixture), which is exact apart from
the integration over the shocks:

- **Drivers.** Gauss-Hermite quadrature over each group of drivers that act
  together, with the fewest levels (6 to 32 per driver, at most 300
  combinations) that integrate the group's expected loss given the shocks, and
  its square and cube, within 0.01% of their closed forms. Where a driver
  scales the loss, each level stands for its cell of the shocks, split into
  sub-cells as finely as the risk needs: a narrow loss times a multiplier at a
  few levels would be a staircase, and its percentiles would fall on the
  steps. The split is halved until the risk's percentiles (P50 to P99.9) move
  by less than 0.5%.
- **Correlations.** The correlation matrix is written as at most three common
  factors (within 0.005 of the given coefficients). Given the factors, each
  correlated risk's annual loss is its own distribution with its rank moved,
  and the risks are independent. The factors are integrated like the shocks,
  with enough levels that each risk's chance of its worst 10%, 1% and 0.1% is
  within 1%, and two risks' chance of being there together within 2%.
- **Tail dependence.** With the t-copula, the common scale √(W/ν) is one more
  dimension to integrate: given the factors and the scale, a risk's
  distribution function G becomes Φ((T<sub>ν</sub><sup>−1</sup>(G)·√(W/ν) −
  b·F)/√(1 − |b|²)). The scale is integrated by Gauss-Legendre quadrature over
  log W between W's 10<sup>−7</sup> and 1 − 10<sup>−7</sup> quantiles (8 to 24
  points; the small values of W, which make the tail, need points of their
  own). With tail stress, the stressed years have their own factors, so the
  levels are those of the ordinary years with weight 0.9 and those of the
  stressed years with weight 0.1. The levels are checked as for the Gaussian
  copula, against the exact tail probabilities of the t-copula (an integral
  over W of the bivariate normal's, written with Owen's T) and of the mixture,
  with at most 800 levels for a group.
- **When it cannot.** Too many drivers acting together, or correlations too
  strong or tangled for 300 levels (800 with tail dependence), raise an error
  and the analysis goes to Monte Carlo, with a note that says why (for tail
  dependence: which copula could not be integrated out). For example a
  t-copula with tail stress on three risks whose correlations need two common
  factors is simulated.

### Monte Carlo (`riskmesh/domain/risk_model.py`)

Simulates many years. Each year draws each risk's number of events, each
event's loss and each driver's shock; correlated risks are then reordered
(Iman-Conover, the same Gaussian copula), among years where their drivers'
multipliers are almost the same, so the drivers' dependence is kept. With the
t-copula, each group's scores are divided by the year's common √(W/ν) before
they are ranked; with tail stress, the stressed years take their scores from a
second set with the stressed correlations. Both are drawn after the Gaussian
scores, so the default draws exactly as before.

- **Accuracy.** Sampling error, which shrinks with the number of years. Each
  report gives the standard error of every total figure (batch means over 20
  groups of years, with a linearised estimate where it is larger). The draws
  are stratified (Latin hypercube) where the inverse distribution is cheap,
  which reduces the error at no cost to correctness.
- **Repeatability.** The same seed gives the same figures.
- **Insurance.** Each simulated event's recovery under the per-event terms is
  added up per year, from the same random numbers as the gross loss (which is
  therefore unchanged by a policy), and moves with the gross loss when
  correlated risks are reordered. The aggregate terms act on that sum.
- **Correlations in extreme years.** A correlated risk is only reordered
  among years with almost the same driver shock, so in a driver's most extreme
  years (the worst 0.1-1%) the strata are small and the correlation acts
  less: in tests, TVaR came out up to 0.4% too low.

### Which engine is used

| Where | Engine |
|---|---|
| Pages one clicks through (`exact`) | analytic, independent risks; a note says what is left out |
| Reports (`full`) | analytic with dependence where it can, otherwise Monte Carlo |
| Analysis page, `riskmesh simulate` | the one chosen |
| Scenarios | analytic, with drivers' levels but not their variation |
| Closing a period | its own method (section 9) |

## 9. Closing a period

Closed figures are frozen and must stand up later, so nobody chooses the
engine, the number of years or the random numbers (`closing-4`):

- Monte Carlo with the correlations and the drivers' variation gives P50-P99
  and TVaR, from 1 million years before and after controls, more (up to 5
  million) while a figure that must be accepted is uncertain. The random
  numbers are the same in every period.
- Every percentile gets a 99.9% interval from the ranks of the years. It
  assumes nothing about the losses, so it holds where they jump.
- An uncertain P99 of the total or a unit, or an uncertain P50 or P90 of the
  total after controls, stops the closing unless an administrator accepts
  exactly those figures with a reason (kept with the run and in the audit log).
- The analytic engine and a separate simulation without dependence must agree
  on P50, P90 and P99; if they do not, the period cannot be closed and nobody
  can override that.
- A closing run can be calculated again from its stored settings and compared
  with what was closed.

**Recalculating an old closing.** A run keeps its inputs, its settings, the
versions of RiskMesh, Python, numpy and scipy, and a hash of the program's
source (`build`). With the same method it is recalculated by a newer program
too; the answer then says which versions differ, and if the figures do, the
largest difference. With another method (`closing-4` against a later one) it is
refused. Then recreate the program: take a backup, check out the tag or commit
of the run's version, install `requirements.lock` in a new environment with the
run's Python version, restore the backup there into an empty storage, and
recalculate.

**The same data in another installation.** The random numbers of a risk follow
from the seed and the risk's id. The same estimates entered again get other
ids, and so another sample: with 10,000 years the P99 can differ by a few
percent, as between two seeds; the exact figures do not. To reproduce a
simulated figure elsewhere, move the data with a backup or an export, which
keep the ids.

## 10. Assumptions

Each of these is a modelling choice. Where it is wrong, the figures are wrong
in a known direction.

1. **Events within a risk happen independently**, at a constant rate within
   the year (Poisson), or at most once (Bernoulli). Clusters of events beyond
   what an uncertain rate (`negbin`) or a driver gives are not modelled.
2. **The losses of the events in a year are independent** and identically
   distributed, given the year's driver shocks. So are the outcomes of one
   event (a leak, an outage, a fine): a large attack makes neither the leak
   likelier nor dearer. Where they go together the tail is too light; describe
   the large attack as an event of its own, with its own losses.
3. **The tail of a loss distribution beyond the estimated points is the
   tail of the chosen family.** For a lognormal, two points fix it. P99 and
   TVaR of the year depend strongly on it. Every report says which risks have
   such a tail (section 7, *What the tail figures rest on*).
4. **Risks are independent** unless a driver, an outage or a correlation
   joins them. Unmodelled common causes make the total's tail too light.
5. **A correlation is a Gaussian copula by default.** It has no tail
   dependence: in the most extreme years, correlated risks are less likely to
   be bad together than under a copula with tail dependence. The t-copula and
   tail stress (section 6) add it, by assumption: their degrees of freedom and
   stress are judgement, not estimated from data. A driver with variation gives
   tail dependence for a reason that can be named, and is the preferred way to
   model a shared cause.
6. **A driver's shock is lognormal**, with its spread given by the 1-in-10
   multiplier. The multipliers average 1, so the expected loss is the estimate.
7. **Controls act as multipliers** on frequency and loss per event, combine
   multiplicatively, and fail independently of the events and of each other
   unless a shared weakness is stated (section 3). Its degree is a judgement.
   It raises what is left on each risk; it does not make several risks have
   their bad years together: a driver does that, or a stated chance that the
   controls all fail in a year (section 3).
   A failure rate scales the effect in every year: without such a chance, a control
   never fails for a whole year, or for several risks at once, so the tail is somewhat too light
   where many risks rest on one control. A driver with variation on those risks
   models that. The failure rates before any test (from the effectiveness
   rating) are our judgement, not taken from a source.
8. **Method translations** (ISO 27005 bands, FAIR's PERTs) are as precise as
   the method's inputs; qualitative assessments give indicative figures.
9. **Figures are for one year**, with today's estimates. Nothing is
   discounted, and a period's figures do not depend on the previous period's
   losses.
10. **Consequences that are not money** are kept apart: they are priced by
    their scale and shown next to the economic figures, never added to them.

## 11. Limitations

- **Estimates, not data.** The engines calculate the consequences of the
  estimates exactly (analytic) or with a stated sampling error (Monte Carlo).
  Neither says whether the estimates are right. The intervals in a closing are
  about the simulation only. Calibration against observed events and public
  benchmarks is available (README, *Data and calibration*) but optional. A
  risk whose observed events put its frequency estimate outside the
  calibrated 90% interval (which includes the estimate itself as a prior, so
  a few years of data never flag it), or whose largest losses have a heavier
  tail than its estimate, is put on a review list; nothing changes until
  someone applies the calibrated value or keeps the estimate, with a reason.
  An applied value keeps the estimate from before the data, and the next
  calibration starts from that, so the same events never count twice.
- **Parameter uncertainty is partial.** An uncertain rate (`negbin`, FAIR) is
  included in the distribution. Uncertainty about a loss distribution's
  parameters is not: a lognormal's P10 and P90 are taken as known. The ranges of
  `riskmesh uncertainty` add how wrong each estimate may be in size, but not in
  the shape of its tail, and add the risks up as independent, so they are rather
  too narrow. The factors behind them (1.5, 2 and 3 by source) are our judgement.
- **An uncertain rate has a widest range.** The gamma distribution reaches a
  P90 of about 2.8 times the average; a wider one is refused, not cut.
- **The tail check needs losses.** The observed tail is called heavier or lighter
  only when losses drawn from the estimate itself would look so in at most 5%
  of cases. With 50 losses a moderate difference is "undecided".
- **The P99 of a fitted tail is uncertain, and its interval a little too narrow.** The
  90% interval (`p99_interval` in `riskmesh/domain/calibration.py`) is a profile likelihood
  interval: the lowest and highest P99 of every tail that the losses do not rule out, with the
  shape between -0.5 and 3. Over samples from lognormal and Pareto losses it held the true P99
  in 82% of them with 10 losses above the threshold, 89% with 30 and 88% with 100. Where it
  missed, the true P99 was mostly above it. A parametric bootstrap held it in 53-63% and 75-77%
  with 10 and 30. So a tail needs 30 to be applied (`[calibration] tail_min_exceedances`).
  With 30 the upper end is still often three to four times the lower. The interval is about
  one event and is not carried into the year's P99 or TVaR.
- **The t-copula and tail stress reach only risks with a correlation.** The
  others stay independent in the worst years, so the stress depends on which
  pairs are entered. The dialog and the model card say how many risks and how
  much of the expected loss are reached.
- **An appetite after insurance leaves the premium out.** It is a certain cost and
  not a loss. The report says when counting it would change the verdict.
- **A probability has no room for more.** Taking a control out of a risk that is
  estimated with a probability stops at 100%, so the control's value is a lower
  bound there; its note says so. Use a rate for events that can happen twice.
- **Penalties follow the customer, not the service.** One set of terms applies to
  whichever of the customer's services is down; monthly availability and
  service credits are not modelled.
- **A supplier's failure always takes down what depends on it**, except where
  suppliers back each other up; a chance that it does not cannot be given.
- **The analytic engine's dependence is limited.** It includes drivers and
  correlations only up to 300 levels (in practice, up to three drivers acting
  on one risk and moderately tangled correlations), and tail dependence up to
  800; beyond that, Monte Carlo is used. Its checks are numerical estimates of
  the error, not a proof. With tail dependence it is also slower: each level
  is a sum of the group's risks, so a t-copula on a few risks takes seconds to
  tens of seconds.
- **The copula's parameters are not estimated.** The degrees of freedom and
  the tail stress are chosen, not fitted to data; compare the figures with and
  without them (`riskmesh bounds`) rather than treating either as the answer.
- **A probability cannot exceed 1.** A Bernoulli risk whose probability is
  scaled by a driver level or shock is capped at 1, so with a strong driver on
  a likely event the expected loss is slightly below the estimate.
- **Loss distributions that can also be extreme gains**, and very frequent
  events (a few hundred million a year, except fixed losses), can exceed the
  analytic engine's grids; it then stops and Monte Carlo must be used.
- **Monte Carlo's tail figures need many years.** With 50,000 years on the
  Omin example, P99 is within about 4% and TVaR 99 within 6-7% (90%
  intervals). Correlations act among years of similar driver shocks only, which
  weakens them slightly in a driver's most extreme years.
- **Insurance is as good as its terms.** A closed period has its figures both
  gross and net of the insurance in force (net from `closing-4`). A policy's terms are certain (no insurer default, no exclusions or
  disputed claims). Terms per event and per year together are simulated even
  by the analytic engine when many events a year exceed the deductible (in
  practice a frequent risk with a low deductible, or a negative binomial risk
  together with others).
- **Figures closed with earlier versions keep what was reported.** Known
  errors in earlier versions, and which periods they affect, are listed in the
  README (`analytic-3`, `closing-3`, FAIR version 2, and the reference cases'
  findings).

## 12. How the model is verified

- **Reference cases with known answers** (`tests/test_known_answers.py`, run in
  CI): small portfolios whose figures follow from formulas in the test
  (fixed losses with Poisson, negative binomial and Bernoulli counts, a rare
  lognormal event, controls, a driver's level, a driver varying frequency or
  loss, correlated rare events, ISO 27005, FAIR with both tails, NIS2, and insurance: a
  deductible on exponential losses, a layer of lognormal losses and an annual
  deductible and limit on whole numbers of events). The analytic engine,
  Monte Carlo and the closing method must each give the formula's answer within
  their stated accuracy. They found two errors, both corrected (section 13).
- **Engine against engine.** The analytic engine is tested against exact
  solutions and simulation (`tests/test_compound.py`), the dependence engine
  against a million simulated years (`tests/test_conditional.py`), FAIR against
  an independent FAIR simulation, and correlated Monte Carlo against an
  independent calculation of the same copula.
- **Tail dependence** (`tests/test_tail_dependence.py`). Two risks with at
  most one event a year and a fixed loss have both their events exactly when
  both are beyond their quantile, so the chance of the double loss is the
  copula's joint exceedance: a closed form (bivariate normal) or one integral
  (bivariate t). Both engines must give it, for the Gaussian copula, the
  t-copula with 4 and 10 degrees of freedom, tail stress and both together;
  and the engines must agree with each other on the P99 and TVaR of three
  correlated lognormal risks, also with a driver. Each risk's own losses must
  be unchanged, and the Gaussian copula must draw exactly as before.
- **At every closing**, the analytic engine and a separate simulation must
  agree before the period can be closed.
- **What the figures may be used for** (`riskmesh model-card`,
  `riskmesh/domain/modelcard.py`). The model card states the facts a set of
  figures rests on and derives the conditions for using it by fixed rules, so
  the same data always gives the same card; the tests check each rule. It names
  the model's owner and who validated it (`[model]` in riskmesh.toml), or says
  that it is not recorded; counts an estimate as old from when the estimate
  itself changed or was reviewed, not its description; and lists estimates that
  look like a slip (over 1,000 events a year, a very large loss, or a higher
  frequency or loss after controls than before). The tests above are run by
  RiskMesh's developers: they are not an independent validation of your use.
- **How uncertain the figures are from the estimates** (`riskmesh uncertainty`,
  `riskmesh/domain/uncertainty.py`). Each risk's frequency and loss get a
  lognormal factor with median 1 and a 90% interval from the source of the
  estimate, calibration or the risk's own value; each draw is exact. A loss
  factor stretches the annual loss exactly; a frequency factor is taken from 20
  equally likely levels. A loss factor of 2 must give the expected loss between
  half and twice today's (the 5% and 95%), which the tests check.
- **Which estimates matter** (`riskmesh sensitivity`, `riskmesh/domain/sensitivity.py`).
  Each risk's frequency and loss are moved down and up, one at a time, and the
  total is worked out again exactly. A Poisson frequency or a loss moved 20%
  moves the total's expected loss by 40% of the risk's own, which the tests
  check.
- **Which estimates could change a decision** (`riskmesh worth-knowing`,
  `riskmesh/domain/information.py`). The value of information of each estimate
  for each planned control, taken alone: the average of the better of its net
  benefit and 0 given the estimate, less the better of its average net benefit
  and 0. The errors are those of the ranges above; a control's effect has an
  error on its odds (a factor of 2, a convention). Closed formulas and a sum over
  one estimate's values, no simulation; the value of knowing everything and the
  chance of a wrong choice are over 20,000 draws. The tests check it against the
  closed formula for one lognormal factor and against plain simulation.
- **Where a KRI is heading** (`riskmesh kris --outlook`,
  `riskmesh/domain/forecast.py`, `trees.py`). Not part of the risk model: nothing
  reads it. A method other than "it stays where it is" has to be closer on the
  KRI's own past, forecasting from each earlier month. On made-up series: random
  walks keep the simple guess almost always from 24 months, a line with noise gets
  linear regression, and the 80% intervals held 73-93% of the time. A trend is
  called clear in 7-9% of series that are pure noise, but in about a third of
  random walks of 12 measurements and 12-17% from 24, so a short one says that it
  can be chance.
- **When a KRI changed level** (`riskmesh/domain/changes.py`). On made-up series a
  change of 3 standard deviations is found in 84-100%, one of 2 in 52-84%, and a
  passing one of 4 in 60-100% (24 to 60 months). It is claimed in 0-2% of pure noise,
  0-3% of straight lines and 5-8% when months resemble each other somewhat, but in
  14-26% when they do strongly, as in a random walk: that does change level, but
  without a cause. So it asks what happened, and does not say that something did.
- **How long things stay open** (`riskmesh time-to-close`,
  `riskmesh/domain/survival.py`): Kaplan-Meier with Greenwood's log-log interval,
  checked against a textbook example. A vulnerability that was fixed is dated by the
  scan that no longer saw it, so the days are too many by up to the time between
  scans. One that was open at the first scan enters the count there (left truncation),
  with the age the scan gives it. On made-up steady series this removed a false
  improvement that was otherwise found in 10 of 10. Findings count from the day they
  were found; a list that only has the open ones is not corrected for.
- **Sharing between suppliers or units** (`riskmesh compare`,
  `riskmesh/domain/sharing.py`): a Poisson-Gamma model whose mean and shape are
  learnt from them all. On made-up groups the 90% interval held the true rate in
  87-99%, and the error was up to half of that of each one's own rate; where the
  rates differ greatly it is no better. It rests on observations that are recorded
  equally well at each: one that reports less looks better than it is.
- **Best sets of controls** (`riskmesh best-sets`): every combination of up to 8
  controls; with more, those not beaten so far are built on, so a better set can be
  missed, and it says so.
- **What breaks a limit** (`riskmesh reverse-stress`,
  `riskmesh/domain/reverse_stress.py`): 100,000 simulated years after controls,
  before insurance. A year over the limit is put down to the fewest risks that
  reach it together, the largest first. The factor on the losses is found exactly
  among those years, and checked against one risk whose answer is known. Fewer
  than 50 such years are said to be few. It knows no way that no risk describes.
- **Weak links** (`riskmesh weak-links`, `riskmesh/domain/network.py`): counted
  through the registered links with the same rules for backups as the supplier
  page, which the tests compare it with. Where most passes through is Brandes'
  betweenness. It says what fails with a supplier, not how likely that is.
- **Vulnerabilities fixed too late** (`riskmesh late-fixes`,
  `riskmesh/domain/late.py`): a logistic regression with a ridge penalty on what
  was known the day each was first seen. It needs 100 with a known outcome, 20 late
  and 20 in time, on 10 days. Each part of the past is foretold from what was known
  before it, and the regression is used only when its squared error beats the share
  late at each severity by 1.645 standard errors, with days as the units. On
  made-up data it was used in none of 180 sets of pure noise, in 46 of 60 sets of
  250 with a strong pattern, and in all of those with 600 or more. An outcome counts
  as known only once it could have been late, else the quick ones would count first.
- **Common causes** (`riskmesh common-causes`, `riskmesh/domain/causes.py`): the
  drivers and the risks as the simulation has them, summed over a grid for up to 4
  connected drivers and over 100,000 drawn years for more. Checked against an
  integral and against 400,000 simulated years. Correlations are left out, and
  drivers do not affect each other. It rests on the sensitivities you have stated.
- **Weight of the experts** (`riskmesh expert-weights`,
  `riskmesh/domain/cooke.py`): Cooke's classical model with the cut-off that does
  best, and each question foretold with the weights found without it, compared with
  counting all equally. Of 60 made-up panels of 5 with 15 questions the weights
  beat equal counting on questions left out in 47%, though the two honest experts
  got 94% of the weight. So it says when equal counting is as good.
- **Seeds and the exact figure, on request** (`riskmesh bounds`). The same seed
  always gives the same figures, which checks the program; different seeds
  show whether the number of simulated years is enough for the P99 and the
  TVaR, which checks convergence (a spread above 5% is reported). Where the
  exact figure exists, the simulation's median is compared with it.

## 13. Versions

Every stored run records the versions of what calculated it, and a run made
with another version is not reused.

| Version | What changed |
|---|---|
| `analytic-3` | a series of grids instead of one per risk; earlier small losses could be rounded to 0 or up |
| `monte_carlo-3`, `closing-3` | correlated risks reordered only among years with almost the same driver shock; earlier a correlation removed the dependence a shared driver gives |
| `closing-4` | a closed period also has the total and units net of the insurance in force; the gross figures are those of `closing-3` |
| `stratified-1` | stratified draws in Monte Carlo |
| `worst-share-1` | Monte Carlo percentiles are losses that can occur (no interpolation) and TVaR is exactly the worst 1%; earlier, with many equal years, P99 could be an impossible amount and TVaR too high or too low |
| `insurance-1` | gross, net and premium in the reports (risk transfer); runs with policies in force record it, runs without keep their fingerprints |
| `insurance-2` | the analytic engine calculates terms per event and per year together exactly (they were simulated) |
| `conditional-3` | the analytic engine splits the shocks of a driver that scales the loss as finely as the risk needs; earlier, with a narrow loss, P99 could be 15% too low |
| `monte_carlo-4`, `conditional-4` | the t-copula and tail stress of the correlations; with the Gaussian copula (the default) the figures are those of `monte_carlo-3` and `conditional-3`, so stored runs are only recalculated |
| FAIR version 2 | primary and secondary loss kept apart, and the frequency's uncertainty included; earlier the mean could be too high and the tail too low |
| Changing version | an assessment keeps its version when its inputs are corrected; another version is chosen on its own (`riskmesh methods --update RISK`), with a reason, and the audit log keeps the expected loss and P99 before and after |
| FAIR version 3 | a lognormal loss tail by default (from the minimum, peaking at the most likely value, the maximum as its 95th percentile); version 2 assessments keep the bounded PERT, also when corrected |
