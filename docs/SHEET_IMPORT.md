# An organisation's own assessment sheet in and out

Status: built (December 2026). The first half of item 5 in the [roadmap](../ROADMAP.md): getting
existing assessments in, and a simple sheet to send out. The readable register out is still to do.

Most organisations start with a workbook of their own: a row per risk, a department, an owner and
either likelihood and consequence 1-5 or a few figures. RiskMesh reads it as it is.

## Decisions

| Question | Decision |
|---|---|
| Which columns? | Recognised from the headers, in English and Danish (`riskmesh/domain/sheet_import.py`); any field can be chosen by hand. The choice can be given a name, is saved with the import, and is used again for the next sheet of the same kind. |
| What is a row? | *score*: likelihood and consequence 1-5 (and after controls); *three_point*: min, likely and max for the events per year and the loss of one event; *draft*: only a combined score or a colour; *error*: anything that cannot be used, with every reason. |
| How are levels converted? | With the ISO 27005 method on the organisation's scoring scale (the same bands that give the 1-5 scores), so a risk lands in the band it was rated. Only when the person importing has seen the scale and confirmed it. The bands are stored with each risk. |
| Combined score or colour? | Never converted: "12" or "red" does not say what the likelihood and the consequence were. The row is listed as a draft to assess (`riskmesh sheet drafts`) and not imported. |
| Three-point estimates? | The FAIR method, with the events per year as the loss event frequency (as `riskmesh assess`). |
| Departments and owners? | Departments by RiskMesh number first (also "BU-0003 IT" as the template writes it), then own code, then name. An unknown department stops the row; rows without one can be given one. Owners by name or e-mail; an unknown owner is a warning, and the risk gets none (or keeps its own). |
| New or existing? | The sheet's own ID (or the risk's RiskMesh ID, as the template writes it), else the same name in the same department. A new version updates the same risks and keeps what the sheet does not contain (e.g. the levels after controls, the owner). Similar names elsewhere are flagged as possible duplicates, never merged. |
| What is refused? | A new assessment of a risk with control adjustments or events of its own: that needs a decision in RiskMesh. The same risk twice in one sheet. The same file twice. |
| What is kept? | The file in the raw archive with its SHA-256 (`file_kind` *assessment_sheet*), the columns, the counts, the drafts and the rows not imported. Each risk has `sheet_source`: file, sheet, row, ID, the column choice and, for levels, the scale and `from_score`. |
| Converted from a score | `from_score` stays true until the risk's estimates or assessment are changed in RiskMesh; then `assessed_on` is set. |
| Transaction | One write: the file, every new and updated risk and their audit entries, or nothing. |

## Interfaces

- **CLI**: `riskmesh sheet preview FILE`, `riskmesh sheet import FILE --confirm-scale`, `--column
  FIELD=HEADER`, `--mapping NAME`, `--unit`, `--source`; `riskmesh sheet template OUT [--unit]`,
  `riskmesh sheet drafts`, `riskmesh sheet mappings`.
- **API**: `POST /api/sheet-import/preview` and `POST /api/sheet-import` (the workbook as the body;
  `columns` as JSON, `mapping`, `business_unit_id`, `confirm_scale`), `GET /api/sheet-import/template.xlsx`,
  `/mappings` and `/drafts`.
- **Desktop**: *Import sheet…*, *Sheet to send out…* and *Drafts* on the *Risks* page.

## The sheet to send out

A workbook with a *Guide* (how to fill it in, and the scale in words), *Risks* (the department's risks,
or all, with their RiskMesh ID, drop-down lists for department and owner, and levels limited to whole
numbers 1-5) and a hidden *Lists*. Filled in, it is imported like any other sheet and updates the same
risks by their ID.

## Still to do

- The readable register out (roadmap item 5).
- Rows with several events under one risk.
- Text levels ("Low", "Høj") on a scale the user states; today only the digits 1-5 are read.
