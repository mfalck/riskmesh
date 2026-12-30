# mesh_erm_eval

From untidy sheets to ERM figures that say what they rest on. It reads losses, expert ratings, declarations and links,
says how far they can be relied on, and calculates the year's losses with **RiskMesh's own engine**, so there is one set
of figures.

Three rules: no row disappears in silence, no large loss is removed or cut off, and no single score stands for how good
the data are.

## Try it

```
mesh-erm-eval ingest losses.xlsx ratings.xlsx --out eval --tenant fjordby --scope drift --kind exercise --as-of 2026-12-31
mesh-erm-eval evaluate eval/fjordby/drift
mesh-erm-eval simulate eval/fjordby/drift --years 100000 --seed 42
mesh-erm-eval report   eval/fjordby/drift
```

`py -m mesh_erm_eval` does the same without installing the command. The folder then holds `report.md`, `report.json`,
`quarantine.csv`, `flags.csv`, `risks.csv`, the snapshot `data.json` and the trail `trail.jsonl`.

With the folder of `start_mesh.py`, AssuranceMesh's findings and declarations come along. Close the programs first; the
folder is only read:

```
mesh-erm-eval ingest ratings.xlsx --mesh F:/mesh-data --out eval --tenant fjordby --scope drift --kind exercise
```

## What a sheet can hold

A sheet is recognised by its name or its columns. Headings can be English or Danish, in any order, with rows above them.

| Sheet | Needs | Can have |
| --- | --- | --- |
| Losses / Tab | unit, date, amount | currency, id, risk, supplier |
| Ratings / Vurderinger | risk, expert, measure (score, frequency, loss), likely | low, high, currency, date, basis |
| Risks / Risici | id, name | unit |
| Findings / Fund | id, subject | title, severity, state, kind (finding, SLA breach), found on, due |
| Attestations / Erklæringer | supplier | title, period end, valid until, carve-outs, CUECs, CUECs followed up |
| Links / Afhængigheder | from, to | from kind, to kind, one of, chance |
| Coverage / Dækning | unit, start, end, covered | reason |
| Correlations / Korrelationer | risk a, risk b, coefficient | |
| Calibration / Kalibrering | expert, question, low, likely, high, answer | |
| Overrides / Undtagelser | rule, subject, reason, approved by, valid until | |

- **Low, likely and high** are the values the expert is 5%, 50% and 95% sure the true one is below. A frequency is events
  a year, a loss is per event. Both need a low and a high value.
- **Other headings**: `--mapping map.json` with `{"losses": {"Brutto ekskl. moms": "amount"}}`.
- **What can be read in two ways goes to quarantine** until you say which: `--decimal ,` for 1.234, `--day-first` for
  03/04/2026, `--assume-currency` for amounts without a currency, `--rate EUR=7.46` for other currencies.
- **Merged cells**: a name, text or date holds for every row it covers. An amount merged over several rows does not.
- A sheet with a `tenant id` column stops the run if a row is another tenant's. So does a file already read for another
  tenant, or as the other kind of data (`exercise` or `customer`), under the same `--out`.

## What comes out

- **Losses of the past**: median, MAD, IQR and trimmed mean beside the mean and the largest loss. Lasting changes of level
  are dated. A month nobody has said was reported is `unknown`, not a month without losses.
- **The experts**: Krippendorff's alpha, Kendall's W, the spread, and one estimate from several (`--method median`,
  `huber` or `calibrated`). Calibrated weights are used only if they foretell questions left out better than equal weights.
- **What each estimate rests on**: freshness, losses reported, carve-outs and the experts' spread, each by itself. There
  is no total from 0 to 100: fresh ratings do not make up for a declaration that leaves the backup out.
- **What depends on what**: single points of failure, sets of two or three, and how far today's findings, expired
  declarations and broken service levels can reach.
- **The year's losses**: quartiles, VaR and CVaR, also if the lowest or the highest expert is right, and if the risks go
  wrong together. Independent risks are checked with the exact engine (FFT).
- **Flags**: when a person must look first, above all a risk rated low despite an open finding, an expired declaration, a
  carve-out or a CUEC nobody has followed up. A figure is *provisional* while a flag is open. An override answers one
  flag with a reason, an approver who did not rate the risk, and a date it runs out. It never changes a figure.

## Limits

- The loss per event is a lognormal through the middle and high values, and the rate a gamma through the same. The low
  value is used for the spread between experts, not for the curve. The tail above the high value is an assumption.
- *Lowest* and *highest expert* are chosen for the frequency and the loss apart, so they are the outer ends, not one
  person's view.
- The losses of the past are held against the estimates, but do not change them. Calibrate in RiskMesh for that.
- When nobody says which months were reported, the years are counted from the first loss to the last, so losses a year
  are probably too high.
- The chance that a failure is passed on is stated by a person. It is never in the loss figures.
- The approver of an override, and the account in the trail, are names, not signatures. The trail shows a line that is
  changed; it cannot stop someone from writing a new trail. Keep the last hash, which is in the report, elsewhere.
- AssuranceMesh does not say whether a CUEC is followed up, so it counts as not followed up. Its controls are linked to
  your risks in the sheet *Links*.
- A new `ingest` replaces the snapshot of the same tenant and scope. The trail keeps its hash and what was read.
- The same snapshot, seed and version give the same figures. `--as-of` is part of the snapshot; without it, it is today.
