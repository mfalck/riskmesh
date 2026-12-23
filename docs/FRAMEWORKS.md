# Control frameworks: your own catalogue of controls

A control framework is the catalogue your controls refer to: ISO/IEC 27001
Annex A (2022 or 2013), CIS Controls, NIST CSF, a regulator's requirements or
your own internal catalogue. RiskMesh stores your catalogue and shows how your
controls cover it: which catalogue controls have a control of yours in place,
which are only planned, which have none, and the expected loss of the risks
behind each.

[Dansk udgave](FRAMEWORKS.da.md)

## The catalogue is yours

A catalogue is a sheet (Excel or CSV) or a JSON file with one row per
catalogue control:

| Column | | Example |
|---|---|---|
| Id | required | A.8.8 |
| Title | optional | your own title |
| Theme | optional | Technological |
| Equivalents (or *ISO 27001:2013*) | optional | A.12.6.1, A.18.2.3 |
| Description | optional | your own guidance |

The column names may also be Danish (*Kontrol id*, *Titel*, *Tema*, *Svarer
til*, *Beskrivelse*). The header row may be further down than the first row.

**RiskMesh carries only numbers.** The titles of ISO/IEC 27001 and of most
other standards are copyrighted, and so is licensed content such as the Unified
Compliance Framework. Write your own titles or export them from your own
licensed copy. The catalogue stays in your workspace and is never part of
RiskMesh itself.

Start from the template, which has the 93 Annex A numbers of ISO/IEC
27001:2022 and their themes:

```
riskmesh frameworks template iso-27001-2022.xlsx
riskmesh frameworks import iso-27001-2022.xlsx --name "ISO/IEC 27001:2022"
```

In the desktop application: *Controls > Framework coverage… > Template for ISO
27001:2022…* and *Import a catalogue…*.

A catalogue is reference data: it is checked and shown before it is stored,
the file is archived, and importing it again under the same name makes a new
version. Several catalogues can be stored side by side. A catalogue changes no
risk or calculation.

## The Secure Controls Framework and OSCAL catalogues

**The Secure Controls Framework (SCF)** maps each of its controls to the
requirements of a few hundred frameworks. Download its full JSON
(`scf-full-*.json`) from securecontrolsframework.com, read its terms of use,
and import it as it is:

```
riskmesh frameworks sources scf-full-2026.4.json      # the frameworks it maps to
riskmesh frameworks import scf-full-2026.4.json        # as "SCF 2026.4"
```

Each SCF control becomes a catalogue control with its number (such as
`GOV-01`), name, domain and description. The requirements it maps to in the
frameworks you choose become its equivalents, each with a prefix so that two
frameworks' numbers never look the same. By default:

| SCF framework | Prefix | A control of yours refers to |
|---|---|---|
| ISO 27002 2022 | `A.` | `A.8.8` (Annex A of ISO 27001:2022) |
| CIS CSC 8.1 | `CIS ` | `CIS 7.1` |
| EMEA EU GDPR 2016 | `GDPR ` | `GDPR Art. 32.1` |
| EMEA EU NIS2 2022 | `NIS2 ` | `NIS2 Art. 21.2(d)` |
| EMEA EU DORA 2023 | `DORA ` | `DORA Art. 9.2` |
| NIST CSF 2.0 | none | `PR.AA-01` |

`--map "FRAMEWORK=PREFIX"`, repeated, chooses others instead (the names as
`frameworks sources` lists them). A letter such as `Article 32.1(b)` also
counts for the whole point (`Art. 32.1`). *Article*, *Art.* and *Art* are the
same.

Your controls keep referring to the frameworks you know. The SCF's coverage
shows which of its controls they meet, through those references, and which
have none. Only the extract RiskMesh keeps (about half a megabyte) is stored,
in your workspace.

**OSCAL catalogues** (`{"catalog": ...}`, such as NIST SP 800-53 or the SCF as
OSCAL) are read the same way: every control and enhancement by its label, with
its title, its group as the theme and its statement as the description.

## Your controls refer to it, in as many frameworks as they meet

Each control has its *Framework references* (in the control dialog; *ISO
27001* in the Excel workbook): a list, so one control can meet several
frameworks at once, such as `A.8.8, CIS 7.1, GDPR Art. 32`. Each stored
catalogue counts the references it knows, and its coverage lists the control
under each of them.

References are compared with the catalogue's numbers without case, spaces or a
leading *A.*: `A.8.8`, `a 8.8` and `8.8` are the same. A reference that is not
ISO 27001:2022-shaped is kept as written, such as `A.12.6.1` or `CIS 7.1`.

