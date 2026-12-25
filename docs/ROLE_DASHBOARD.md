# The overview per role

The desktop application's *Overview* page shows what each role looks at
first. *Show as* chooses the view, and the choice is kept on this computer for
each login. A user whose e-mail (or else name) is a person in the register
starts with that person's own view as risk owner; everyone else starts with
the general overview.

A role here is a view, not a permission: what someone may change is still
their user role (viewer, editor, admin).

## Management

The expected loss a year after controls, the bad year (P90, rounded), how many risk
appetites are exceeded, the change in the expected loss since the last closed
period, open incidents and overdue findings. Then the five largest risks with
unit and owner, and each risk appetite.

## Risk manager

What needs doing in the register, as a list with the item it is about:

- risks without an owner, and risks without an implemented control;
- risks converted from a score in an imported sheet, still to assess;
- risks due for review: past their *Next review* date or, without one, not
  reassessed for a year (counted from *Last reviewed*, else from an imported
  risk's assessment, else from the last change);
- acceptances to decide on again: expired, or the risk's expected loss or its
  loss in the worst 1% of years has risen by more than 5% since; and risks whose treatment is to accept them
  though nobody here has;
- controls whose last test failed or partly failed, and implemented controls
  not tested for a year;
- overdue findings, and units without a risk owner;
- risks whose observed events disagree with their estimate and wait for a
  decision (the calibration review list, see the README's *Calibration in the
  workflow*).

## Risk owner

One person's risks (with their level and expected loss after controls), their
controls (with the last test, and those due for one) and their open findings
(overdue first). When some of their estimates disagree with the observed
events and wait for a decision, a card says how many. The same goes for risks
due for review and acceptances to decide on.

## The figures

The scores and expected losses are those of the general overview (no
simulation). The bad year and appetite come from the calculation mode of the
pages one clicks through (`[calculation] interactive`). "A year" is 365 days
before today.

In the API: `GET /api/dashboard/role?view=management|risk_manager|owner&person_id=…&as_of=…`
gives the cards and tables of a view.
