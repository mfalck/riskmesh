# Threats, weaknesses and MITRE ATT&CK - design draft

Status: **built** (all five steps in section 5). The decisions below were approved on 14 December 2026.

Today a cyber risk is a name, a category and its estimates. Who would attack, how, and through which
weakness is only in its description, so nobody can ask "which of our risks use phishing?" or "which
attack techniques does no control of ours stop?". This adds threats, threat actors and weaknesses as
objects, linked to MITRE ATT&CK, and a coverage view of what the controls stop.

It describes and links. **It changes no figure**: frequencies, losses and closed periods stay exactly
as they are. Quantifying along the attack chain (a probability per step, controls on the steps they
stop) is a later, separate piece that can build on this.

## Decisions

| Question | Decision |
|---|---|
| Effect on calculations | None. Links and the coverage view only, like reference data. |
| Name of the weakness object | `Weakness`. `Vulnerability` is already the scan finding on one host, rebuilt from the scans, and must stay that. |
| The ATT&CK catalogue | Not shipped in the repository. An administrator uploads MITRE's own STIX file (enterprise-attack.json); RiskMesh keeps a compact extract (techniques, tactics, mitigations, groups) as a reference version with the SHA-256 of the original. Without a catalogue, IDs are checked by their form only. |
| Which ATT&CK matrices | Enterprise first. ICS and Mobile can be uploaded later in the same way. |

## 1. The objects

- **Threat actor** (`ThreatActor`): who could do it. Name, type (criminal, state, insider,
  hacktivist, competitor, accidental), motivation, capability (1-5), description, and optionally
  the ATT&CK group it matches (e.g. `G0034`).
- **Threat** (`Threat`): what could happen, e.g. "Ransomware through phishing". Name, description,
  the actors behind it, and the ATT&CK techniques it uses (e.g. `T1566.001`, `T1486`).
- **Weakness** (`Weakness`): why it could succeed here, e.g. "No MFA on the VPN". Name,
  description, type (technical, process, people, supplier), the assets it is on, and optionally the
  CVEs it covers, so the scan findings with those CVEs are shown with it.
- **Links on what exists**
  - A risk gets `threat_ids` and `weakness_ids`.
  - A control gets `attack_mitigation_ids` (ATT&CK mitigations, e.g. `M1032` for multi-factor
    authentication) and `technique_ids` for techniques it stops directly.
  - Findings and KRIs are not changed. A finding already points to a control, and so to what it
    stops.

All three are ordinary entities: they are in the audit log, backups, exports, the Excel workbook,
sandboxes and moving results back.

## 2. ATT&CK as reference data

- A new reference type, `attack`. Uploaded with a preview and its SHA-256 like the other reference
  files, kept as versions, and never changed after upload.
- MITRE's STIX bundle is about 45 MB, above the 5 MB limit for reference files. It is read once on
  the computer it is on (`riskmesh reference attack enterprise-attack.json`, up to 150 MB), and only
  the extract is checked and stored like any other reference file, with the SHA-256 of MITRE's file
  in it. The limit for other reference files and for uploads through the API is not raised: the API
  takes the extract, which `--out FILE` writes.
- One catalogue per matrix, with a fixed name (*MITRE ATT&CK Enterprise*), so each upload is a new
  version of it.
- What is extracted: each technique and sub-technique (ID, name, tactics, platforms, whether it is
  revoked or deprecated), mitigations and the techniques they address, groups and the techniques
  they use, and the matrix version.
- A newer version can be uploaded. Revoked or deprecated IDs that are in use are listed, with the
  technique that replaces them where MITRE says so. Nothing is renamed automatically.
- ATT&CK is MITRE's work and is used under its terms of use. The notice is shown where its names
  are shown. Tests use a small file in the same format, not the catalogue.

## 3. The coverage view

For the risks in scope (all, a unit, or a category such as cyber):

- **Techniques in use**: those of the threats on the risks, each with the risks and their expected
  loss, so a technique behind large risks comes first.
- **Covered**: a technique is covered when the controls that stop it (directly or through one of
  their mitigations) do so at least 90% of the time: in place (implemented, or the share in place
  of one in progress) times how often it works (1 - its failure rate; without one stored, the rate
  its tests and findings suggest) times how much of it it stops (its frequency reduction). A control
  that only reduces the loss does not stop a technique; one with no effect stated is taken to stop
  all of it, and the view names it.
  Several controls on one technique count together: it gets through only when each fails. Below
  90%, partly.
- **Gaps**: techniques in use that no control in place covers, ordered by the expected loss of
  their risks, per tactic (initial access, execution, ...). Also controls whose techniques no
  threat uses. The amount with the gaps is the whole expected loss of the risks that have at
  least one gap, each risk once: where to look, not what the gaps cost. The coverage does not
  say how much one technique adds to a risk.
- **Export as an ATT&CK Navigator layer** (JSON), so the gaps can be shown in MITRE's own tool.
- As built: a control in place is *implemented* (counts fully) or planned/in progress with a share
  *in place* (counts as partly); retired controls do not count. A control that stops a technique
  also stops its sub-techniques. Without a catalogue, mitigations cannot be matched to techniques,
  so only techniques a control names directly count, and the view says so. With a unit, the
  controls of that unit and below and those linked to its risks count.
- With a group linked to an actor: the group's techniques that none of our threats include, as a
  question to consider, not an error.

## 4. Clients

- **Service and API**: CRUD for actors, threats and weaknesses; `GET /api/threats/coverage`;
  `GET /api/threats/coverage/navigator`; the `attack` reference type.
- **CLI**: `riskmesh threats` lists them with their risks (done); `riskmesh threats coverage [--unit]
  [--category] [--navigator FILE]`. Like the other registers, they are entered in the desktop
  application, the API or the Excel workbook, not one by one on the command line.
- **Desktop application**: a *Threats* page with actors, threats and weaknesses, and the coverage
  view by tactic with the gaps first. The risk dialog and the control dialog get the new links.
- **Demo data**: a few invented actors, threats and weaknesses on the demo's cyber risks, with
  real ATT&CK IDs.

## 5. Order of work

1. **Done.** The three entities, the links on risks and controls, validation, audit, backup and
   the Excel workbook; ATT&CK IDs checked by form. CLI and API.
2. **Done.** The `attack` reference type: reading the STIX bundle, the extract, versions and
   revoked IDs.
3. **Done.** The coverage view and the Navigator export, in the service, API and CLI.
4. **Done.** The *Threats* page and the links in the risk and control dialogs in the desktop application.
5. **Done.** Demo data, README, ROADMAP (*Methods, part 2*) and CHANGELOG. The demo has three
   invented actors, three threats and three weaknesses on its cyber risks and payment fraud, and
   ATT&CK mitigations on its controls, so the coverage shows gaps and partly covered techniques (its
   EDR stops 60%, its backups only reduce the loss).

Not included: a bow-tie view, the attack chain as a calculation, threat intelligence feeds, and
EPSS. Each can come later on top of this.
