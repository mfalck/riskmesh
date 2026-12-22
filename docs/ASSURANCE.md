# Assurance reports and audit findings lists

Two kinds of auditor's paper come into RiskMesh:

1. **Your suppliers' assurance reports** (ISAE 3402, ISAE 3000, SOC 1, SOC 2): a PDF from
   the supplier's auditor about the supplier's controls.
2. **Findings lists from your own audit**: an Excel list from your external
   auditor with the observations in, for example, the assurance report you
   give your customers.

[Danish version](ASSURANCE.da.md).

> **With AssuranceMesh.** This guide is for RiskMesh on its own. When `[integration]` names
> [AssuranceMesh](https://github.com/mfalck/assurancemesh), that owns the reports and the findings, and RiskMesh refuses
> to import either. Read the PDF and the Excel list into AssuranceMesh instead (its README says how), and
> `riskmesh sync` brings them here. A draft made by RiskMesh cannot be used there: make a new one from the PDF.

## Suppliers' assurance reports: PDF → draft → review → import

The reports are laid out by each audit firm in its own way, so RiskMesh does
not import a PDF directly. It reads it into a **draft** (a JSON file) that you
review and correct, and imports the draft. Nothing is stored that nobody has
looked at.

```
pip install riskmesh[pdf]                          # the PDF reader (pdfplumber); install-windows.ps1 includes it
riskmesh assurance extract soc2-2025.pdf soc2-2025.json
# open soc2-2025.json, check and correct it
riskmesh assurance import soc2-2025.json --pdf soc2-2025.pdf --check   # what it gives, what is wrong
riskmesh assurance import soc2-2025.json --pdf soc2-2025.pdf
riskmesh assurance list                            # the reports and what to look at
```

In the desktop application: *Third parties > Assurance reports…* (*Read a
PDF…*, then *Import a reviewed draft…*). The API is under
`/api/assurance-reports` (`extract`, `preview`, `import`, `overview`).

**The PDF is read on this computer.** Nothing is sent anywhere, and no AI
service is used: the reader looks for the wording reports use, in English and
Danish. A scanned PDF (pictures, no text) is refused: run it through OCR first.

### What the draft holds

| Field | From the PDF | You check |
|---|---|---|
| `name` | the first line of the report | a name you will recognise |
| `supplier` | the supplier whose name is in the title, if one is | **always**: the name of the supplier in RiskMesh |
| `services` | — | optional: the services the report covers (names in RiskMesh) |
| `standard`, `type` | ISAE 3402 / 3000, SOC 1 / 2 / 3; type 1 or 2 (I or II) | |
| `criteria` | SOC 2: the trust services criteria covered | |
| `period_start`, `period_end` | "for the period … to …", "i perioden fra … til …" | |
| `issued_on`, `bridge_letter_until` | — | the date of the report and of a bridge letter |
| `auditor` | the audit firm named most often | |
| `opinion` | unqualified, qualified ("except for", "med forbehold"), adverse, disclaimer | **always** |
| `subservice_method` | carve-out ("partielle metode") or inclusive | |
| `subservice_organisations` | — | the subservice organisations named; those that are suppliers in RiskMesh are linked |
| `status` | `final` | `draft`, `final` or `issued` |
| `controls` | the table(s) of tested controls: objective, reference, control, test, result, sample and deviations | rows marked `"sure": false`, and the deviations |
| `cuecs` | the complementary user entity controls | `controls`: the names of **your** controls that do each |
| `found` | per field, the page it came from and whether the reading is sure | |
| `notes` | what was not found, or is to be checked | |

A tested control's deviations are read from its result: "No exceptions noted"
or "Ingen afvigelser konstateret" is 0, "2 of 40" or "2 ud af 40" is 2 in a
sample of 40. A result in other words is kept, marked unsure, with the
deviations empty: fill them in. Tables that continue on the next page are joined
when their columns are the same.

### What the import does

- The draft is checked first: a supplier, service or control that is not in
  RiskMesh, a type 2 report without a period, more deviations than the sample.
  A draft with errors is not stored.
- The PDF is archived as received (SHA-256), and must be the one the draft was
  read from.
- **Each tested control with deviations becomes a finding on the supplier**
  (source ISAE 3402, the control's reference as the control reference, the
  report's name and year), and appears in the framework coverage. It is about
  the supplier's controls, so it never counts in the failure rate of yours.
- The same report again (same supplier, name and period end) replaces it and
  updates its findings instead of adding them twice.

### What a review asks about

`riskmesh assurance list` (and the window) shows per report:

- **out of date**: more than 365 days after the period or the bridge letter;
- **no bridge letter** more than 92 days after the period;
- a **qualified, adverse or disclaimer** opinion;
- **type 1 only for a critical supplier** (the controls' operation was not tested);
- **deviations without the supplier's response**;
- **CUECs with none of your controls**: the report assumes you do something no
  control of yours does;
- **carved out and not registered**: subservice organisations whose controls
  the report leaves out, and that are not suppliers in RiskMesh;
- and the critical and important suppliers **without a current report**.

## Findings lists from your own audit (Excel)

`riskmesh findings import` (*Findings > Import list...*) reads
an auditor's list as it comes:

- **A title row above the headers** ("ISAE 3402 Payroll Portal 2025") is read:
  the report's name, its year (the last four-digit year in it), and the
  service and customer whose names are in it.
- **Report reference** is the control reference (for example `A.8.8`), stored
  as it is written; 2013 numbers count under the 2022 controls through the
  catalogue's 2013 column.
- **Description, Recommendation and Comment** are put together in the
  finding's description.
- A column whose name ends in **Responsible** is the owner; one ending in
  **Contact** is the auditor's contact.
- **Closed rows**: a row with a grey background is closed, and so is a row with
  the status *Closed*. When only one of them says closed, the row is closed and
  shown with a warning. `--closed-fill D9D9D9` picks another colour. Only
  `.xlsx` has colours; a CSV uses the status column.
- An unknown status ("Partly remediated") is read as open, with a warning.

```
riskmesh findings import audit-2025.xlsx --type audit --source "External audit 2025" --date 2026-03-31 --check
riskmesh findings import audit-2025.xlsx --type audit --source "External audit 2025" --date 2026-03-31 \
    --service "Payroll Portal" --customer "Town A" --year 2025 --status OPEN
```

What you give (`--report`, `--year`, `--service`, `--customer`) wins over the
title row; `--status` is used where the list gives none. The dialog in the
desktop application shows what was read from the title, for you to correct
before anything is stored.
