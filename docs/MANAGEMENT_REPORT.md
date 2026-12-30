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
   controls in place remove, the rare years (1 in 100) and the average of those
   years, how far those figures can move given how uncertain the estimates
   are, whether the losses are within the risk appetite, how few risks cause
   half of the bad years, the change since the last closed period, and the
   control most worth doing next.
2. **Needs a decision or follow-up**: appetites that are or probably are breached,
   objectives outside their tolerance, acceptances that have expired or no
   longer hold, red risk indicators, overdue findings, the largest risks
   without an owner, controls that are gone while their effect is still in the
   figures, and data from another application not fetched for a month. Each
   with who is responsible and when it is due.
3. **Key figures**: the expected loss with and without controls, a typical year
   (P50), one year in five (P80), a bad year (P90) and the chance of any loss in a
   year; the amounts with their 90% range.
4. **Risk appetite**: each tolerance point, the accepted chance, the chance at
   the estimates and the chance when their uncertainty is counted, and whether
   it is within, uncertain, probably outside or outside. Then the **limits
   changed** since the last closed period (90 days when there is none): who
   changed them, from what to what, and how many risks had their estimates
   changed in the same time. A verdict can come from a moved limit.
5. **The largest risks**: by expected loss, with unit, owner (or NO OWNER), the
   chance of it in a year and P90. P90 is 0 for a risk that happens more seldom
   than every tenth year, however much it costs; a note says so.
6. **By unit**: the units one level down, each with the units below it, and the
   risks placed on the unit above them ("own risks"), so nothing is left out.
7. **The rare years**: P99 and TVaR 99, apart from the key figures and with a note:
   few or no data reach that far, so they are an order of magnitude and a
   direction. Then **who causes the worst years**: each risk's share of the worst 1% of years, with
   the simulation's 90% margin.
8. **Controls worth doing next**: the planned controls with a cost and an
   effect, by net benefit a year, the share of its stated effect each must
   deliver to pay for itself, and how often its risks must happen for that, beside
   how often they are estimated to.
9. **Controls that did not pass their latest test**: the failure rate the figures
   use, the one the tests suggest, and the loss a year the difference makes. A
   failed test moves no estimate by itself.
10. **Insurance** (when there is any in force): the premiums, what the policies
   recover, and the figures with and without them.
11. **Since the last closed period**: the expected loss and P90 then and now; after
   insurance the expected loss and P99. The expected loss is the exact one, as in the closing; a
   difference within the calculations' own error is shown as none.
12. **Estimates after controls that the controls contradict** (when there are
    any): the estimate, what the implemented controls imply, and the reason
    given, or that there is none. The summary says so too when a reason is missing.
13. **Controls in place that are not concluded effective** (with AssuranceMesh,
    when there are any): the conclusion, the risks, and whether they count 0%, count
    by an override, or are still in an estimate entered by hand, with the loss with
    and without the effect. How much lower the expected loss would be if those that
    count 0% did work, with those not assessed yet by themselves: missing evidence
    is not a new risk. The summary says so too, and each is under *Needs a
    decision*.
14. **How far the figures can be relied on**: the conditions from the model
    card (what the figures are fit for, and what to be careful with).
15. **About the figures**: when data from other applications was last fetched, whether the dependence is included, and the data
    fingerprint and audit log position the report was made from.

## The figures

Nothing is estimated for the report. It calculates as every other report: the
`[calculation] reports` mode picks the engine (with the dependence where the
risks depend on each other; see "Fast while browsing, full for reports" in the
README), and a simulation uses 50,000 years and a fixed seed, so the same data
gives the same report. The P90 of a unit cannot be added to another unit's: the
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

An appetite, of the whole organisation or of a unit, has four verdicts. *Outside*: breached at the estimates. *Within*:
kept at the estimates and in at least 95% of the cases they allow.
*Uncertain*: kept at the estimates but breached in 5% or more of those cases;
the report says how often and that the estimates that matter most should be
narrowed before deciding on it. *Probably outside*: kept at the estimates but
breached in more than half of the cases. A board that reads "within" can rely on it.
If the ranges cannot be calculated, the report says that the uncertainty was
not assessed and does not call the appetite within.

The controls worth doing next are valued after the insurance in force: what
the insurer would have paid is not saved by a control.

## The files

The files are written without an Office library (`riskmesh/domain/ooxml.py`):
headings, paragraphs, tables and, on slides, text boxes, tables and bars drawn
as shapes. They open in Word, PowerPoint and LibreOffice and can be edited
there: the report is a first draft for the meeting, not a locked document.
Names and other data are not translated; the report's own texts are, also the
model card's conditions.
