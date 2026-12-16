# RiskMesh in ten minutes

A short guide to the desktop application, built on the invented demo company.
Each step says where to click and what to look at. The names in *italics* are
pages in the left-hand menu or menu items; in Danish they are translated
(*Help > Language…*).

[Dansk udgave](QUICK_GUIDE.da.md)

## 1. Start with the demo

```
riskmesh gui
```

*File > Load example data…* loads an invented company with seven risks,
controls, incidents and findings. It is marked as demo data, and nothing in it
is real. *Help > Guided tour of the demo data* lists the next steps; a
double-click goes there.

Use a workspace of its own for the demo (*File > Switch workspace…*), so your
own data and the demo never mix.

## 2. The overview: what do I look at first?

*Overview* shows the whole register: the number of risks, the expected loss a
year, and the largest risks. *Show as* changes the view:

| Show as | For | Example in the demo |
|---|---|---|
| Management | the executive board | the expected loss is about 850,000 DKK a year, one year in a hundred costs 6m or more, and *IT risk tolerance* is exceeded |
| Risk manager | whoever keeps the register | *Fire at headquarters* has no owner; four risks have no implemented control |
| Risk owner | one person | Jane Doe (CIO) owns *Database outage* and *Ransomware attack* and five controls |

If your login's e-mail or name matches a person in the register, RiskMesh
starts with your own view as risk owner.

## 3. Assess a risk

*Risks > New risk*. A risk needs:

- **a unit** (where it lives in the organisation) and **an owner**;
- **how often** it happens: min, likely and max events a year
  (e.g. a database outage 0.5 / 2 / 4 times a year);
- **what one event costs**: min, likely and max
  (e.g. 20,000 / 80,000 / 400,000 DKK);
- **the source of the estimates**: judgement, data or calibrated experts.
  This says how uncertain the figures are.

The dialog shows the expected loss and the level as you type. *Inherent* is
without controls, *residual* is after the controls in place.

**Already have a spreadsheet?** *Risks > Import sheet…* reads your own register
as it is (English or Danish column names). You see every row before anything
is stored. A combined score or a colour is kept as a draft to assess: it does
not say what the likelihood and the consequence were. *Sheet to send out…*
makes a workbook for a department to fill in and send back.

## 4. Add a control and see what it is worth

*Controls*: link the control to the risks it acts on, and say what it does:
the share of events it prevents, or the share of the loss it removes.

Example: *Four-eyes approval of payments* halves the events of *Payment fraud*.
The expected loss falls from about 177,000 to 88,500 DKK a year, for 25,000 DKK
a year.

*Decisions* ranks the planned controls by what they remove against what they
cost. *Plan within budget* picks the best set for a budget. In the demo,
*Call-back verification of new payees* is the first to do.

## 5. The organisation, also across the lines

*Organisation* is the line organisation: units, sub-units and their risk
owners. The figures of a unit include the units below it.

*Matrix* looks across the lines: by product, project or country. Add a
dimension (e.g. *Product*), its values, and choose the value of each unit. A
risk that several values share counts in each of them, but only once in the
total. *Dependence* includes the risks that have their bad years together.

## 6. Appetite: how much may we lose?

*Appetite* holds statements such as "IT losses above 2m at most once in 50
years". RiskMesh compares them with the calculated loss curve. In the demo,
*IT risk tolerance* is exceeded: the chance of losing more than 2m is 2.4%, not
2%.

## 7. The bad years

*Analysis > Run* calculates the whole register: the expected loss, the bad
year (P90, P99), and the loss curve. *Aggregation* and *Heat map* show it by
unit and level. *Sensitivity* shows which estimates the total depends on most:
spend your time on those.

*Model card…* says what the figures rest on, and what they may be used for.

## 8. Report and close

*Reports > Close period* freezes the figures of a month, quarter or year.
Closed figures never change, and the next report shows the change since.

*Reports > Management report…* writes a Word document or a PowerPoint
presentation for the executive board, in English or Danish. It contains a
summary in sentences, the key figures, appetite, the largest risks, who causes
the bad years, the controls worth doing next, and how far the figures can be
relied on.

## 9. Keep it alive

| How often | What | Where |
|---|---|---|
| when it happens | record incidents and losses | *Incidents*, *Risk events* |
| each quarter | the risk manager's to-do list | *Overview*, show as Risk manager |
| each quarter | test the controls | *Controls* (a failed test raises the risk) |
| each year | reassess the risks | *Risks*, or send the sheet out |
| each closing | close the period, send the report | *Reports* |

Everything you change is in the *Audit log*, with who, when and why.

## Where to go next

- [MODEL.md](MODEL.md): how the figures are calculated
- [SHEET_IMPORT.md](SHEET_IMPORT.md): your own sheet into the register
- [ROLE_DASHBOARD.md](ROLE_DASHBOARD.md): the overview per role
- [MANAGEMENT_REPORT.md](MANAGEMENT_REPORT.md): the report for the board
- [THREATS.md](THREATS.md): threats, weaknesses and MITRE ATT&CK
