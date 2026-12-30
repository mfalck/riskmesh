# The risk register for reading

A workbook to read or send on: one row per risk, with the figures. In English or Danish.

```
riskmesh register register.xlsx --language da
riskmesh register it.xlsx --unit IT
riskmesh register two.csv --risk "Payment fraud" --risk "Ransomware attack"
```

In the desktop application: *Risks > Risk register…* or *Reports > Risk register…*. In the API:
`GET /api/register?format=json|csv|xlsx&language=en|da&unit_id=…&risk_id=…` (repeat `risk_id` for
several risks).

## What it holds

For the whole organisation, one unit with those below it, or chosen risks:

- the risk's name, description, department, owner and category;
- the controls on it, with the status of those that are not implemented;
- the expected loss a year before and after controls, and P50, P80 and P90 after them;
- likelihood, consequence and score on the scale 1-5, before and after controls;
- how it was assessed, and whether the figures were converted from a score.

The largest expected loss comes first. The sheet *Read me* (*Læs mig*) has the date, the currency, the
number and fingerprint of the run, how it was calculated, and how to read the figures.

## What it rests on

- **One run.** Every figure comes from one stored analysis run, which can be recalculated. If the data is
  unchanged, the same run is used again. The calculation is that of the other reports (`[analysis] reports`);
  it can take up to a minute the first time when the risks depend on each other.
- **The total is the run's own.** Percentiles cannot be added up. For chosen risks only the expected losses
  are added up, and the total has no percentiles.
- **For reading.** Every import in RiskMesh refuses the workbook, also after someone has saved it again. To edit
  data in Excel, use the full export.
- **Recorded.** Each Excel or CSV file is an entry (`EXPORT`) in the audit log, with its scope, the run's
  fingerprint and the file's SHA-256. Reading the figures as JSON is not.

It holds internal figures and names of people. Do not send it to a customer: use the customer report.

## CSV for a reporting tool

The CSV file has the same figures, with English column names that stay as they are. The column `row` is
`risk` or `total`: filter on it, so that the total is not counted as a risk.

It separates with `,` and writes `1234.5`. A Danish Excel then puts each row in one column and reads `1.5` as a date. For
that, make one that separates with `;` and writes `1234,5`: `--danish-excel` with `riskmesh register`,
`danish_excel=true` in the API, or *CSV for a Danish Excel* as the file type in the desktop program, where it is chosen
beforehand when the program is in Danish. The API's `/api/reports/facts.csv` takes `danish_excel=true` too. Do not give
such a file to a reporting tool that expects the other.
