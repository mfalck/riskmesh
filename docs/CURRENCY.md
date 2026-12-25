# Currency - design draft

Status: **approved 2026-12-08; being built.** Steps 1-2 of the order of work (section 7) are done; what is left is in the [roadmap](../ROADMAP.md) under *Currency*.

## Decisions taken

- The currency is kept in the workspace's data (section 2), with the impact bands and the NIS2 threshold.
- Amounts are shown with the ISO code after the number (`1.8 mio. DKK`, `250,000 EUR`), never a symbol.
- Closed periods stay in the currency they were reported in.
- Converting is part of this item (step 4).

Today `[scoring] currency` can be set (default DKK), but nothing uses it: amounts are shown without a
currency, and the web app formats every number the Danish way whatever the currency is. This draft
says where the currency is kept, how it is shown, what a period or run records, and how amounts are
converted when the currency really changes.

## 1. What is money in RiskMesh

| Where | Fields |
|---|---|
| Risks | loss per event (the impact distribution, also per event and per consequence), FAIR loss magnitudes, method adjustments in money |
| Controls | `implementation_cost`, `annual_cost` |
| Appetite | `points[].loss` |
| Objectives | `tolerance_loss` |
| Incidents, observations | losses |
| Assets, services, customers | `value`, `outage_cost_per_hour`, `contract_value`, `own_loss_per_outage_hour`, penalties |
| Consequence scales | `base_amount` (what avoiding level 1 is worth) |
| Benchmarks | `loss_p10`, `loss_p90` (reference data already carries its own currency and rates) |
| Settings | impact bands (`[scoring] impact_bands`), the NIS2 threshold (`[nis2] significant_loss`) |
| Results | runs, closed periods (`PeriodFact`), reports, workbooks, CSV, DORA extract |

Not money: frequencies, probabilities, scores 1-5, non-monetary consequences, KRI readings.

## 2. Where the currency is kept

**Proposal: in the workspace's data**, as a small entity `Currency` (like `DatasetInfo`): the ISO 4217
code, the impact bands and the NIS2 threshold in that currency, and when and by whom it was set.

- It goes with exports and backups, so a file always says what its amounts are in. An import of a
  file in another currency is refused (convert one of them first); a file without it (older exports)
  is taken to be in the workspace's currency.
- The configuration only gives the default for a new workspace (`[scoring] currency`, per workspace
  under `[workspaces.<id>]`). Once set in the data, the data wins, and a configuration that says
  otherwise gives a warning at start, not a change.
- The impact bands and the NIS2 threshold move into the same entity, because they are amounts: they
  must change with the currency. The configuration values are the defaults for a new workspace.
  The audit trail records changes, as for all data.
- A sandbox inherits the currency of its workspace (it is copied), and results are only moved back
  when the currencies are the same.

Alternative: keep it in the configuration, per workspace. Simpler, but an export would not say its
currency, and a conversion could not change the bands and threshold in the file.

## 3. Shown with every amount

- **API:** `GET /api/currency` (code, bands, threshold), and every response with amounts carries
  `currency` at the top level (not per number).
- **Web app and desktop app:** amounts as `1.8 mio. DKK` / `250,000 EUR` according to the locale
  (the number format follows the language, item 3; until then, Danish formatting as today), with the
  code always shown. Axes and table headers say the currency once.
- **Reports, workbooks, CSV, DORA extract:** the code next to every amount column header, and in the
  "Read me" sheet / report metadata.
- **Runs and closed periods** record the currency they were made in. A period closed in DKK stays in
  DKK; comparing it with a later period in EUR says so and does not mix them.

## 4. Choosing a currency for a new workspace

When a workspace is first set up (or when `riskmesh demo` loads example data), the currency is
chosen and the currency-dependent defaults are confirmed: the impact bands and the NIS2 threshold
(EUR 500,000 under Implementing Regulation (EU) 2024/2690, shown converted at a rate the user gives).
Until then the workspace says "currency not confirmed" in the clients, but works.

## 5. Converting

Changing the code alone is refused once there are amounts. A **conversion** is a separate action for
an administrator:

1. The user gives the new currency, the rate (`1 DKK = 0.1341 EUR`), its date and its source.
2. A preview lists every amount that changes (counts per kind, examples) and everything that cannot
   be converted automatically (a distribution without a scale parameter, e.g. a custom one): those
   must be handled first, or the conversion is refused.
3. The conversion is one change: every amount in section 1 times the rate (loss distributions through
   their scale parameters, as controls' effects already do), the bands and the threshold, recorded in
   the audit trail with the rate, date and source.
4. **Closed periods stay as reported**, in their currency. The prepared figures and memo cache are
   cleared, so new runs are made in the new currency.
5. Risks show "converted from DKK at 0.1341 on <date>" until next assessed.

Rounding: amounts are kept as floats; the conversion does not round, the display does.

## 6. Not in this item

- Single amounts in another currency (with rate and source), and exchange-rate uncertainty as a
  driver: later, if needed (ROADMAP).
- Translating the user interface (item 3). The currency format follows the locale once there is one.

## 7. Order of work

1. The `Currency` entity, its defaults from the configuration, import/export rules, the bands and
   NIS2 threshold read from it, and `GET /api/currency`. Runs and periods record the currency.
2. Shown with every amount: API, web app, desktop app, reports, workbooks, CSV, DORA.
3. Choosing and confirming the currency for a new workspace (web, desktop, CLI).
4. Converting, with preview, in the API, CLI and web app.
5. README, ROADMAP, MODEL.md.

## 8. Tests (beyond the usual)

- Every amount field in the models is either converted or listed as not money (a test fails when a
  new money field is added without a decision).
- A conversion and its inverse give the original figures (within float precision), and the run's
  figures scale by the rate exactly with the analytic engine.
- A closed period's figures and fingerprint are unchanged by a conversion.
- An import in another currency is refused; one without a currency takes the workspace's.
- Every report, workbook and CSV names the currency.
