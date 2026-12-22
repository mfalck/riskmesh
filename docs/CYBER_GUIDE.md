# RiskMesh for IT and cyber security

A short guide to using RiskMesh as the routine for information and cyber
security risk: from threats and weaknesses to controls, findings, incidents
and what to tell management. It builds on [QUICK_GUIDE.md](QUICK_GUIDE.md) and
uses the invented demo company (*File > Load example data…*). The names in
*italics* are pages in the left-hand menu.

[Dansk udgave](CYBER_GUIDE.da.md)

**Together with ContractMesh and AssuranceMesh.** The guide assumes RiskMesh on its own. If your organisation runs all
three, suppliers and services are recorded in ContractMesh, and controls, tests and findings in AssuranceMesh;
`riskmesh sync` brings them here ([how they divide the work](../README.md#one-of-three-programs)). The risks, the
controls' effects, KRIs and incidents are kept here either way.

**Keep it local.** Penetration test reports, scan results and weaknesses are
sensitive. Keep them in a workspace on your own computer or your organisation's
server, consider encryption at rest ([ENCRYPTION.md](ENCRYPTION.md)), and never
put them in tickets, e-mails or public repositories.

## 1. Set up once

### Cyber risks with figures

Describe each cyber risk as a scenario with a frequency and a loss, not as a
colour. *Risks > New risk*, risk type *cyber*:

| Risk | Events a year (min / likely / max) | Loss per event (min / likely / max) |
|---|---|---|
| Ransomware on the server estate | 0.05 / 0.2 / 0.5 | 500,000 / 3m / 20m DKK |
| Business e-mail compromise | 0.5 / 1 / 3 | 20,000 / 150,000 / 1m DKK |
| Exploit of the customer web app | 0.1 / 0.3 / 1 | 100,000 / 800,000 / 5m DKK |

These are invented examples. Use your own incidents, industry data or
calibrated experts, and say which in *Source of the estimates*: it decides how
uncertain the figures are.

With the FAIR method, a loss per event has a tail beyond its maximum: the
loss is a lognormal that starts at the minimum, peaks at the most likely value
and has the maximum as its 95th percentile, so one loss in twenty is above the
maximum. That is what cyber losses look like. Choose the
bounded PERT (`loss_tail: "pert"`) only when the maximum really is a ceiling.

### One attack, several outcomes

Ransomware with double extortion is one attack with more than one outcome:
every attack costs recovery and downtime, and some of them also leak data,
with notification, a possible fine and lost customers. Do not make the leak a
risk of its own: then each leak counts as an extra attack, and the two never
hit in the same year more often than chance. Make it one event with several
consequences instead (*Risks > New risk > Events > Add event > Add
consequence*), and say in *Happens in* how big a share of the attacks each
consequence comes with:

| Consequence | Loss (P10 / P90) | Happens in |
|---|---|---|
| Recovery and downtime | 200,000 / 4m DKK | 100% |
| Data leak: notification, fine, lost customers | 500,000 / 15m DKK | 30% |

The attack's frequency is counted once. The expected loss is recovery plus 30%
of the leak, and the bad years have both. Both engines calculate it exactly.

**A compromised supplier** works the same way: a risk that *Comes from
suppliers* (the hosting or SaaS supplier) with an event *Supplier compromised*.
If the supplier also goes down, tick *An event takes services down*, and say
in *Takes them down in* how big a share of the compromises take it down: each
of those then costs its outage hours to you and your customers. The
consequences add what the outage does not cover, such as your data leaked from
the supplier in 40% of the compromises.

### Who, how and why: *Threats*

- **Threat actors**: who could do it, such as a ransomware affiliate, an
  invoice fraudster or a careless employee. Each has a type, a motivation and a
  capability from 1 to 5.
- **Threats**: what could happen, with the MITRE ATT&CK techniques it uses.
  Example: *Ransomware through phishing or stolen VPN logins* uses phishing
  (T1566), external remote services (T1133), valid accounts (T1078) and
  encryption for impact (T1486).
- **Weaknesses**: why it could succeed here. Examples: *VPN appliance patched
  late*, *No MFA for the web app's admin logins*. Link the assets and the CVEs.

Link each threat and weakness to its risks in the risk dialog.

To check the technique IDs and see their names, upload MITRE's catalogue once
(MITRE's `enterprise-attack.json`):

```
riskmesh reference attack enterprise-attack.json
```

### Controls with ISO 27001 and ATT&CK

For each control in *Controls*:

- **its framework references**: ISO/IEC 27001:2022 Annex A, e.g. A.8.8
  (management of technical vulnerabilities) or A.5.17 (authentication
  information), and any other framework it meets (the 2013 numbers, CIS, GDPR).
  Store your catalogues and see how your controls cover them in *Controls >
  Framework coverage…* ([FRAMEWORKS.md](FRAMEWORKS.md));
- **ATT&CK mitigations** it implements, e.g. M1032 (multi-factor
  authentication), or the techniques it stops directly;
- **the effect**: the share of events it prevents or the share of the loss it
  removes (MFA on remote access might prevent 60-80% of the events that come in
  through stolen logins);
- **how soon it detects and responds**, for detective and corrective controls
  (*Detects within*, *Responds within*, in hours). With both, an outage lasts at
  most the fastest detection plus the fastest response of the controls that
  work in that incident (each fails by its failure rate);
  *Controls > Detection and response…* (`riskmesh response-times`) shows the
  outage hours that implies and whether the risk's hours after controls agree;
- **an owner**, and its cost.

Name the control on a finding: a finding with only an ISO reference counts for
no control unless you choose to count findings by reference, and a supplier's
findings never count against your own controls.

### Suppliers

*Third parties*: the suppliers and services you depend on (hosting, cloud,
payment), how long an outage costs, and their findings. A supplier that is
compromised rather than only down is a risk with several outcomes, see above. This is also what a
DORA customer's register of information needs (`riskmesh third-party dora`).

**How long may it be down?** Give each critical service its *Impact tolerance*
in hours (the maximum tolerable disruption) and the *Accepted chance a year
beyond it*. *Third parties > Impact tolerance…* (`riskmesh third-party
tolerance`) then shows, per service, the chance a year of an outage that lasts
longer, about how often, the chance of an outage beyond its RTO, and which
risks it comes from. A backup supplier caps the outage at the failover time.
State in *Failover fails in* how often the switch does not work when it is
needed: an untested failover, or a cause that hits both sides, gives the whole
outage. Not set, it is taken to always work.

**What a customer can claim.** A customer's *Penalty cap* is per outage; its
*Penalty cap a year* limits all its penalties in a year. The consequences per
customer are shown with and without it, and the reports' totals and appetite
take it off.

**Leaving a supplier.** For critical and important suppliers, record the exit
plan as data: how many weeks leaving takes, what it costs, to what, and when
it was last tested. The supplier review points out an untested plan and a
contract that ends before an exit could be completed. *Concentration* gives
the tier each supplier's exposure calls for and lists those tiered too low.

**Would it be a major incident?** *Third parties > DORA major incidents…*
(`riskmesh significance --dora`) shows how often one incident would be a
major ICT-related incident: it affects a critical service and meets at least
two other criteria. Choose the perspective: as the financial entity it is per
risk; as an ICT provider to financial entities it is per customer under DORA,
since each of them classifies an incident with its own clients and costs: how
often an incident takes its services down, longer than the duration
threshold, and major by its own loss per outage hour if you know it. Three of
the six criteria are modelled (clients affected, duration, economic impact),
and a risk without outage hours is shown as not assessable rather than 0. The
economic threshold follows the workspace's currency. The thresholds are our
reading of Delegated Regulation (EU) 2024/1772, set in `[dora]` in the
configuration: have them confirmed legally.

## 2. Is something missing? The coverage view

*Threats > Coverage* lists the ATT&CK techniques your threats use and whether
a control in place stops them, with the gaps first and ordered by the expected
loss behind them. A technique counts as covered only when the controls on it
stop it at least 90% of the time: in place, working (their failure rates) and
by how much they cut how often it happens (their frequency reduction). A
control that only reduces the loss, like backups, does not stop a technique.
The amount
with the gaps is the whole expected loss of the risks that have a gap: where to
look first, not what the gaps cost.

*Export ATT&CK Navigator layer…* writes the same as a layer for MITRE's ATT&CK
Navigator (*Open Existing Layer*), so you can show the gaps in a familiar
picture.

## 3. The routine

| How often | What | Where |
|---|---|---|
| When it happens | Record the incident. The reporting clock starts: for NIS2, an early warning within 24 hours and a notification within 72 hours of a significant incident, and the notice to the customers whose contracts ask for it. Customers under DORA get a note, as they must classify the incident and report it themselves if it is major. *Mark sent now* records each report. | *Incidents* |
| When it happens | Losses and near misses on the risk they belong to: they become the data the estimates are checked against. | *Risk events* |
| After each scan | Import the scan export (Qualys, Nessus, OpenVAS or any CSV). The file is archived as received. Then the newest CISA KEV catalogue and FIRST EPSS file as reference data (`riskmesh reference fetch all`, or *Fetch EPSS and KEV*), and look at *Exploited vulnerabilities…*: what is known to be exploited is patched first. | `riskmesh vulns import`, *KRIs* |
| Monthly | The KRIs: critical patches within 14 days, open critical vulnerabilities, findings past their due date, phishing click rate. An amber or red KRI can suggest a new level for its driver, e.g. *Patch and access hygiene*, which then moves the risks that depend on it. | *KRIs*, *Drivers* |
| After each audit or pentest | *Findings > Import list…* (CSV or Excel), mapped to your controls or to Annex A. Findings on a control count towards how often it fails, so a control with repeated findings is worth less in the figures. | *Findings* |
| Quarterly | Test the key controls, and apply the failure rate the tests suggest: a control implemented with *Implement selected* under *Decisions* then raises its risks again. Work through the risk manager's to-do list, which also lists risks whose estimate no longer matches their controls. | *Controls*, *Overview* (show as Risk manager) |
| When something fails | See what the control or supplier is linked to: risks, services and customers. It says where to look, not what the cause is. | *Dependencies* |
| Quarterly | Acceptances that have expired, or where the loss has risen since. A customer's acceptance is not your own, nor the other way round. | *Acceptances* |
| Quarterly | The coverage view: new gaps after new threats or retired controls. | *Threats* |
| Quarterly | Which security investments remove the most loss per krone. | *Decisions* |
| Yearly | Reassess the estimates, close the period, send the management report. | *Risks*, *Reports* |

## 4. What to tell management

Management does not need technique IDs. It needs:

- **What cyber costs us**: the expected loss a year, and the bad year (one in a
  hundred), on *Overview* (show as Management).
- **Whether we are within appetite**: e.g. "IT losses above 2m at most once in
  50 years" on *Appetite*.
- **What to do next**: *Decisions* ranks the planned controls by the loss they
  remove against their cost. *Plan within budget* picks the best set for a
  budget.
- **How far the figures can be relied on**: the model card. It says what the
  estimates rest on, and whether they have been checked against what happened
  (*Forecast checks*).

*Reports > Management report…* puts all of it in a Word document or a
PowerPoint presentation, in English or Danish.

## 5. Good habits

- **One scenario, one risk.** "Ransomware" and "data breach" are separate
  risks if they happen separately. Don't make one risk called "cyber".
- **Write down why.** Put the reason for an estimate in its rationale, and the
  reason for a change in the audit log. Next year you will be asked.
- **Let data correct you.** Record the incidents and losses that do happen.
  *Forecast checks* compares a closed year's forecast with what happened.
- **Few, good KRIs.** Use four or five that you actually measure every month,
  not twenty that nobody updates.
- **The gaps are a question, not an answer.** A technique without a control
  may be accepted. Record who, why and until when under *Acceptances*.

## Where to go next

- [THREATS.md](THREATS.md): threats, weaknesses and the ATT&CK coverage in detail
- [QUICK_GUIDE.md](QUICK_GUIDE.md): the desktop application in ten minutes
- [MODEL.md](MODEL.md): how the figures are calculated
- [ROLE_DASHBOARD.md](ROLE_DASHBOARD.md): the overview per role
