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
   years, how far those figures can move given how uncertain the estimates
   are, whether the losses are within the risk appetite, how few risks cause
   half of the bad years, the change since the last closed period, and the
   control most worth doing next.
2. **Key figures**: the expected loss with and without controls, P80, P99,
   TVaR 99 and the chance of any loss in a year; each with its 90% range.
3. **Risk appetite**: each tolerance point, accepted and actual chance, and
   whether it is within, outside or uncertain.
4. **The largest risks**: by expected loss, with unit, owner and P90.
5. **By unit**: the units one level down, each with the units below it.
6. **Who causes the bad years**: each risk's share of the worst 1% of years.
7. **Controls worth doing next**: the planned controls with a cost and an
   effect, by net benefit a year.
8. **Insurance** (when there is any in force): the premiums, what the policies
   recover, and the figures with and without them.
9. **Since the last closed period**: the expected loss and P99 then and now, also
   after insurance.
10. **Estimates after controls that the controls contradict** (when there are
    any): the estimate, what the implemented controls imply, and the reason
    given, or that there is none. The summary says so too when a reason is missing.
11. **How far the figures can be relied on**: the conditions from the model
    card (what the figures are fit for, and what to be careful with).
12. **About the figures**: whether the dependence is included, and the data
    fingerprint and audit log position the report was made from.

## The figures

Nothing is estimated for the report. It calculates as every other report: the
`[calculation] reports` mode picks the engine (with the dependence where the
risks depend on each other; see "Fast while browsing, full for reports" in the
README), and a simulation uses 50,000 years and a fixed seed, so the same data
gives the same report. The P99 of a unit cannot be added to another unit's: the
report says so under the table.

## How uncertain the figures are

A figure calculated from estimates is no more precise than they are. So the
amounts in the summary and the key figures are rounded to two significant
digits (380,000, not 383,141), and each key figure has a 90% range from the
uncertainty of the estimates: each risk's own factors, its source or its
calibration, with the errors of estimates of the same basis taken as shared
(see "The figures as ranges from the uncertainty of the estimates" in the
README). The range is that of `riskmesh uncertainty` around its own figure,
applied to the report's figure.

An appetite, of the whole organisation or of a unit, has three verdicts. *Outside*: breached at the estimates. *Within*:
kept at the estimates and in at least 95% of the cases they allow.
*Uncertain*: kept at the estimates but breached in 5% or more of those cases;
the report says how often and that the estimates that matter most should be
narrowed before deciding on it. A board that reads "within" can rely on it.
If the ranges cannot be calculated, the report says that the uncertainty was
not assessed and does not call the appetite within.

The controls worth doing next are valued after the insurance in force: what
the insurer would have paid is not saved by a control.

## The files

The files are written without an Office library (`riskmesh/domain/ooxml.py`):
headings, paragraphs, tables and, on slides, text boxes, tables and bars drawn
as shapes. They open in Word, PowerPoint and LibreOffice and can be edited
there: the report is a first draft for the meeting, not a locked document.
Names and other data are not translated; the report's own texts are.
