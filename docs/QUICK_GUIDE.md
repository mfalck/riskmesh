# RiskMesh in ten minutes

A short guide to the desktop application, built on the invented demo company.
Each step says where to click and what to look at. The names in *italics* are
pages in the left-hand menu or menu items; in Danish they are translated
(*Help > Language…*). The menu starts with the ten pages most need: click *Show all
pages* at the bottom of it to see them all.

[Dansk udgave](QUICK_GUIDE.da.md)

## 1. Start with the demo

```
riskmesh gui
```

Or use the shortcut, if RiskMesh was installed with the
[install script](INSTALL_WINDOWS.md).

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
*Call-back verification of new payees* is the first to do. With *Also
insurance* the plan can choose a proposed policy too.

If the program says that the controls contradict an estimate after controls,
correct one or the other. If the estimate is right all the same, write why with
*Explain an estimate*.

## 5. What do we do about the risk?

The risk's dialog has *Treatment and review*: reduce it, transfer it, avoid it
or accept it, why, and when it is next reviewed.

*Acceptances* records who has decided to live with a risk, why, how much of it,
and until when. We, a customer and a regulator accept apart: none stands for
another. An acceptance is up for a new decision when it expires, or when the
expected loss, or the loss in the worst 1% of years, has risen by more than 5%
since. RiskMesh never accepts anything
itself, and no figure depends on it.

*Insurance* holds the policies, with their deductible, limit and premium, and shows
the loss before and after them. The demo has a cyber and a property policy.

## 6. What hangs together?

*Dependencies > What failed* lists the controls and suppliers that failed at
something, and what they are linked to. In the demo, *Four-eyes approval of
payments* failed its last test, with *Payment fraud* behind it, and four risks
have no implemented control. *Follow the links* starts from any control,
supplier, service, customer, risk or finding and shows what it touches and what
stands behind it. A link is not a cause: it says where to look.

## 7. The organisation, also across the lines

*Organisation* is the line organisation: units, sub-units and their risk
owners. The figures of a unit include the units below it.

*Matrix* looks across the lines: by product, project or country. Add a
dimension (e.g. *Product*), its values, and choose the value of each unit. A
risk that several values share counts in each of them, but only once in the
total. *Dependence* includes the risks that have their bad years together.

## 8. Appetite: how much may we lose?

*Appetite* holds statements such as "IT losses above 2m at most once in 50
years". RiskMesh compares them with the calculated loss curve. In the demo,
*IT risk tolerance* is exceeded: the chance of losing more than 2m is about
2.4%, not 2%, and that of losing more than 0.5m about 17%, not 10%.

## 9. The bad years

*Analysis > Run* calculates the whole register: the expected loss, the bad
year (P90), and the loss curve. P99 is shown apart: few data reach that far, so read
it as a direction, not an amount. *Aggregation* and *Heat map* show it by
unit and level. *Sensitivity* shows which estimates the total depends on most:
spend your time on those. *Worth knowing* shows which estimate could change whether
a planned control pays for itself, and so is worth looking into before you decide.

Do bad things tend to happen together? *Calculation > Tail dependence…* tries
that out: what the bad year costs if the risks fail at the same time more often
than their correlation says.

*Model card…* says what the figures rest on, and what they may be used for.

## 10. Report and close

*Reports > Close period* freezes the figures of a month, quarter or year.
Closed figures never change, and the next report shows the change since.

*Reports > Management report…* writes a Word document or a PowerPoint
presentation for the executive board, in English or Danish. It contains a
summary in sentences, the key figures, appetite, the largest risks, who causes
the worst years, the controls worth doing next, and how far the figures can be
relied on.

## 11. Keep it alive

| How often | What | Where |
|---|---|---|
| when it happens | record incidents and losses | *Incidents*, *Risk events* |
| each quarter | the risk manager's to-do list | *Overview*, show as Risk manager |
| each quarter | test the controls | *Controls* (a failed test raises the risk) |
| each quarter | decide on acceptances that have expired | *Acceptances* |
| each year | reassess the risks | *Risks*, or send the sheet out |
| each closing | close the period, send the report | *Reports* |

Everything you change is in the *Audit log*, with who, when and why.

## Share data safely

To show someone a problem or an example with real data, make an anonymous copy
first: *File > Anonymise a file…* ([ANONYMISE.md](ANONYMISE.md)).

## With ContractMesh and AssuranceMesh

RiskMesh works on its own, as in this guide. If you also run ContractMesh and
AssuranceMesh, suppliers, services and customers are kept in the first, and
controls, tests, findings and assurance reports in the second. `riskmesh sync`
brings them here, and RiskMesh refuses to change them. The risks, the estimates
and what a control is worth stay in RiskMesh. A control
that AssuranceMesh does not conclude to work counts 0% of its effect: *Not
concluded effective…* under *Controls* shows which.

## Where to go next

- [CYBER_GUIDE.md](CYBER_GUIDE.md): RiskMesh for IT and cyber security
- [MODEL.md](MODEL.md): how the figures are calculated
- [SHEET_IMPORT.md](SHEET_IMPORT.md): your own sheet into the register
- [ROLE_DASHBOARD.md](ROLE_DASHBOARD.md): the overview per role
- [MANAGEMENT_REPORT.md](MANAGEMENT_REPORT.md): the report for the board
- [RISK_REGISTER.md](RISK_REGISTER.md): the risk register in Excel, for reading
- [THREATS.md](THREATS.md): threats, weaknesses and MITRE ATT&CK