**Give each framework's numbers a prefix** in its catalogue (`CIS 7.1`, `GDPR
Art. 32`, `NIS2 21.2.a`), unless they are ISO 27001's. A bare `7.1` would also
match ISO's A.7.1, and the import warns about it.

**With AssuranceMesh**, `riskmesh sync` brings the references along to every
framework, not only ISO 27001. AssuranceMesh keeps the framework apart from the
number, so they are written together here: `CIS Controls` 7.1 becomes `CIS 7.1`,
and any other framework gets its own name in front, such as `Access policy 4.2`
for an internal policy. Write the numbers the same way in the catalogue. The
edition is not part of the reference.

## From 2013 to 2022

An ISMS built on ISO/IEC 27001:2013 often still has controls that refer to the
2013 numbers. Put the 2013 numbers each 2022 control matches in the
*ISO 27001:2013* column of the 2022 catalogue (the mapping is in ISO/IEC
27002:2022 Annex B, or your own). A control of yours that refers to A.12.6.1
then counts towards A.8.8, and the coverage shows which old number it came
by. The mapping is many-to-many: one 2013 number can be listed under several
2022 controls, and it counts towards each.

Store the 2013 catalogue too if you still report against it. References that
are in another stored catalogue are not listed as unknown.

## The coverage

*Controls > Framework coverage…*, `riskmesh frameworks coverage [NAME] [--unit
ID] [--all]` or `GET /api/frameworks/coverage?name=&unit_id=`:

| Status | Means |
|---|---|
| Covered | a control of yours that refers to it is implemented |
| Partly | the best one is in progress, with a share in place |
| Only planned | the controls that refer to it are planned |
| No control | no control of yours refers to it |

For each catalogue control: your controls, the expected loss a year of the
risks they act on, and the open findings on it (on those controls, or with its
number or an equivalent as their Annex A reference). Then the counts per
theme, and the references of your controls that no stored catalogue has
(typing errors, or a framework you have not imported).

## The statement of applicability

For each catalogue control you decide whether it applies to you (*relevant*)
or not (*not relevant*), and why: the statement of applicability of ISO/IEC
27001 6.1.3 d. A control that does not apply needs a justification; for one
that applies it is optional (a risk, a law, a contract). Each decision records
who decided and when, and like every change it is in the audit log.

**Justified by a risk.** ISO/IEC 27001 6.1.3 has the controls follow from the
risk treatment, so the best reason a control applies is an assessed risk it
treats. A relevant decision links to those risks; the dialog ticks, to begin
with, the risks your controls of it already act on. The coverage and the
statement then show the risks and their expected loss a year, and count how
many relevant controls rest on a risk and how many have no reason at all. A
text can still say what a risk cannot (a law, a contract). If a risk is
deleted, it leaves the decisions it justified.

The coverage then tells the difference between a gap and a choice:

| | No control of yours | A control of yours |
|---|---|---|
| **Relevant** | a **gap**: shown in red, and counted | as it should be |
| **Not relevant** | as it should be | worth a look: why is there a control? |
| **Not decided** | still to decide | still to decide |

In the desktop application: *Controls > Framework coverage…*, select a row and
*Relevant…*, *Not relevant…* or *Not decided* (a double-click opens the same).
The filter *Gaps: relevant without a control* lists what the statement must
close; *Not decided yet* what is left to decide.

**Your existing statement** (CSV or Excel) can be read as it is: a column with
the control's number, one that says whether it applies (*yes/no*, *ja/nej*,
*x*, *relevant/ikke relevant*, *included/excluded*) and, optionally, the
justification and the risks (their names or ids, separated by commas or
semicolons). A risk that is not in the register is listed; the rest of the row
is stored. All of it is stored, or nothing; rows that say neither yes nor
no, numbers the catalogue does not have and exclusions without a reason are
left out and listed.

**The statement as a workbook**: each catalogue control, whether it applies and
why, your controls that meet it and how far they are in place, who decided
and when.

```
riskmesh frameworks soa-import our-soa.xlsx --framework "ISO/IEC 27001:2022"
riskmesh frameworks decide A.7.1 --not-relevant --why "We rent desks in a shared office"
riskmesh frameworks decide A.8.8 --relevant --risk "Ransomware" --risk "Web app data breach"
riskmesh frameworks soa statement-of-applicability.xlsx
```

API: `PUT` and `DELETE /api/frameworks/applicability`,
`POST /api/frameworks/applicability/import`, `GET /api/frameworks/soa.xlsx`.

A decision belongs to the catalogue's name and the control's number, so it
holds for every version of the catalogue that keeps the number.
