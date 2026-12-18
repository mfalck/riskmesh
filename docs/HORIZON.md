# Risks that grow over time: a multi-year horizon - design draft

Status: **steps 1 and 2 of 5 built** (section 5). The decisions below were approved on 14 December 2026.

Today a risk has one frequency, and the model gives the loss of one year (docs/MODEL.md, section 1).
That fits risks that are much the same from year to year. It does not fit risks whose chance rises
over time, or whose cause and loss fall in different years. Post-quantum cryptography (PQC) is the
clear case. Data taken today is lost when a quantum computer can break today's cryptography. The
question is *when* to migrate, and one year cannot answer it. Climate, AI regulation and ageing
systems are similar.

This adds a **projection over several years** beside the one-year figures. It does not replace
them. Reports, appetite, closed periods and the model card keep using the one-year figures. A risk
without horizon inputs is projected as the same year repeated. **No existing figure changes.**

## Decisions

| Question | Proposal |
|---|---|
| Where the projection is shown | Beside the one-year figures: a curve per year, the horizon's total and its present value. Appetite, reports and closed periods are not changed. |
| Horizon | Chosen per projection. The default is 10 years and the maximum 30. The first year is the coming year. |
| Money | Today's prices. Inflation is left out; a *real* discount rate covers it. |
| Discount rate | Stated per projection; there is no hidden default. The organisation can save its rate (e.g. 4%). The figures are shown both undiscounted and as present value. |
| How a risk grows | Two ways, or both: a **path** (a factor on the frequency for each year) and an **arrival** (an uncertain year in which a threat becomes real, so the risk starts or changes then). |
| Where the arrival is entered | On the **threat** (docs/THREATS.md), not on each risk. Every risk that names the threat then shares the same arrival year in a trial, as it should: it is one quantum computer, not one per risk. |
| Exposure that builds up | A risk can collect exposure each year until a control stops it, and lose what is collected when the threat arrives. Exposure that is older than its *confidentiality life* no longer counts (*harvest now, decrypt later*). |
| Controls over time | A control gets an optional year from which it works in the projection. Before that year it has no effect. Its value therefore depends on *when* it is done. |
| The cost of waiting | For a control with a start year: the present value of starting it one year later, also with its cost moved one year. Timing becomes a decision with a figure. |
| Engines | Exact with the analytic engine: given the arrival year, the years are independent, so the result is a mixture over arrival years (at most 30 parts). Monte Carlo draws the arrival year once per trial. The two engines are checked against each other, as today. |
| Suppliers' readiness | A later step: a supplier's planned migration year as a control on the risks that depend on it. |

## 1. Inputs

**On a risk** (an optional `horizon` field; a risk without it is unchanged):

- `path`: a factor on the frequency for each year, e.g. `[1.0, 1.1, 1.25, ...]`. It can also be
  given as a yearly growth rate. Missing years repeat the last factor.
- `on_arrival`: what changes once the threat arrives:
  - `starts`: the risk has no events before the arrival.
  - `frequency`: a new frequency from the arrival year.
- `exposure`: for build-up risks:
  - `value_per_year`: the value of what is exposed each year.
  - `share_taken`: the share an adversary takes.
  - `confidentiality_years`: how long it stays sensitive.

  The loss in the arrival year T is the sum, over the years t before T and before the stopping
  control, of `value_per_year x share_taken`, but only for years where T - t is shorter than the
  confidentiality life.

**On a threat**: `arrival`, an uncertain year given as P10 and P90: the years by whose end it has
arrived with a 10% and a 90% chance (e.g. 2032 and 2045). It is fitted as a lognormal on the years
from `as_of`, the year it was estimated (stored, so the estimate does not move as time passes), in
the same way as the loss estimates; the median follows (here about 2037). The probability of each
year follows from it. What falls before the projection's first year counts as arrived in that year;
what falls after the horizon has not arrived. The source is stated, as for other estimates.

A risk follows the first of its threats that has an arrival. A risk whose horizon depends on the
arrival must name such a threat.

**On a control**: `horizon_from_year`, the first year it works in the projection (without it: from
the start if it is implemented, not at all if it is not), and optionally what it does to the
exposure:
- `stops_exposure`: migration stops new exposure from that year.
- `exposure_confidentiality_years`: shorter retention lowers the confidentiality life.

## 2. Results

For a scope (all risks, a unit or a category) and a horizon:

- **Per year**:
  - the expected loss with and without controls
  - P90 and P99
  - the probability that each threat has arrived by then (the cumulative curve)
