# Changelog

## Unreleased

### Untidy sheets and expert ratings (`mesh_erm_eval`)

- **A new command, `mesh-erm-eval`**: reads losses, expert ratings, declarations
  and links from Excel and CSV files with changing headings, and findings and
  declarations from AssuranceMesh. A row that cannot be read for certain goes to
  quarantine with the reason. It gives robust measures of the losses, how far the
  experts agree, single points of failure, and flags for a person, e.g. a risk
  rated low while a finding behind it is open. The year's losses come from
  RiskMesh's own engine, and every step is in a trail. See
  [mesh_erm_eval/README.md](mesh_erm_eval/README.md). RiskMesh's own figures and
  data are not changed by it.

### Installation

- CoreMesh 0.2.3, the version ContractMesh and AssuranceMesh ask for, so that all
  three can be installed together. No figure changes.

### Security

- A database password is hidden in more cases when an address is shown (CoreMesh 0.2.2).
- Calls to ContractMesh and AssuranceMesh on this computer never go through a
  proxy that is set for the network.

### CSV files

- **CSV files that open in columns in a Danish Excel**: separated with `;` and with `1234,5`. Choose it as the file type
  when the risk register is saved, with `--danish-excel` in `riskmesh register` and `riskmesh anonymise --key`, or with
  `danish_excel=true` in `/api/register` and `/api/reports/facts.csv`. Without it the files are as before.
- The key to an anonymised file shows æøå correctly in Excel.

### Decisions

- **A decision log**: the question, the options, what was chosen, by whom, why
  and on which assumptions. The figures it was based on are kept with it, it is
  locked once taken, and it is marked when a loss has risen, an early signal
  (KRI) has turned red or its date has passed. *Decision log* under *Reporting*,
  `riskmesh decision-log`, `/api/decision-log` and a sheet in the workbook. No
  figure depends on it. An earlier RiskMesh leaves the decisions out when it
  reads an export made now.
- **Worth knowing**: which estimate is worth improving, because it could change
  whether a planned control pays for itself (the value of information). Per
  estimate what a study is worth a year at most and where the choice turns, and
  per planned control the chance that today's choice is wrong. *Worth knowing*
  under *Calculations*, `riskmesh worth-knowing` and
  `POST /api/simulations/value-of-information`. Nothing else changes.

### Through the organisation

- **Risks by unit**: a page to click down through the organisation on. Each unit
  has the risks of every unit below it, with the expected loss before and after
  controls, how bad a bad year is, whether the unit is above its limit, and how
  many of the controls work, work partly, are not shown to work or do not work.
  The bad years are worked out for each unit's risks together and never added up.
  *Risks by unit* under *Status* in the desktop application. No figure changes.

### One loss counted twice

- **An analysis warns when it counts risks that may be the same loss**: two with
  the same scenario, or with scenarios in one group of the scenario overlap
  reference data. It says how much of the expected loss can be counted twice at
  most. On the *Analysis* page, in `riskmesh simulate` and in the API's `checks`
  (`double_count`). No figure changes, and all risks are still counted.

### How sure a fitted tail is

- **A tail fitted to observed losses comes with a 90% interval for its P99**, in
  *Data > Calibration*, `riskmesh calibrate` and as `tail_uncertainty` in the
  API's answer.
- **Changed: a fitted tail can only be applied with at least 30 losses above its
  threshold**, about 150 in all; it was 10 of 50. With fewer it is shown for
  guidance. `[calibration] tail_min_exceedances` sets another limit, 10 or more.
  A change of it is recorded in the audit log.
- A tail already in use stays. An analysis warns when it rests on fewer than 30.
- The desktop program shows the lines about the fitted tail in Danish.

### What the tail figures rest on

- **Every analysis says what P99 and TVaR 99 can bear**: whether enough years
  were simulated, which assumptions do not fit together, and for each risk
  whether the tail of its loss is fitted to observed losses, entered by hand or
  only assumed. On *Analysis*, in `riskmesh simulate` and `riskmesh runs show`,
  and as `checks` in the API's answers. No figure is changed, and nothing is
  stored with the run. The rules are in `docs/MODEL.md`.

### Controls that are not concluded effective

**With AssuranceMesh configured, the next sync can raise the risks after controls.**
See what it would do first with `riskmesh sync --preview`, which changes nothing.
Without AssuranceMesh nothing is different.

- **Corrected**: the question whether a risk's one estimate is from before or
  after its controls said that their effect is counted, also of controls that
  count 0% for now. It now names them and says when they count, and so does
  `riskmesh residual-check --before`. The API says it per control (`counts`).
- **A control counts only while AssuranceMesh concludes that it works.** The sync
  reads the latest conclusion on each control's design, implementation and
  operating effectiveness. One that is ineffective, partly effective, not assessed
  or out of date (a test failed since, an earlier version, past its review, or older
  than `[integration] max_conclusion_age_days`, 365) counts 0% of its effect. The
  effect that was built into its risks is taken out, and its move of a driver taken
  back, and both return when it is effective again. A failure rate lets a partly
  effective control count for the share of the time it works. The sync lists each
  risk's expected loss before and after, also in the audit log.
- **Recent proof that it ran.** One that runs continuously or at least monthly also counts
  0% when the last proof that it ran is more than 90 days old, a quarterly one after
  185 and a half-yearly after 365 (`[integration] max_proof_age_days`). It needs an
  AssuranceMesh that says when the control last ran; with an earlier one nothing is
  asked.
- **Not assessed yet is shown apart** in the management report and *Not concluded
  effective…*, with how much lower the expected loss would be if the control works, so
  that missing evidence is not taken for a new risk.
- **An override** lets the effect count until a day, with a reason. It ends early
  when the conclusion changes, and there is none for a control concluded
  ineffective. In *Not concluded effective…* under *Controls*, with `riskmesh
  unproven-effects --override` and `PUT /api/controls/{id}/assurance-override`.
- **Estimates entered by hand do not follow**, as nobody knows what else is in
  them. Those lower than the verified controls support are named under *Decisions*,
  in the residual check, the management report and `GET /api/unproven-effects`.
- **A control retired in AssuranceMesh** has its effect taken out by the sync
  itself. `--take-out-effects` is only needed with an AssuranceMesh that does not
  serve its conclusions: with one like that no figure follows them, and the sync
  says so.

### Controls that fail together

- **Shared weaknesses**: say which controls tend to fail together, to what degree
  and why, for example because the same subcontractor runs them. The figures after
  controls then count less than independent controls would remove, down to only
  the best single one. Each risk's loss is shown as stated, with independent
  controls and if they always failed together. *Appetite and correlation* in the
  desktop application, `riskmesh shared-weaknesses`, `/api/shared-weaknesses` and
  a sheet in the workbook. No figure changes until one is stated, and the
  estimates in the register are never changed. An earlier RiskMesh leaves them
  out when it reads an export made now.
- **Years when they all fail**: give a shared weakness the chance that all its
  controls fail for a whole year, on every risk at once, for example when a
  subcontractor does. The expected loss, P90 and P99 are shown without such years
  and with them. Off until a chance is given: no figure changes before that.
  `riskmesh shared-weaknesses --chance`, `/api/shared-weaknesses/failures`.
- **If the risks hang together more than stated**: *Check dependence* and
  `riskmesh bounds` also show the total's P90 and P99 with every pair of risks moved
  10%, 25% and 50% of the way to always together. It changes no other figure.
- *Corrected*: the check of a service's tolerance used the outage hours without
  the drivers' levels, though every other calculation counts them. It changes
  only where a driver that affects the loss is not at level 1.

### Danish throughout

- **The rest of the desktop application is in Danish** when Danish is chosen:
  confirmations, input dialogs, file dialogs, progress and status messages, the
  painted charts, the guided tour of the demo data, and the errors shown when
  something is refused. Those errors were always in English, also where
  a translation existed. A new text in a message box, a dialog or an error
  without a translation now fails the tests.
- *Corrected*: a choice in an input dialog, such as an example to load, could be
  translated and then not be recognised when it was chosen.

### A shorter menu

- The desktop application starts with the eleven pages most need: *Overview*,
  *Risks by unit*, *Risks*, *Controls*, *Third parties*, *KRIs*, *Incidents*, *Findings*, *Weak
  links*, *Reports* and *Organisation*. **Show all pages** at the bottom of the
  menu shows the other 29, and the choice is remembered. Nothing is removed, and
  a page opened from elsewhere, such as the guided tour, shows in the menu.
- *Corrected*: the window could not be made smaller than about 1750 x 1130, because
  every page made it as large as the largest. It now fits a laptop's screen, and a
  page that needs more has scroll bars.
- All the pages are in six groups instead of seven, with submenus for those used
  less often, and opening a group shuts the others. A field at the top finds a
  page by its name (Ctrl+K), and *Go to* in the menu bar has every page.

### Further questions

Five questions that the registers and the estimates can answer together, under
*Further questions* in the desktop application. They only read: nothing is
stored, no figure of the risk model depends on them, and there is no new package.

- **What breaks the limit** (a reverse stress test): which risks reach a loss you
  cannot bear, alone or together, and how many times larger the losses must be
  before it happens more often than you accept. `riskmesh reverse-stress`,
  `POST /api/simulations/reverse-stress`.
