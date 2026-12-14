# The management report

What the figures say, for management and the board, as a Word document or a
PowerPoint presentation, in English or Danish. For the whole organisation or
for one business unit (with the units below it).

```
riskmesh report board.docx --language da
riskmesh report board.pptx --unit <unit id>
```

In the desktop application: *Reports > Management report…*. In the API:
`GET /api/reports/management?format=docx|pptx|json&language=en|da&unit_id=…`
(`json` gives the figures and the summary sentences without a file).

## What it holds

1. **Summary**: a few sentences. What we expect to lose a year and what the
   controls in place remove, the bad year (1 in 100) and the average of those
   years, whether the losses are within the risk appetite, how few risks cause
   half of the bad years, the change since the last closed period, and the
   control most worth doing next.
2. **Key figures**: the expected loss with and without controls, P80, P99,
   TVaR 99 and the chance of any loss in a year.
3. **Risk appetite**: each tolerance point, accepted and actual chance.
4. **The largest risks**: by expected loss, with unit, owner and P90.
5. **By unit**: the units one level down, each with the units below it.
6. **Who causes the bad years**: each risk's share of the worst 1% of years.
7. **Controls worth doing next**: the planned controls with a cost and an
   effect, by net benefit a year.
8. **Since the last closed period**: the expected loss and P99 then and now.
9. **How far the figures can be relied on**: the conditions from the model
   card (what the figures are fit for, and what to be careful with).
10. **About the figures**: whether the dependence is included, and the data
    fingerprint and audit log position the report was made from.

## The figures

Nothing is estimated for the report. It calculates as every other report: the
`[calculation] reports` mode picks the engine (with the dependence where the
risks depend on each other; see "Fast while browsing, full for reports" in the
README), and a simulation uses 50,000 years and a fixed seed, so the same data
gives the same report. The P99 of a unit cannot be added to another unit's: the
report says so under the table.

## The files

The files are written without an Office library (`riskmesh/domain/ooxml.py`):
headings, paragraphs, tables and, on slides, text boxes, tables and bars drawn
as shapes. They open in Word, PowerPoint and LibreOffice and can be edited
there: the report is a first draft for the meeting, not a locked document.
Names and other data are not translated; the report's own texts are.