- **Over the horizon**:
  - the total loss, undiscounted and as present value
  - its P90 and P99
- **Per control with a start year**: the cost of waiting one year, and the start year with the
  lowest present value of loss plus cost.
- **Notes**:
  - which risks have horizon inputs
  - what is assumed for the others (the same year repeated)
  - how much the result rests on the arrival estimate

It is available in the CLI (`riskmesh horizon`), the API (`POST /api/simulations/horizon`) and on a
*Horizon* page in the desktop application with the curves. The projection's inputs are stored with
the risk and the threat, are in the audit log, and are recorded in the run register like any other
input.

## 3. The PQC example

A worked example ships with the demo data, as a risk on the cyber side. **All figures are
illustrative, not a forecast.** Estimates of when a cryptographically relevant quantum computer
arrives vary widely between experts. The organisation must state its own estimate and its source.

**The case:**
- **What is exposed:** customer data is exchanged with partners over TLS with today's key exchange.
  An adversary that records the traffic now can decrypt it once a quantum computer can break that
  key exchange.
- **Exposure:** data worth 2 million is exchanged each year, and 10% of it is assumed to be
  recorded. It stays confidential for 10 years.
- **Threat:** *Cryptographically relevant quantum computer*, with an arrival estimated at P10 5
  years and P90 20 years from now (median about 10 years). Over 20 years, that gives a 17%
  probability of arrival by 2032, 42% by 2035 and 90% by 2046.
- **Control:** migration to hybrid key exchange (ML-KEM together with today's algorithm) stops the
  exposure from the year it is done.
- **Discount rate:** a real rate of 4%.

**Present value of the expected loss by the year the migration is done** (computed with a small
script while drafting this design; the built version will be checked against it):

| Migration done in | Present value of loss | Cost of waiting one more year |
|---|---|---|
| 2027 | 0 | |
| 2028 | 78,000 | 78,000 |
| 2029 | 166,000 | 88,000 |
| 2030 | 259,000 | 93,000 |
| 2032 | 444,000 | about 91,000 a year |
| 2035 | 667,000 | 64,000 |

**What it shows:**

- **When to migrate:** each year of waiting costs about 80,000-95,000 in present value at first.
  This is the figure to set against the migration's cost and how fast it can be done.
- **Mosca's inequality** (confidentiality life + migration time against time to the threat) is in
  it. The difference is that the time to the threat is uncertain rather than one year, and the
  answer is an amount.
- **Retention is a control too:** with a 5-year confidentiality life instead of 10, the loss with
  migration in 2032 falls from 444,000 to 184,000.
- **A one-year view misses it:** the expected loss in 2027 is close to zero, because the threat
  has not arrived. The loss is created now and is lost later.

A second, smaller risk in the example covers signatures: forged signatures on documents and code
after the arrival, until signatures are migrated. It has `on_arrival: starts` and a frequency from
then, so it has no events before the arrival.

## 4. What it does not do

- Change the one-year figures, appetite, reports or closed periods.
- Forecast technology. The arrival is the organisation's own estimate, with its source.
- Model inflation, growth of the business or changing loss sizes over time. Only the frequency, the
  arrival and the exposure change.
- Treat tail dependence between years beyond the shared arrival year.

## 5. Order of work

1. **Done.** The inputs on risks, threats and controls, with validation, audit, backup, the API and
   the Excel workbook.
2. **Done** (`riskmesh/domain/projection.py`, `RiskService.horizon_projection`). The projection in
   the analytic engine (mixture over arrival years) and Monte Carlo, checked against each other and
   against the table above, which it gives to the nearest thousand (with the arrival estimated in
   2027, `as_of: 2027`). Choices made while building it:
   - The present value counts the first year in full and discounts year k by (1 + rate)^-k.
   - Exposure is collected from the first year of the horizon; an arrival before it counts in the
     first year with nothing collected yet.
   - A control that shortens the confidentiality life (retention) applies if it works in the
     arrival year, to everything still kept.
   - `frequency_after_arrival` is a frequency with today's controls; controls with a year change it
     as they change today's frequency.
   - Within a year the risks are independent once the arrival is given (correlations and drivers are
     left out, and the notes say so). Risks that follow different threats are independent.
   - The losses are before insurance (risk transfer is not in the projection yet).
3. The results, the cost of waiting, the CLI and the API.
4. A *Horizon* page in the desktop application with the curves.
5. The PQC example in the demo data, the README, docs/MODEL.md and the CHANGELOG.