- **Weak links**: which supplier, subcontractor or asset takes most services down
  with it, also when no service names it, which two only do so together, and
  where most passes through. `riskmesh weak-links`, `GET /api/weak-links`.
- **Fixed too late**: which open vulnerabilities will probably not be fixed in
  time, by a logistic regression on your own scans. It is used only when it has
  done better on your own past than the share late at each severity; else it says
  what is missing. `riskmesh late-fixes`, `GET /api/late-vulnerabilities`.
- **Common causes** (a Bayesian network of the drivers): how often several risks
  happen in the same year, and, when one has happened, which others are now more
  likely. `riskmesh common-causes`, `POST /api/common-causes`.
- **Weight of the experts** (Cooke's classical model): whose estimates should
  weigh most, from a file of questions with a known answer, and their combined
  answers to the others. `riskmesh expert-weights`, `POST /api/expert-weights`.

### Early signals

- **Trend and forecast for a KRI**: a linear regression with an interval, and a
  forecast six months ahead with the chance that it is red then. Several methods
  are tried on the KRI's own past, among them linear regression, a random forest
  and gradient boosting, and one is used only when it has been closer than the
  guess that the KRI stays where it is. Otherwise that guess is the forecast.
- **Whether incidents follow a KRI** (Poisson regression), and **months where the
  KRIs together are unusual** (an isolation forest). Both say when there is too
  little data. *Trend and forecast…* under *KRIs*, `riskmesh kris --outlook`,
  `GET /api/kris/{id}/outlook` and `/api/kris/unusual-months`. No figure depends
  on any of it, and there is no new package to install.
- **When a KRI changed level**, e.g. after a change of supplier (CUSUM), with the
  months it can have been. A steady rise and a KRI that wanders are not changes.
- **Time to close** for vulnerabilities and findings: the share closed within 14,
  30 and 90 days with its interval, by severity, with those still open counted
  (Kaplan-Meier), and whether the last half year is faster than before. What was
  open already at the first scan counts from that scan. *Time to
  close…*, `riskmesh time-to-close`, `GET /api/time-to-close`.
- **Compare suppliers and units**: how often something happens at each, drawn
  towards the others the less it has been followed (hierarchical Bayes), and what
  the others say of it as a benchmark. *Compare…* under *Data and calibration*,
  `riskmesh compare`, `GET /api/evidence/compare`.
- **Best sets of controls**: for each first-year cost, the set of planned controls
  that saves the most (a Pareto front), and which controls are in them all. *Best
  sets…* under *Decisions*, `riskmesh best-sets`, `GET /api/decisions/best-sets`.

### Customers

- **A customer can fetch its own report**, with a token that opens that report
  and nothing else. Somebody prepares a copy, reads it, and an administrator
  releases it; the customer never sees figures nobody has read. A release can be
  withdrawn, a token revoked, and the audit log has both and the first fetch.
  *Customer report… > Customer's own access…* under *Third parties*,
  `riskmesh third-party release` and `token`, and `/api/customer-report`. It
  needs `[auth]` with a login. A backup made now cannot be restored by an
  earlier RiskMesh.

- **The customer report says more, and says what it leaves out**: the open findings
  about the customer's services, what the suppliers' auditors say with their
  reservations, where a control was tested, and how many controls and findings are
  not shown. **Read the next one before you send it.** "Agreed deadline" and "none
  recorded" replace wording that promised more than was known.

### Corrected

- **Trend and forecast** count only real measurements, not the months filled in
  between them; a long gap stops the history there, and a KRI that never varied
  gets no forecast. Incidents that only share a season with a KRI are not said
  to follow it, and skewed figures are called unusual less often.
- **Comparing suppliers and units**: several cases in one record count as fewer
  than as many on their own, so a difference is claimed less often. The page
  says that one that reports less looks better.
- **What pays**: the investment plan names the best set when every set can be
  tried, says when a better one may exist, and says when a control has no price.
  *Worth knowing* says why its answer can differ.
- **The risk register** shows the chance a year and what an event costs, and
  says that exact figures rest on judgements. The two are the last columns of
  the CSV file.
- **Customer reports**: penalties, open points and exit can be left out of a
  draft (`--leave-out`, `leave_out`). After a restore, what customers could
  fetch is withdrawn until someone releases it again.
- **The management report** asks for a decision on suppliers with a serious
  point, and names a responsible person that is not in RiskMesh.
- **Controls** on the overview are counted: how many passed their latest test,
  instead of one average.
- Dates in a file are read one way in the whole file.
- With segregation of duties on, someone else than who recorded a decision takes
  it, and someone else looks back on it. A decision from an earlier day needs
  where it is written down, as the figures kept with it are today's.
- `riskmesh sync` keeps the link to our own control when the wording of what a
  report expects of us is corrected, links a carved-out supplier that is
  registered, and takes end dates from the contract itself, saying so when
  ContractMesh has two. **With ContractMesh connected, a customer's contract
  dates are changed there.**
- *Compare* says what it compares, and what is missing in the data about
  suppliers is called *To look at*, not findings.

- **A KRI about vulnerabilities has no value when nobody has looked.** Without a
  scan, or when the newest is more than 45 days old, it is *no data* and says
  why, where it was green before. Set the limit on the KRI (`max_scan_age`) if
  you scan less often. The two about exploited vulnerabilities also need their
  catalogue (CISA KEV, EPSS). The months without a scan are left out of the trend
  and the forecast, and the management report names a KRI without a value.
- *New KRI* and *Edit KRI* open without an error in the Danish view.
- **"A bad year" is the P90 everywhere**: one year in ten is worse. The risk register
  and the customer report used the words for the P80, which is now "one year in five".
  No figure changes.
- **The panels are in Danish in the Danish view**: suppliers, stress test and
  concentration, *Plan within budget*, the run and the chart under *Analysis*, scenarios,
  objectives, findings, *Reports* and the demo banner. Amounts in remarks are written as
  the amounts beside them, and what another program owns is named in words.
- **Controls whose effect is not in the figures are said to be.** When a control is
  tied to a risk with one estimate, nobody has said whether that is the loss before
  or after the control, so nothing was counted, without a word. Now the desktop
  program asks, *Decisions > Before or after controls…* and `riskmesh residual-check`
  list the risks, and `--before "<risk>"` counts the effect or `--included "<risk>"`
  says that it is in the estimate. **No figure moves until you answer.** With
  `residual_check = "require"` a period cannot be closed before.
- **A control that failed in one place is not hidden by a later test that passed in
  another.** With tests from AssuranceMesh, the latest test in each place counts, and
  the worst of them is the control's.
- **Every CVE of a finding is kept.** A finding with a row per CVE kept only the last,
  so an exploited one could be missed.
- **A scan closes only what the same scanner found**, and a scan imported late is read
  in its place. The register is rebuilt from the archive at the next import, or now
  with `riskmesh vulns rebuild`. **Open vulnerabilities and their KRIs can rise.**
- **A KRI's history begins at the first scan** instead of being built up from the dates
  in it, which looked like a rise.

### Reports to read

- **A risk register in Excel and CSV** for the whole organisation, a unit or
  chosen risks: owner, controls, expected loss before and after controls, P50,
  P80, P90 and scores, in English or Danish. Every figure and the total come
  from one stored run. It is for reading: every import refuses it, and each
  file is recorded in the audit log. `riskmesh register`, `GET /api/register`,
  and *Risk register…* under *Risks* and *Reports*. See docs/RISK_REGISTER.md.
- **The customer report in Word, and in Danish**: `riskmesh third-party report
  NAME report.docx --language da`, `GET /api/customers/{id}/report.docx`, and
  *Customer report…* under *Third parties*. The page to print has the same
  content. It now leads with P50, P80 and P90, with P99 apart, and the supply
  chain shows which service each provider is behind. Amounts in English are
  written 1,234 instead of 1.234.

### Security

- **A misspelt setting is refused.** RiskMesh used to ignore a key it did not
  know, so `mod = "local"` under `[auth]` left login off without a word. Now any
  unknown key or table stops RiskMesh with the key's place and the setting that
  was probably meant. **Check your riskmesh.toml before upgrading.**
- **The database password is never shown.** `riskmesh config show` and
  `riskmesh workspaces` printed the password in `RISKMESH_SQL_URL`; it is now
  `***`.
- **Sign-ins and refusals are logged** to the `riskmesh.security` log, with the
  user, address and route: password and single sign-on sign-ins, failed ones,
  too many attempts, and requests refused for a missing login or role. Never a
  password, token or body. `riskmesh serve` logs successful sign-ins too.
- **A user closed at the identity provider is let in for less long.** A session
  from single sign-on lasts 8 hours (`[auth.oidc] session_hours`), and an SSO
  user's API tokens at most 30 days. Local users are unchanged.
- **The audit log records the user's id**, beside the name: a name can be given
  to someone else after a user is deleted. New entries have hash version 2,
  which covers the id; earlier entries keep version 1 and still verify.
- **Every API route has a role someone chose.** A test lists each route with the
  role it needs and fails when one is added or changed, so an administrator's
  route cannot come in with the default role unnoticed.

- **The audit log belongs to another database role** (Docker setup): the API can
  read it and add to it, but not change, empty or drop it. `db-setup` and the
  new `db-protect` do it on the next `docker compose up -d`. See docs/DOCKER.md
  for upgrades that change the table and for `restore --force`.
- **`audit verify` no longer calls an unproven log OK.** Without anchors, or with
  newest entries they do not cover, it says NOT PROVEN with exit code 3 (0 is
  proven, 2 failed). **Check scheduled jobs that look at the exit code.**
  `--against` holds the log against a copy of the anchors kept elsewhere
  (`audit anchors --export`), which finds a log that was rewritten as a whole.
- **A key put in the storage is found.** `verify` reports an API key that was not
  issued by RiskMesh, or whose owner, secret or expiry was changed.
- **A restore is logged**, and one that would lose anchors is refused unless
  `--accept-lost-anchors` says so.
- **Segregation of duties covers the ways around it**: deleting, importing,
  creating a finding already closed, accepting a finding, recording an
  acceptance, and preparing, closing and reopening a period.

### Changed

- **P50, P80 and P90 are the key figures; P99 and TVaR stand apart.** The
  management overview shows the bad year as P90 (it was P99), and the management
  report has P50, P80 and P90, rounded and with their ranges. P99 and TVaR 99 are
  in a section on the rare years that says how far to trust them. They are still
  calculated, closed and used for insurance. **"A bad year" in the report now
  means one in ten, not one in a hundred.**
- **How often must it happen before an investment pays?** *Decisions*, `riskmesh
  decisions`, the API and the management report show it for every control, beside
  the estimate. *How often must it happen?* and `riskmesh decisions --must-happen`
  answer it for amounts you type, for the rare and large events whose likelihood
  nobody knows.
- **CoreMesh 0.2.0**, by address and checksum as before, the version ContractMesh and
  AssuranceMesh now use, so the three can be installed in one environment. It only adds
  to 0.1.0 (single sign-on and sign-in records for those two); nothing RiskMesh uses changed.
- **A driver of the loss also changes how long outages last**, as a control's effect
  does. **Figures move** for a risk with outage hours and a driver with a loss
  sensitivity.
- **A whole CVSS score in a scan is read as one.** "5" was taken as Qualys level 5
  (critical) also in a CVSS column, and "7" was refused.
- **An investment plan for the appetite also spends on objectives** outside their
  tolerance.
- **A control's effect on the P99** is limited to that of all controls together. A
  value that is a lower bound, because a probability cannot exceed 100%, says so.
- **A simulation has 50,000 years and seed 42 by default** (it was 10,000 and a new
  seed each time), also in `POST /api/simulations`. `seed: null` gives other years.
- **The stress test lists who must be told and within how many hours**
  (`notify_within`), counted from the discovery. `notification_deadlines_missed`,
  which held the deadline against the length of the outage, is gone from the API.
- **The register marks a rare but severe risk** whose 5x5 score is low.
- **The management report** gives each risk's chance a year, explains a P90 of 0, uses
  one expected loss per risk, shows the margin of the shares, has the model card's
  conditions in Danish, and says when the premium would break the appetite.
- **`riskmesh sync` works for a user whose name has æ, ø, å** or another letter
  outside ASCII. It stopped with an error before.
- **`riskmesh sync --unit` takes the unit's name or number**, not only its id.
- **A synced change names the entry** in the other application's audit log.
- **A supplier backed up everywhere** is no longer "not linked to any service".
- **The approximation's TVaR** is the average of exactly the worst 1% of years.
- **The management report shows what needs a decision**, with who is responsible
  and when it is due; controls that failed their latest test and what that leaves
  out of the figures; limits changed since the last closing, by whom; head
  office's own risks; and how old data from other applications is. An appetite
  kept at the estimates but breached in more than half of the cases they allow is
  now *probably outside*. See docs/MANAGEMENT_REPORT.md.
- **Closing on data not fetched for a month needs a reason**, as does closing while
  the effect of a control that is gone is still in the estimates.
- **The investment plan** shows P99 with the dependence between risks, and says
  when an appetite is kept only at the estimates.
- **DORA: the share of clients is of those that use the affected service**
  (Delegated Regulation (EU) 2024/1772, art. 9(1)(a)), so an outage of a critical
  service above two hours is a major incident. **Your figures may rise.** NIS2
  names the risks judged by their amount only, and that the lower of EUR 500,000
  and 5% of turnover applies.
- **A test with a sample counts by its items** in a control's failure rate, and a
  finding that came from a counted test no longer counts twice.
- **An assurance report counts as current only when it gives assurance**: not when
  the opinion is adverse, disclaimed or missing, nor a type 1 for a critical
  supplier. Services it does not cover are named.
- **Reports from AssuranceMesh keep their exceptions**, their findings are on the
  supplier, and which of your controls do a CUEC is kept across syncs.
- **How a control test was done is kept** when the test was moved from RiskMesh to
  AssuranceMesh: `riskmesh sync` replaced its tester, method, sample, exceptions,
  evidence and dimension with the import's stand-ins.
- **Supplier concentration** finds a supplier's risks through what it takes down,
  with their P99, a scenario of losing the supplier until the exit is done, and
  groups by parent company and country. A backup that runs on the other one, or
  is owned by the same group, is named. So are a backup without failover figures,
  a critical supplier without a risk, and a risk on a service without outage hours.
- **The check of the loss tail is a test**: it used to call the tail heavier or
  lighter in about half of the cases where the estimate was right.
- **A kept estimate comes back** after a year, or when the data has moved.
- **Outages are calibrated from single events**; a row of several gives only an
  average. An observation can say 0 hours, so its loss counts.
- **Backtests** leave risks with unknown amounts out of the loss tests, and take
  several test years together.
- **An uncertain rate wider than the model can express is refused**; it used to be
  cut without a word. Slips in ordinary distributions (gains, a few extreme losses
  that decide the average) are named on the model card.
- **A control works on any named loss distribution**; its effect used to be 0 on a
  gamma, for example. FAIR controls can act on the secondary loss, and the
  method's line says the median, mean, P99 and shape used.
- **EPSS counts each CVE once** and says that it is about exploitation somewhere,
  not at you. **Your indicator's value may fall**; check its limits.
- **Closing a period.** Not before it has begun; early or more than two months
  late only with a reason, and marked. Where users sign in, a closing needs an
  anchor (`[audit] require_anchor`). The scales are kept with the period, and a
  comparison says when they changed.
- **An acceptance needs an end date and a reference**, cannot be rewritten, and
  is also up for a new decision when the loss in the worst 1% of years has risen
  by more than 5%. `riskmesh acceptances add` needs `--until` and `--reference`.
- **Deleting a recorded control test, a finding or an acceptance needs a reason**,
  also a control whose tests would go with it.
- **A method's version is changed on its own, with a reason**
  (`riskmesh methods --update`), also when the earlier version was not wrong. A
  changed `method_version` in an ordinary update is refused.
- **Numbers given as text** in an estimate (`"1e3"`) are refused.
- **An old closing is recalculated by a newer program** when the method is the
  same, and the largest difference is shown; it used to be refused.
- **An imported finding is not matched by title and date** to one with another
  reference or from another report, and the import says which were matched so.
- **A finding that is accepted** counts as open until the day it was accepted, so
  the history of a KRI no longer changes. An accepted finding keeps who, why and
  until when.
- **The shared parts are in CoreMesh**, a library RiskMesh now depends on: the
  hash chain and anchoring of the audit log, single sign-on, the HTTP guards
  (security headers, host check, body limit, sign-in attempts), private files and
  safe JSON. RiskMesh's own names still work, and nothing it stores changes.

### Added

- **Try RiskMesh in the browser.** A GitHub codespace starts it with PostgreSQL and
  invented example data, with nothing to install (docs/DOCKER.md). With login on, the
  API's page `/docs` has an *Authorize* button for the token.
- **The links drawn.** On the *Dependencies* page, *Follow the links* has a
  *Drawing* tab next to the lists: the chosen item in the middle, what stands
  behind it to the left and what it touches to the right, one column per step,
  each line with the link's words. Failed items are red, items that need
  attention orange, and those covered by a backup supplier dashed. Double-click
  an item to follow it. It draws the same analysis as the lists and only reads.

- **One action followed through the three programs.** The API takes the caller's
  correlation id (`X-Correlation-ID` or W3C `traceparent`), or makes one, sends
  it back, and keeps it in every audit entry the request writes, with whom a
  calling application says it acts for (`X-On-Behalf-Of`, a statement, never a
  right). A sync sends one id, and the person who runs it, to ContractMesh and
  AssuranceMesh. Entries get hash version 3, which covers both; earlier entries
  still verify.
- **When RiskMesh last synced**: `riskmesh sync --last`, `GET
  /api/integration/syncs`, and at the bottom right of the desktop program, in
  amber when it is more than a week ago or never.
- **An analysis request can say what it answers.** `POST /api/simulations` takes
  `request` (the application, the request's id, its question and the control
  status it was based on). RiskMesh records it with the run in the audit log
  and never calculates with it; a stored run can answer several requests.
- **Settings and builds in the audit log.** The first change under other settings
  or another version of RiskMesh records them, and a stored run keeps a hash of
  the program that made it.
- **The model card** names the model's owner and validator (`[model]`), estimates
  that look like a slip, risks without an owner, and when data was last fetched
  from ContractMesh and AssuranceMesh. An estimate no longer looks new because
  its description was changed.
- **Control tests** say who tested, how, on how many items, how many failed and
  where the evidence is; they are fetched from AssuranceMesh too.
- **Filters in the audit log** by user, action and days.
- **Dependencies: what an item is linked to.** From a control, supplier, service,
  customer, risk or finding, RiskMesh follows the relations already registered
  and lists what it touches and what stands behind it, with the number of steps
  and the way there, and whether a backup supplier covers it. It also lists the
  controls and suppliers that failed at something, with the risks, services and
  customers they are linked to, and the risks no implemented control reduces.
  A link is not a cause, and no figure depends on it. On the new *Dependencies*
  page, in `riskmesh dependencies` and at `/api/dependencies`.
- **Risk acceptances, treatment and review dates.** An acceptance records who
  accepted a risk, when, why, how much of it and until when; ours, a customer's
  and a regulator's are apart. It keeps the expected loss the risk had, and is
  up for a new decision when it expires or that loss has risen by more than 5%.
  A risk also has a treatment with its reason, and the dates of its last and
  next review. On the new *Acceptances* page, in the risk's dialog, `riskmesh
  acceptances`, `/api/acceptances`, the workbook and the overviews per role.
  Nothing is accepted automatically and no figure changes.
- **Tail dependence: the t-copula and tail stress.** Correlated risks can be
  joined by a t-copula with chosen degrees of freedom (2-100, default 4)
  instead of the Gaussian copula, and their correlations can be stressed in
  the tail: in 10% of the years every correlation of a group of correlated
  risks moves a chosen part of the way towards 1. Neither changes a risk's own
  losses. Both work in Monte Carlo (and so in a closing) and in the analytic
  engine with dependence, where the t-copula's common scale is one more
  dimension to integrate and the stressed years a second set of factor levels;
  where the analytic engine cannot integrate them out within 800 levels, the
  figures are simulated with a note that says why. Chosen with
  `analysis.copula`, `degrees_of_freedom` and `tail_stress` in the
  configuration, `--copula`, `--df` and `--tail-stress` on the command line,
  `GET`/`PUT /api/analysis/copula`, and *Calculation > Tail dependence* in the
  desktop application. The dependence bounds (`riskmesh bounds`) and the model
  card name the copula. The Gaussian copula without stress stays the default
  and gives exactly the figures it gave before; a run records any other
  copula in its settings, so it is never reused for another, and closed
  periods keep their figures. Engine versions `monte_carlo-4` and
  `conditional-4`, so stored runs are recalculated once. Checked against known
  answers (the joint tail of two Bernoulli risks, from the bivariate normal and
  t) and the engines against each other (`tests/test_tail_dependence.py`,
  docs/MODEL.md section 6).
- **Controls from AssuranceMesh show their number**, first in the name: "DRI-02 Restore test", except
  those moved from RiskMesh, whose key is only their name again. The next
  `riskmesh sync` renames those that are here. Commands that take a control's name then
  need the new one, or the id.
- **A control's type comes from AssuranceMesh** with `riskmesh sync`, and is changed there. Before, every
  control was preventive here until someone changed it. **If you moved controls to AssuranceMesh before this,
  check their type there first**: corrective and directive ones became preventive in the move.
- **More of the desktop program is in Danish**: every finding on *Third parties*, and the lists on *Controls*,
  *Objectives*, *Owners* and *Appetite*.
- **ContractMesh and AssuranceMesh.** With `[integration]` in the configuration, suppliers, services and
  customers are kept in ContractMesh, and controls, their tests, findings and assurance reports in AssuranceMesh.
  `riskmesh sync` brings them in with the same ids; RiskMesh refuses changes to what they own and keeps what it
  models (a service's redundancy, failover and outage cost; a control's effects, cost and lifetime) as its own.
  A restore, an import of an export and sandboxes are not limited. Without `[integration]` nothing changes.

- **The command line signs in when login is on.** With `[auth] mode` other than
  `none`, `riskmesh` asks for the password of `--user`, or takes an API token
  from `RISKMESH_TOKEN`. The audit log records that user alone, and the roles are
  those of the API. **This is a change for scripts:** give them a token.
- **Estimates after controls that the controls contradict are said or
  explained.** The controls' values, the investment plan and the management
  report name them. A reason can be given (`riskmesh residual-check --explain`,
  *Explain an estimate*), which holds while the figures do. With
  `residual_check = "require"` in `[audit]` a period cannot be closed until each
  is corrected or explained.
- **Insurance in the investment plan** (`include_insurance`, `--insurance`, *Also
  insurance*): the plan can choose proposed policies, and judges savings and
  appetites after insurance.
- **How robust the investment plan is**: the share of its effect each control
  needs to pay for itself, and what the plan gives if the controls only do half
  of what is stated.
- **Closed periods also after insurance** (`closing-4`): the expected loss, P99
  and TVaR of the total and units net of the insurance in force, and the premium,
  frozen with the gross figures, which are unchanged. In trends, comparisons, the
  CSV and the SQL views (`eal_net`, `p99_net`, `tvar99_net`, `premium`).
- **A failover can fail.** A service can state the chance that the switch to a
  backup does not work when it is needed (`failover_failure`, *Failover fails
  in*). In those events it is down for the whole outage, in every engine and
  view. Not set, the failover always works, as before, and the concentration
  view names those services. The stress test and the concentration view also
  show the cost when no failover works.
- **Backup groups for a service.** A service can name more than one group of
  suppliers that back each other up (`redundancy_groups`, *More backup groups*):
  a supplier is replaced only by one of its own group.
- **An investment plan for the appetite.** `for_appetite` (`--for-appetite`, *Also
  for the appetite*) spends what is left of the budget on bringing the risks
  within the appetite, even at a net cost, and says which steps are for it.
- **Insurance in the management report**: premiums, the average recovery, and the
  year in a hundred with and without it.
- **A closed period can be recalculated after the data changed.** A closing's run
  keeps its inputs (risks, units, correlations), covered by the audit log.

- **Outages in a share of the events.** A risk can say that only a share of
  its events take its services down (`outage_share`, *Takes them down in*), e.g.
  a compromised supplier that only goes down in half of the compromises. Both
  engines, the impact tolerance and the NIS2 significance use it.
- **An annual cap on a customer's penalties** (`penalty_annual_cap`, *Penalty
  cap a year*), over all outages and risks. Each customer's consequences are
  shown with and without the cap, exactly in both engines. The simulation
  (reports, period closing) also takes the cap off the totals, the units and
  the appetite: a year's excess is shared among the risks by their penalties
  to that customer. The exact engine (pages, decisions) says that its totals
  are an upper bound, and by how much on average. The customer report uses the
  capped figures.
- **Findings count for their own control.** A finding named to a control
  counts only there. One with only an ISO reference counts for no control
  unless you choose it (`--by-reference`, `by_reference`): then it is shared by
  the controls with that reference (each gets 1/n), never against a detective
  control, whose job is to find things. The control's row says how many such
  findings there are. A finding on a supplier (a deviation in its assurance
  report) never counts against our own controls.
- **The exit plan as data** for a supplier: how long leaving takes, what it
  costs, to what, and when it was last tested (DORA art. 28(8)). The supplier
  review asks about untested exit plans, a contract that ends before an exit
  could be completed, and a plan without an alternative. The supplier
  concentration now gives the tier each supplier's exposure calls for, before
  redundancy (a redundant supplier of a critical service is still critical to
  it), and lists the suppliers tiered too low.
- **A tail beyond the maximum for FAIR losses (FAIR version 3).** By default a
  FAIR loss is a lognormal fitted to all three points (from the minimum,
  peaking at the most likely value, the maximum as its 95th percentile), so
  losses beyond the maximum are possible, as cyber losses are, while the mean
  stays below the maximum. A range too wide for a sensible tail is refused.
  `loss_tail: "pert"` keeps the bounded PERT, and so does an assessment with a
  PERT shape. Version 2 assessments keep their figures, also when their inputs
  are corrected; updating one from version 1 keeps its PERT. The model card
  counts assessments by method version.
- **DORA major incidents.** `riskmesh significance --dora`, `GET
  /api/significance/dora` and *Third parties > DORA major incidents…* show how
  often one incident would be a major ICT-related incident: it affects a
  critical service and meets at least two of the modelled criteria (clients
  affected, duration, economic impact). Two perspectives (`--perspective`,
  `[dora] perspective`): as the financial entity, per risk; or as an ICT
  provider, per customer under DORA, how often an incident takes its services
  down (each one it must classify), longer than the duration threshold, and
  major by its own loss per outage hour. A risk without outage hours is listed
  as not assessable, never counted as 0. The economic threshold follows the
  workspace's currency (EUR 100,000 or DKK 750,000 unless configured; other
  currencies must set it). The thresholds must be confirmed legally; data
  losses, reputational impact and geographical spread are not modelled.
- **NIS2 significance counts only incidents of network and information
  systems**: cyber risks and risks linked to a service, a supplier, a threat or
  a non-physical asset. The others (e.g. customer churn, key personnel) are
  listed as left out.
- **Detection and response times (FAIR-CAM).** A control can say how soon it
  detects an incident and how soon it is contained and restored
  (`detection_hours`, `response_hours`). `riskmesh response-times`, `GET
  /api/controls/response-times` and *Controls > Detection and response…* show
  the outage hours and their cost those times imply, and whether the risk's
  outage hours after controls agree. Each control works or fails on its own
  by its failure rate, so a fast control that often fails is backed by a
  slower, reliable one.

- **Impact tolerance per service.** A service can state how long it may be
  down (`tolerance_hours`) and the chance a year of an outage beyond it that
  is accepted (`tolerance_probability`). `riskmesh third-party tolerance`,
  `GET /api/third-parties/tolerance` and *Third parties > Impact tolerance…*
  show per service the chance a year of an outage beyond it, about how often,
  the hours beyond it, the chance of an outage beyond its RTO, whether that is
  within the accepted chance, and the risks it comes from. Exact for Poisson,
  negative binomial and Bernoulli frequencies (thinning), with failover to a
  backup supplier capping the outage. The demo's portal and meter data hub
  have a tolerance. Danish texts and guide.

- **Insurance terms per event and per year together, exact.** The analytic
  engine no longer simulates a policy with a deductible or limit per event and
  an annual aggregate deductible or limit: given how many events are in the
  layer and how many go through it, what is kept and what is recovered are
  independent, so the net is a mixture of exact sums (`insurance.joint_net`,
  docs/MODEL.md). It is checked against a case that can be counted exactly and
  against Monte Carlo for Poisson, Bernoulli and negative binomial risks.
  Where too many events a year exceed the deductible to count, the figures are
  still simulated, with a note. Version `insurance-2`.

- **Outages checked against what they cost.** An observation can say how long
  the outage lasted (`outage_hours`) and what was paid to customers
  (`penalties_paid`). Calibrating a risk with outage hours backtests each
  observed outage: the model's cost of an outage of exactly that length
  against its actual cost, and the predicted penalties against those paid.
  A model more than twice or less than half the cost puts the risk on the
  review list. The outage duration is calibrated from the observed hours
  (`riskmesh calibrate --apply --outage`, `outage` in the API, a check box in
  the calibration dialog), and the loss per event is calibrated on what is
  left after the outage's cost, so it is not counted twice. The demo's hosting
  outages have their hours and penalties: the model puts them at 3.4 times
  what they cost.

- **One event, several outcomes.** A consequence of an event can happen in a
  share of the events only (`probability` on the consequence, *Happens in* in
  the consequence dialog): ransomware where every attack costs recovery and
  30% also leak data, or a compromised supplier that leaks your data in 40% of
  the cases on top of the outage. The frequency is counted once and the
  outcomes come in the same events, instead of separate risks that count the
  attacks twice. Both engines calculate it exactly (a new known-answer test),
  and the cyber guide (English and Danish) shows how.

- **Calibration in the workflow.** A risk whose observed events disagree with
  its estimate says so: the estimate outside the calibrated 90% interval of
  the frequency, or a fitted loss tail heavier than its own. The calibrated
  value and its interval are one click away (*Calibration…* on the risk's
  profile), *Data > To review* lists the risks waiting for a decision, and the
  risk manager's and risk owner's overviews count them. Nothing changes by
  itself: applying the calibrated value or keeping the estimate ("seen, kept")
  is a decision with a reason in the audit log, kept with the risk
  (`calibration_review`), and the risk stays off the list until new events are
  recorded. `riskmesh calibrate --review`, `--keep REASON` and
  `--apply --reason`; `GET /api/calibration/review`,
  `GET /api/risks/{id}/calibration/check`, `POST /api/risks/{id}/calibration/keep`
  and `reason` in `.../calibration/apply`. Danish texts in the desktop
  application.

- **The multi-year projection, exact** ([docs/HORIZON.md](docs/HORIZON.md), step 2 of 5):
  `RiskService.horizon_projection` gives the loss of each year of a horizon of up to 30 years and of
  the horizon as a whole, undiscounted and as present value at a stated real rate: the expected loss
  with and without controls, P90 and P99, and the chance that each threat has arrived. Exact in the
  analytic engine as a mixture over the arrival years, checked against Monte Carlo and against the
  PQC example in the design. The CLI, API, cost of waiting and a desktop page are the next steps.
- **Insurance in the demo company.** The `demo` dataset has a cyber policy in
  force on the ransomware and data breach risks and a proposed property policy
  on the fire at headquarters, so the analysis shows gross and net and
  Decisions has an insurance alternative to compare with the controls.
- **Risk transfer: insurance.** A policy (`InsurancePolicy`) covers one or
  more risks with a deductible and limit per event, an annual aggregate
  deductible and limit, and a premium; it is in force or proposed. Every
  analysis shows the total gross, net and net plus premium (`insurance` in the
  report: per policy what it recovers, its expected loss ratio and cost of
  transfer, and the appetite on the net total). The analytic engine applies the
  per-event terms exactly to the loss of one event, and aggregate terms exactly
  to the covered risks' annual loss; a policy with both, see above. Monte Carlo sums each event's recovery per year from the same random
  numbers, so the gross figures are unchanged. The decisions value each policy
  as an alternative to a control (`GET /api/decisions/insurance`, *cost per
  P99* for controls and policies), and the investment plan shows the net
  figures and the proposed policies. `riskmesh insurance list|values|add|update|remove`,
  `/api/policies`, an *Insurance* page in the desktop application, the net
  curve on its *Analysis* page, an *Insurance* sheet in the Excel workbook, in
  backups and the audit log. Reference cases with known answers in
  `tests/test_known_answers.py`; `docs/MODEL.md` (section 3) has the model.

- **Suppliers' assurance reports** (ISAE 3402, ISAE 3000, SOC 1, SOC 2;
  [docs/ASSURANCE.md](docs/ASSURANCE.md)): `riskmesh assurance extract` reads
  the PDF on this computer (the optional `pdf` extra, pdfplumber) into a draft
  to review: standard and type, period, auditor, opinion, carve-out or
  inclusive, the tested controls with sample and deviations, and the CUECs,
  each field with its page and whether the reading is sure. The reviewed draft
  is checked and imported with its PDF archived; each tested control with
  deviations becomes a finding on the supplier. `riskmesh assurance list`
  (*Third parties > Assurance reports…*, `/api/assurance-reports`) shows what a
  review asks about: out of date, no bridge letter, a qualified opinion, type 1
  for a critical supplier, deviations without a response, CUECs with none of
  your controls, carved-out subservice organisations, and critical suppliers
  without a current report.
- **Findings lists from your own audit** are read as they come: the title row
  above the headers gives the report's name, year, service and customer;
  *Report reference* is the control reference; Description, Recommendation and
  Comment are joined; a column ending in *Responsible* is the owner and one
  ending in *Contact* the auditor's contact; grey rows and the status *Closed*
  close a finding (a warning when they disagree); an unknown status is read as
  open with a warning. `riskmesh findings import --report --year --service
  --customer --status --closed-fill --check`, a dialog in the desktop
  application, and `POST /api/findings/preview`. Findings get the report's
  name and year, the service and the customer.

- **EPSS and KEV are fetched.** `riskmesh reference fetch epss|kev|all`
  (*Fetch EPSS and KEV* on the *Reference data* page, `POST
  /api/reference-data/fetch/{kind}` for an administrator) gets the newest data
  from where FIRST and CISA publish it, or from `epss_url` and `kev_url` in a
  new `[reference]` section, and stores it as a new version when it has changed
  and has no errors. Https only, through the environment's proxy; the API
  fetches only from the configured addresses. The README shows how to fetch
  every night with Windows' Task Scheduler.

- **Redundancy between suppliers, and what each supplier puts at stake.** A
  service can name the suppliers that back each other up
  (`redundant_supplier_ids`) and the failover time (`failover_hours`); a
  supplier's failure then hits only the services it is not backed up for, and
  those that fail over cost their failover time, in the stress test and in a
  risk's outage consequences. A shared subcontractor defeats the backup.
  `riskmesh third-party concentration` (`GET /api/third-parties/concentration`,
  *Concentration* on the *Third parties* page) gives per supplier the services
  hit and saved, the customers and share of contract value, the expected loss
  of the risks that start at it and the cost of an outage, with the single
  points of failure and the backups that share a subcontractor.

- **A risk-based justification in the statement of applicability**: a
  relevant control links to the assessed risks it treats (ISO/IEC 27001
  6.1.3), shown with their expected loss in the coverage and the workbook,
  with counts of the relevant controls that rest on a risk and those with no
  reason at all. Also in the SoA import (a risks column), `riskmesh frameworks
  decide --risk` and the API (`risk_ids`).
- **The statement of applicability** ([docs/FRAMEWORKS.md](docs/FRAMEWORKS.md)):
  for each control of a framework, whether it applies to you and why (required
  when it does not), who decided and when, in the audit log. The coverage then
  tells a gap (relevant, no control of yours) from a choice. Your existing
  statement is read from CSV or Excel (yes/no, ja/nej, x), and the statement is
  written as an Excel workbook. *Controls > Framework coverage…*, `riskmesh
  frameworks decide|soa|soa-import`, `/api/frameworks/applicability` and
  `/api/frameworks/soa.xlsx`.
- **Your own control frameworks** ([docs/FRAMEWORKS.md](docs/FRAMEWORKS.md)):
  import a catalogue of controls (ISO/IEC 27001:2022 or 2013, CIS, GDPR,
  NIST CSF or your own) from Excel, CSV or JSON as versioned reference data,
  and see how your controls cover it: covered, partly, only planned or no
  control, with the expected loss of the risks behind each and the open
  findings. One control can refer to several frameworks. A 2022 catalogue can
  list the 2013 numbers of each control, so controls that still refer to them
  count. A template with the 93 Annex A numbers of 2022 (no titles: they are
  the standard's). The full Secure Controls Framework (`scf-full-*.json`) and
  OSCAL catalogues are read as they are: the SCF's mappings to ISO 27002:2022
  (Annex A), CIS, GDPR, NIS2, DORA and NIST CSF become each SCF control's
  equivalents, or the frameworks chosen with `--map`. *Controls > Framework coverage…*, `riskmesh frameworks`,
  `GET /api/frameworks/coverage`. The control dialog gets a *Framework
  references* field.

- The quick guide and the cyber guide in Danish
  ([docs/QUICK_GUIDE.da.md](docs/QUICK_GUIDE.da.md),
  [docs/CYBER_GUIDE.da.md](docs/CYBER_GUIDE.da.md)).
- **An install script for Windows**
  ([docs/INSTALL_WINDOWS.md](docs/INSTALL_WINDOWS.md)):
  `tools/install-windows.ps1` installs or updates the desktop application for
  one user, without administrator rights or git, with a data folder of its own
  and shortcuts on the desktop and in the Start menu.
- **Make real data anonymous before it is shared**
  ([docs/ANONYMISE.md](docs/ANONYMISE.md)): `riskmesh anonymise` and *File >
  Anonymise a file…* on a data export or an assessment sheet. Names, text,
  e-mails, codes and other ids become consistent pseudonyms, amounts are
  multiplied by a hidden factor, and a sheet is written again without formulas
  or metadata. The copy can still be imported; an optional key, kept by the
  person sharing, says which pseudonym was which.
- **A guide to IT and cyber security as a routine**
  ([docs/CYBER_GUIDE.md](docs/CYBER_GUIDE.md)): threats and ATT&CK coverage,
  controls with ISO 27001, findings, incidents, KRIs and what to tell
  management.
- The sheet import recognises *Tab maks* and *Hyppighed maks*.
- **The overview per role** ([docs/ROLE_DASHBOARD.md](docs/ROLE_DASHBOARD.md)):
  *Show as* on the desktop application's *Overview* page gives management
  (the expected loss, the bad year, appetite, the change since the last
  closing), the risk manager (a to-do list: risks without an owner or a
  control, imported scores to assess, assessments and control tests more than
  a year old, overdue findings) or one risk owner (their risks, controls and
  findings). A login that is a person in the register starts with their own
  view; the choice is kept per login. `GET /api/dashboard/role`.
- **A management report in Word and PowerPoint**
  ([docs/MANAGEMENT_REPORT.md](docs/MANAGEMENT_REPORT.md)), in English or
  Danish, for the whole organisation or one unit: a summary in sentences, the
  key figures, appetite, the largest risks, the units, who causes the bad
  years, the controls worth doing next, the change since the last closed
  period and the model card's conditions. `riskmesh report FILE.docx|.pptx`,
  *Reports > Management report…* and `GET /api/reports/management`. The files
  are written without a new dependency.
- **The desktop application in Danish**: `[ui] language = "da"`, or *Help >
  Language…* per person. The texts are in `riskmesh/gui/locale/da.json` (a new
  language is a file, not code); data, the API, the audit log and exports are
  not translated. CI fails on a text the application shows without a
  translation.
- **Your own assessment sheet into the register** ([docs/SHEET_IMPORT.md](docs/SHEET_IMPORT.md)):
  `riskmesh sheet preview/import/template/drafts`, `/api/sheet-import`, and
  *Import sheet…* on the desktop application's *Risks* page. English and Danish
  headers are recognised or chosen by hand, every row is previewed, levels 1-5
  are converted on the scoring scale only when it is confirmed, a combined
  score or colour is kept as a draft to assess, the file is archived with its
  SHA-256, and each risk says where it came from (`sheet_source`). A sheet to
  send out has the department's risks, drop-down lists and the scale.
- **The multi-year horizon's inputs** ([docs/HORIZON.md](docs/HORIZON.md),
  step 1 of 5): a threat's uncertain arrival (`arrival`: the years by which it
  has arrived with a 10% and a 90% chance), a risk's growth over the years
  (`horizon`: a path or growth rate, events from the arrival, or exposure lost
  at the arrival while still confidential) and a control's first year in the
  projection and what it does to exposure. In the API, the Excel workbook,
  backups and the audit log. They change no figure; the projection follows.
- **The model card is kept with each closing.** A closed period keeps its
  card as it was at closing (`riskmesh model-card --period`, `GET
  /api/periods/{key}/model-card`, *Model card…* on the desktop application's
  *Reports* page); reopening removes it with the frozen figures. The customer
  report (version 5) says how far its figures can be relied on.

- **A check that the estimates after controls match the controls**
  (`riskmesh residual-check`, `GET /api/residual-consistency`, and the risk
  manager's to-do list): the risks whose estimate after controls is more than
  25% off what their implemented controls imply (with their failure rates), or
  lower than before though no control acts on them.
- **Exploited vulnerabilities: CISA KEV and FIRST EPSS.** FIRST's daily EPSS
  file is imported as reference data as it is published (gzipped CSV), keeping
  only the scores of the CVEs in your scans; the KEV catalogue, which could be
  stored before but was not used, is now joined to the scans. Two new KRIs,
  `known_exploited_open` and `expected_exploited`, can move a driver and with it
  the frequency of its risks. `riskmesh vulns exploitable`,
  `GET /api/vulnerabilities/exploitable` and *KRIs > Exploited
  vulnerabilities…* list the open ones in KEV first, then by EPSS.

### Changed

- **A unit's own number is its org. number.** The field `code` is shown as
  *Org. number* (e.g. from SAP), is unique among the units that exist (a
  closed unit's number can be reused) and is found by imports before the name.
  In the Excel workbook the GUID column (*ID*) is hidden, and the *Org. number*
  column is also read under *Code*, *SAP* or *Cost center*.

- **Reopening a period keeps what was reported, and needs a reason.** The
  frozen figures, the model card and who closed it are kept as an earlier
  version of the period, and `verify` checks them; `riskmesh period reopen`
  takes `--reason`, and the API a body with `reason`.
- **A recorded test result is evidence.** Changing it needs a reason, and
  neither a result nor a finding's closing can be dated in the future.
  `segregation_of_duties = true` in `[audit]` makes changing a result, closing a
  finding and closing a reopened period the work of a second person.
- **`verify` says what it cannot show**: without anchors, or for the entries
  after the newest one, a removal of the newest entries leaves an intact chain.

- **The management report says how uncertain its figures are.** The amounts in
  the summary and key figures are rounded to two significant digits, each key
  figure has its 90% range from the uncertainty of the estimates, and an
  appetite kept at the estimates but breached in 5% or more of the cases they
  allow is *uncertain*, not *within*, with a sentence that says so.

- **The errors of the estimates are no longer independent in the ranges.** A
  risk can name the basis of its estimates (`estimate_basis`: the expert,
  workshop or benchmark they come from), and in each draw an estimate's error
  has a part all estimates share (0.25 by default), a part the risks of its
  basis share (0.5) and a part of its own. Independent errors cancelled out in
  the total and made its range far too narrow. `--common` and `--shared`
  (`common`, `shared` in the API) change the parts; the result says how many
  risks have no basis.

- **The desktop sidebar is in groups that fold**: the 29 pages sit under
  Status, Risk register, Events and data, Calculations, Reporting and Setup.
  A click on a group opens or shuts it, the open groups are remembered on the
  computer, and a page opened from elsewhere (the guided tour) opens its group.

- **The matrix includes the dependence.** A dimension's figures
  (`riskmesh org matrix`, `GET /api/org-dimensions/{id}/overview`) come from
  the same simulated years for every value, with the correlations and the
  drivers' variation, when there are any; before, the risks were always treated
  as independent there. `dependence=independent` gives the exact independent
  figures. The command line also shows P99.
- **A *Matrix* page in the desktop application**: a dimension's values as a
  tree with the risks, expected loss, P80 and P99 with everything below, and
  the units and placed risks of each value. Dimensions and their values are
  added, edited and deleted there.
- **The investment plan ranks by net saving.** Each step takes the control that
  saves the most a year, net of its annualised cost, per krone of the budget it
  uses, and a control that costs more than it saves is not chosen
  (`allow_net_loss` lets it in). What is left out says why, the plan says what a
  larger budget would buy, and whether the appetite holds after the plan.
- **The appetite and tolerance verdicts include the dependence by default.** The
  *Appetite* and *Objectives* pages and the management's dashboard follow the
  reports' calculation mode, not the pages one browses; the box *With
  dependence* still switches it off for a page.
- **The ATT&CK coverage counts how often a control works.** A technique is
  covered when its controls stop it at least 90% of the time, in place times
  (1 - failure rate), several controls counting together. The amount with the
  gaps is named for what it is: the whole expected loss of the risks with a gap.

### Fixed

- **References to every framework come along from AssuranceMesh.** `riskmesh sync`
  brought only those to ISO/IEC 27001, without saying so, so the coverage of CIS
  Controls, GDPR or an internal policy looked poorer than it was. They are now
  written as docs/FRAMEWORKS.md has them (`CIS 7.1`, `GDPR Art. 32`, `Access
  policy 4.2`). Run `riskmesh sync` once to fill them in.
- **An assurance report's deviations and opinion are read more carefully.** "No
  exceptions noted, except for 2 of 25 requests" was read as no deviations; it
  is now 2 of 25, and a reservation without a clear count is left for a person
  to read. An "unqualified opinion" was read as qualified, as was a report where
  "except for the" stood in a single test. A clean report where the auditor
  expresses no opinion on a part that was not examined was read as a disclaimer;
  it is now unqualified, with a note to check it. Reports already imported are
  not changed: check tested controls stored with 0 deviations whose result has a
  reservation, and reports stored as qualified or as a disclaimer.
- **Figures corrected after independent reviews. Reports made again can differ
  from earlier ones; closed periods keep theirs.**
  - A control that lowers the loss but fails in some events now leaves the whole
    loss in those. The average was used before: the expected loss is the same,
    but the P99 was too low (22% in the reviewers' example). A control that is
    already built in keeps its figures until it is taken out and built in again.
  - A customer's annual penalty cap now counts in the reports, in the value of
    a control and in the investment plan, also when the risks are otherwise
    independent, and one event never costs more than it.
  - Insurance with terms per event no longer recovers penalties the annual cap
    had removed, which could make the net loss negative.
  - Applying a calibration again no longer counts the same events again: it
    starts from the estimate from before the data. An estimate calibrated by an
    earlier version says that its original should be entered first.
- **The time a failover takes is downtime** in the DORA and NIS2 views. DORA
  counted none, NIS2 the whole outage. The DORA total says when it is a lower
  bound, and malicious access is named as not modelled.
- **The impact tolerance is not "within" when a risk could not be counted.**
  Risks without outage hours are named, and the drivers' levels are included.
- **The check of estimates after controls covers every risk**: also those with
  events, a method or only a shorter outage, and with what the outages cost.
  An estimate that is higher after controls than before is listed too. Closing
  with `residual_check = "require"` can therefore ask for more explanations.
- **"Within the appetite" is checked for a unit's appetite too.** The
  uncertainty was only calculated for the whole organisation's, and the
  management report said "within" for the others without having looked.
- **The investment plan finds the combination that keeps the appetite.** It chose
  one control at a time and could report that the budget was too small when it
  was not. If no combination within the budget does, it says what one costs.
- **Controls are valued after the insurance in force** in the management report,
  and shown both ways among the decisions.
- **`riskmesh sync` brings over what was emptied**, adds up several agreements
  with one customer, leaves out those under an ended contract, lists what was
  deleted there (`--remove-missing` deletes it here) and names each risk whose
  expected loss moved.
- **The share patched within the deadline counts what was never patched**, also
  when it was found before the period.
- **`verify` finds a run that was removed from the storage**, also one behind a
  closed period.

- **A control kept in AssuranceMesh can have its effect built in.** RiskMesh refused it, because AssuranceMesh says
  whether the control is implemented, so the risks' figures after controls could only be set by hand. *Implement* on
  the Decisions page (`POST /api/controls/{id}/implement`) now builds the effect in once the control is implemented
  there. When it no longer is, `riskmesh sync` says which risks still have the effect, and
  `riskmesh sync --take-out-effects` takes it out. A sync moves no figures by itself.
- **A control retired in AssuranceMesh is retired in RiskMesh** after a sync, also when its implementations still say
  implemented.
- `riskmesh sync` says in one line that ContractMesh or AssuranceMesh cannot be reached.
- **The desktop application in Danish changed your own names on the screen.**
  "Four-eyes approval of payments" was shown as "Four-eyes approval af
  payments", because the pattern for "3 of 7" matched it. Patterns for numbers
  now match only numbers, amounts and dates. A name that is the same as one of
  the application's own texts, such as a unit called "Suppliers", is kept too.
- **In Danish, choosing a sector, asset type or risk category from the list
  could store the Danish word**, e.g. "offentlig" instead of "public". These
  lists are now shown as they are stored. **Check these fields if you have used
  the desktop application in Danish.**
- **In Danish, the page Third parties showed customers when suppliers were
  chosen**, and suppliers and customers could not be added, changed or deleted.
- **An export with a statement of applicability or a CUEC could not be read into
  an empty workspace.** A decision that named a risk or a person, or an
  assurance report's CUEC that named a control, was refused as "not found". The
  data of a full sandbox copy was refused the same way. Backups were not
  affected.
- **A deleted control is taken out of the CUECs that named it.** Before, its id
  stayed and the assurance report could no longer be changed. Reports that hold
  such an id lose it the next time they are changed.
- **Moving a service from a sandbox** also maps the suppliers in its backup
  groups, and lists those the main analysis does not have.
- **Long texts on PostgreSQL**: a justification, rationale, note, root cause,
  title or report name can be longer than 255 characters. The database goes to
  schema version 4, on SQLite too, so an older RiskMesh refuses to open it
  afterwards: make a backup before upgrading.
- **Texts about findings and failure rates.** The finding dialog and
  docs/ASSURANCE.md said that a finding with only an ISO reference, or a
  deviation in a supplier's report, counts in your control's failure rate. By
  default the first does not, and the second never does.
- **Segregation of duties could be passed with another name.** Two names stated
  on the same computer login now count as one person.
- **A risk on both of two suppliers that back each other up** takes the service
  down: a risk's suppliers now fail in the same event. Before, each was looked
  at alone, so the service always kept running and the loss was too low. The
  same goes for an incident at both suppliers.
- **A customer's own loss** follows the failover: an outage that a backup takes
  over costs the customer the failover's hours, not the whole outage.
- **The management report recommended controls that lose money.** It now lists
  only planned controls that remove more than they cost a year.
- **ATT&CK coverage counted a control as stopping all it names.** It now weighs
  each control's frequency reduction and failure rate (the rate its tests and
  findings suggest when none is stored); a control that only reduces the loss
  does not stop a technique, and one with no stated effect is shown as such.
- **A row of several events with their total loss** gave the calibration n copies
  of the average, which hid the spread. Such rows now count for the rate only.
- **Implemented controls could be worth more than the estimate after controls
  removes.** Their values on a risk are now limited to that difference, shared in
  proportion, and say so.
- **`--user` and `[user] name` could hide who was logged in.** The desktop app and
  the command line now record the login name with a name that differs from it.
- **One list of backups for all of a service's suppliers** let a network provider
  replace a cloud. A supplier is now replaced only by its own group.
- **A long reason in the audit log no longer fails on PostgreSQL.** The reason was
  a column of 255 characters there; a calibration that quotes its basis could
  exceed it. The database is upgraded to schema version 3, which widens it.

- **Calibration of a frequency**: the event that only marks when recording
  began is no longer also counted (it doubled the rate of a risk with one or two
  events), and a negative binomial estimate is its own prior instead of a
  Poisson with two years' weight. The result shows how much the expert, the
  benchmarks and the data each weigh.
- **The risks follow their controls.** A control implemented with *Implement*
  that later fails its tests, changes its reduction, is retired or deleted now
  moves its risks' estimates after controls; before, its effect stayed in them.
- A reference such as `A.12.6.1` (ISO 27001:2013) or `CIS 4.1` was cut to look
  like a 2022 Annex A number (`A.12.6`, `A.4.1`). It is now kept as written.
- The ranges from the estimates (`riskmesh uncertainty`) failed for a
  customer's own loss, where risks without an outage are left out.

## 1.1.0 - 2026-12-14

### Added

- **The model card** (`riskmesh model-card`, `POST /api/model-card`, *Model
  card…* on the desktop application's *Analysis* page): what a set of figures
  (of a scope, or of an analysis run) rests on, how far it has been checked,
  and the conditions for using it, as a Markdown document. With the checks it
  adds the dependence bounds and the ranges from the estimates. The demo's
  risks now say where their estimates come from.
- **The figures as ranges from the uncertainty of the estimates**
  (`riskmesh uncertainty`, `POST /api/simulations/uncertainty`, *Calculate
  ranges* on the desktop application's *Sensitivity* page). A risk says where
  its estimates come from (`estimate_source`: data, structured expert
  judgement or judgement), which sets how uncertain they are, unless
  calibration with incidents narrows the frequency or the risk gives factors of
  its own (`estimate_uncertainty`). The expected loss, P50, P80, P99 and
  TVaR 99 are shown as ranges, with the share of the draws that breach each
  appetite.
- **The sensitivity of each input** (`riskmesh sensitivity`,
  `POST /api/simulations/sensitivity`, and a *Sensitivity* page with a tornado
  in the desktop application): every risk's frequency and loss per event moved
  down and up, one at a time, with the total's expected loss, P80, P99 and the
  appetites worked out again exactly. Estimates that decide whether an
  appetite is kept are named.

- **How much the dependence matters, and how steady the simulation is**
  (`riskmesh bounds`, `POST /api/simulations/bounds`, *Check dependence* on the
  desktop application's *Aggregation* page): the total's P99 and TVaR 99 with
  independent risks, as modelled and with full correlation, the TVaR / P99
  ratio as a sign of a heavy tail, and the figures of several seeds, with
  their spread and, where it exists, the difference from the exact figure.

- **Threats, threat actors and weaknesses** ([docs/THREATS.md](docs/THREATS.md)):
  who could attack (with the MITRE ATT&CK group it matches), what could happen
  (with the ATT&CK techniques it uses) and why it could succeed here (on which
  assets, with which CVEs). Risks name their threats and weaknesses, and
  controls the ATT&CK mitigations and techniques they cover. They change no
  figure. In the API, the Excel workbook and `riskmesh threats`.
- **The MITRE ATT&CK catalogue as reference data**
  (`riskmesh reference attack enterprise-attack.json --import`): an extract of
  MITRE's STIX file is checked, versioned and archived. Technique names are
  shown, and IDs in use that are unknown, revoked or deprecated are listed with
  what replaces them.
- **ATT&CK coverage** (`riskmesh threats coverage [--unit] [--category]
  [--navigator FILE]`, `GET /api/threats/coverage` and
  `/api/threats/coverage/navigator`): the techniques the threats on the risks
  use, which controls in place stop them, and the gaps first by the expected
  loss of their risks, by tactic. Exports an ATT&CK Navigator layer.
- **Desktop application: a Threats page** with threats, threat actors and
  weaknesses (new, edit, delete) and the coverage view with filters and the
  Navigator export. The risk dialog links threats and weaknesses; the control
  dialog takes ATT&CK mitigations and techniques.
- **Demo data**: three invented threat actors, threats and weaknesses with
  real ATT&CK technique IDs on the demo's cyber risks and payment fraud, and
  ATT&CK mitigations on its controls.

- **Backtesting** (`riskmesh period backtest KEY`, `GET /api/reports/backtest`):
  a closed period's forecast after controls tested against the incidents of
  the year after it. The tests compare the risks with an incident with the
  forecast's probabilities (Poisson-binomial) and count the risks with a loss
  over their own P90 or P99. The output also has the Brier score, a
  calibration table, where the actual total lies in the forecast, and the
  risks with incidents that were not in the forecast.
- **Concentration** in the tail contributions (`riskmesh tail`,
  `POST /api/simulations/tail`): the Herfindahl-Hirschman index, the effective
  number of parts, the largest and top-3 shares and the fewest parts that make
  half. It is given for the bad years (TVaR) and for the expected loss, by
  risk, category and unit.

- **Transition matrices** (`riskmesh period transitions`,
  `GET /api/reports/transitions`): how the risks moved between the levels of
  the 5x5 heat map between two closed periods, or over every consecutive pair
  of one period type. Risks whose estimates never changed are listed.

- **The tail of the loss per event** (`riskmesh calibrate`, the risk's
  calibration in the API): with 50 or more observed losses, a generalised
  Pareto distribution is fitted to the largest 20%. The calibration shows its
  shape with a 90% interval, P99 and P99.9 beside the current estimate, a
  verdict (heavier, lighter, similar) and warnings. `--apply --tail` makes
  the loss a new `spliced` distribution (a lognormal body cut off at the
  threshold and a GPD tail). It is exact in both engines and can be scaled in
  scenarios.

- **Desktop application**: a *Forecast checks* page with the backtest and the
  transition matrices. The heat map's tail version states the concentration.
  The calibration on the *Data* page shows the fitted loss tail, and *Apply
  with fitted tail* applies it.

- **Desktop application**: a *Scenarios* page. Every scenario is compared with
  today (expected loss, P90, P99, the outage's cost, and the appetite and
  objectives it breaks or brings back within), and the selected one shows the
  risks it moves. Scenarios are made, edited, copied and deleted there.

- **Desktop application**: a *Risk events* page, the register of incidents
  (with their loss), near misses and audit findings on each risk, filtered by
  type, status and risk, with the last 12 months' incidents and loss. Events
  are made, edited and deleted there; the backtest counts the incidents.

- **Desktop application**: a *KRIs* page and a *Findings* page. KRIs show
  their value against the green and red thresholds, the change since last
  month and a 12-month trend; KRIs measured by hand get their readings there,
  and the driver level a KRI suggests is applied after a question. Findings
  are filtered by status, source and severity, overdue ones are marked, and a
  findings list (CSV or Excel) is imported into the raw archive. KRIs,
  readings and findings are made, edited and deleted there.

- **Desktop application**: the last gaps to the web app are closed. A
  *Reference data* page checks a file and stores exactly the file it checked,
  with its versions and what changed. A *Sandboxes* page makes, opens, extends,
  archives and deletes sandboxes and moves chosen results back after a check.
  A *Users* page (administrators) manages roles, passwords, sessions and API
  tokens. The *Organisation* page edits each unit's assets, and the *Controls*
  page records control tests and applies the failure rate they give.

### Changed

- The backtest also counts the incident register's incidents that name the risk
  that materialised. An incident that is also a risk event on the same risk and
  day counts once, with the register's amount; a *From* column shows the source,
  and a note counts register incidents that name no risk.

### Fixed

- Desktop application: selecting a control on the *Controls* page showed an
  error ("Risk ... not found"), because the page tried to show a risk profile
  for the control. The page now shows the control's tests instead.

## 1.0.0 - 2026-12-13

The first release of RiskMesh: quantitative enterprise risk management with
exact and simulated loss distributions, a tamper-evident audit trail and four
clients (REST API, CLI, desktop application and web app).

### What is in it

- **Quantified risks** with two engines: an exact analytic engine and Monte
  Carlo. Every run is reproducible through the run register and its
  fingerprint. P50 and P80 are the headline figures; the tail (P99, TVaR) is
  shown with appetite. Experts can give percentiles for the loss of one event.
- **Assessment methods** as plugins: quantitative, ISO/IEC 27005 (likelihood x
  consequence) and FAIR, each with a stored method version.
- **Portfolio view:** correlations, drivers (common causes, what-if and
  tornado), scenarios, risk appetite and objectives with tolerances.
- **Decisions:** what each control is worth, and investment plans within a
  budget.
- **Data:** observations and public benchmarks calibrate the estimates with
  Bayesian updating; versioned reference data.
- **Third parties:** suppliers and fourth parties, common-shock outages,
  stress tests, the DORA register extract and a customer assurance report with
  only that customer's figures.
- **An organisation that changes:** permanent department numbers, history with
  effective dates, splits and mergers, and trends on the old or the current
  structure.
- **KRIs and findings:** vulnerability scans and findings lists in an immutable
  raw archive, KRIs with trends, and NIS2 incident deadlines.
- **Governance:** a hash-chained audit trail, anchors signed with Ed25519 and
  ML-DSA-65 together (both must hold), closed reporting periods with the
  `closing-3` method, roles, single sign-on (OIDC) and workspaces with
  watertight separation.
- **Sandboxes:** temporary analyses in storage of their own, marked in every
  report, with chosen results moved back after a preview.
- **Storage:** JSON files, SQLite, PostgreSQL and Neo4j; complete backups that
  restore on any of them.
- **Demo data:** a fictional organisation with a two-to-three-year story
  (`riskmesh demo --dataset demo-history`).
- **The model explained** from the estimate to the total in
  [docs/MODEL.md](docs/MODEL.md), with reference cases that have known answers.

### Security

The server, web app, desktop app, CLI and installation were reviewed before
this release. No critical or high findings are open; what was accepted, and
what was not covered, is in
[SECURITY.md](SECURITY.md#security-review-before-version-1). The review was
done by those who built RiskMesh, with AI: have an independent penetration test
done before RiskMesh holds real customer data or can be reached from the
internet.

Each release comes with software bills of materials (CycloneDX, for the Python
packages and for the Docker image) and checksums. CI checks the locked
packages for known vulnerabilities and allowed licences, and scans the image.

### Upgrading from a 0.x installation

- **Take a backup first** (`riskmesh backup`) and check that it restores.
- **Login sessions and API keys are not restored** from a backup, also not
  from older backups that contain them. After a restore, users log in again
  and scripts need new API keys (`riskmesh users token`).
- **Analysis runs are now verified** against the audit trail. Runs made before
  1.0 did not record their state and are not checked; new runs are.
- **Files are made private:** data, lock, SQLite, backup, signing key and
  configuration files are readable by their owner only (0600 on Linux and
  macOS, an access list with the user and SYSTEM on Windows). A service that
  reads them as another user needs to run as the owner.
- **The reference data API** stores a file only with the `sha256` its preview
  returned.
- **Remembered results** are recalculated once: they include the package
  version.

### Known limitations

- Data and backups are not encrypted by RiskMesh; use full-disk encryption
  (design for built-in encryption: [docs/ENCRYPTION.md](docs/ENCRYPTION.md)).
- Login attempts are counted per server process, not across several servers.
- The desktop application cannot make sandboxes or reference data; use the web
  app or the CLI.
- MySQL is not supported yet (see [ROADMAP.md](ROADMAP.md)).
