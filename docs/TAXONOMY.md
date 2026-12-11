# Risk taxonomy - design draft

Status: **design only, nothing built.** The ten design decisions were taken on 2026-12-11 and are
recorded in section 10 and worked into the sections below. Open questions about cyber and
information security are in section 11.

Today a risk's type is a free-text field, `Risk.category`. That keeps small analyses simple, but it
has three costs: there is no hierarchy ("cyber" cannot sit under "operational"), spelling variants
split the aggregates ("Cyber", "cyber ", "IT security" are three categories), and there is no way to
report the same risks along a standard such as the Basel event types or a DORA/NIS2 ICT view.

The aim is one design that suits both ends:

- **A small organisation** sees one simple tree, its own, and never hears the word "framework".
- **A large organisation** keeps its own tree as the primary one and maps it to one or more
  standard frameworks, reporting along each without classifying every risk twice.

The data model supports several taxonomies from the start; the user interface shows only the
primary tree until a secondary framework is enabled.

## 1. How `category` is used today

| Where | What it does |
|---|---|
| `Risk.category` (`domain/models.py`) | Free text, optional. "risk type, e.g. cyber, operational". |
| `Risk.evidence_categories` | Free-text list of observation/benchmark categories that are evidence for the risk; the risk's own `category` always counts too (`services/evidence.py`, `_categories`). |
| `Observation.category`, `Benchmark.category` | Required free text, matched case-insensitively against the risk's evidence categories. These name *kinds of events* ("phishing", "data breach"), finer than risk categories. |
| `PeriodFact` with `level == "category"` | Closing (`services/reporting.py`) writes one summary row per distinct category (`"uncategorised"` for none), with summed EAL, counts, scores, events and actual loss, but **no simulated quantiles** (p50/p90/p99 are left empty, and `_certainty` returns None for this level). The risk rows carry `category` as a copy of the text. |
| SQL view `v_period_category` (`storage/sql_store.py`) | Power BI / Excel view over those rows; `v_period_risk` exposes `category`. |
| `risk_model.allocation_breakdown` | Tail (TVaR) contributions grouped per category: additive by construction (Euler allocation), so this is a correct per-category figure. |
| `RiskService.approximate_total` | Lognormal/gamma approximation per category group. |
| `RiskService` list filter, dashboard `risks_by_category`, heat-map colours (`domain/heatmap.py`), CLI tables, third-party view | Display and filtering by the string. |
| `services/assess.py` | Assessment workbook import: a "category"/"domain"/"risk category" column; result sheet per category. |
| `services/excel.py` | Workbook sheets *Risks* (column Category), *Observations* and *Benchmarks* (Category required); customer report sheet *Risks*. |
| `presentation/schemas.py` | `category: Optional[str]` on risk create/update, `category: str` on observation/benchmark. |
| `Appetite` | Per whole organisation or per business unit (incl. children); **not** per category today. |
| Demo and dataset builders | Use a handful of values: cyber, operational, financial, strategic, hazard, compliance, third party. |

Two things follow. First, the risk `category` and the evidence `category` are different concepts
that happen to share a name: the first classifies risks, the second classifies observed events. The
taxonomy replaces the first; the second stays free text for now (section 5.2). Second, RiskMesh
already has a tree-shaped classification with the right shape - `OrgDimension` / `OrgNode`, used for
matrix structures - and the taxonomy follows the same pattern so storage, Neo4j relationships and
Excel handling come almost for free.

## 2. Data model

### 2.1 Entities

```python
@dataclass
class Taxonomy(Entity):
    kind = "taxonomy"
    name: str                          # "Risk categories", "Basel event types", "DORA/NIS2 ICT"
    role: str = "primary"              # primary | framework
    enabled: bool = True               # a framework is hidden until enabled
    source: Optional[str] = None       # template id and version it was created from, e.g. "basel-et@2025"
    description: Optional[str] = None
    attribution: Optional[str] = None  # required source statement for standard content (section 7)
    locked: bool = False               # a framework template's nodes cannot be edited, only mapped to;
                                       # an organisation's own framework (e.g. a subsidiary's tree) is not locked
    leaves_only: bool = False          # warn (never block) when a risk sits above leaf level

@dataclass
class TaxonomyNode(Entity):
    kind = "taxonomy_node"
    taxonomy_id: str
    code: str                          # short, unique within the taxonomy: "OPS.CYB", "ET4", "ICT.SEC"
    name: str
    parent_id: Optional[str] = None    # None: a top-level node
    description: Optional[str] = None
    order: int = 0                     # display order among siblings
    retired: bool = False              # kept for history, not offered for new risks
    # secondary mappings, on node level: {framework taxonomy id: node id in that framework}
    maps_to: Dict[str, str] = field(default_factory=dict)
```

And on `Risk`:

```python
    taxonomy_node_id: Optional[str] = None             # its node in the primary taxonomy
    # exceptions only: {framework taxonomy id: node id}, where the inherited mapping does not fit
    taxonomy_overrides: Dict[str, str] = field(default_factory=dict)
```

`Risk.category` is removed from the model and the API in phase 1 (decision 4: RiskMesh is at
0.x and has no known outside users, so no transition period is needed). The column in workbooks
stays as an input that is matched to a node (6.3), and closed periods keep their `category` facts
and views unchanged (4). The break is listed in the release notes.

And on `Observation` (phase 2, decision 6):

```python
    taxonomy_node_id: Optional[str] = None   # optional: a node in the primary tree or a framework
```

### 2.2 Rules

- **Exactly one primary taxonomy per workspace** (decision 10). It is created on first start (or by
  migration) and cannot be deleted, only renamed and edited. Where a second tree must carry equal
  weight - a regulated subsidiary's own tree, or an acquired company's tree until it is
  harmonised - it is set up as an *unlocked* framework: it can be edited like the primary tree,
  the primary nodes are mapped to it, and the subsidiary's risks get overrides where needed.
  Later, "exactly one primary" may be relaxed to "one primary per business-unit subtree" (a
  subsidiary classifies in its own tree, mapped up to the group's); nothing in the model
  prevents that.
- **Any number of frameworks**, each `enabled` or not. A disabled framework is kept with its
  mappings but appears nowhere in the UI, reports or closings.
- **A risk has exactly one node per enabled taxonomy.** In the primary taxonomy it is chosen
  directly (`taxonomy_node_id`). In a framework it is *resolved*:
  1. the risk's override for that framework, if any; else
  2. the `maps_to` of the risk's primary node; else
  3. the `maps_to` of the nearest ancestor that has one; else
  4. "unmapped" - shown as a gap, counted in an "(unmapped)" row, never silently dropped.

  The resolution is a pure function (`domain/taxonomy.py`), so all backends and the engine agree.
- **Mapping is many-to-one, not many-to-many.** A primary node maps to one node per framework. If a
  primary node genuinely spans two framework nodes ("IT outage" is both Basel ET6 and ET7) the
  answer is to split the primary node or override per risk, not to split a risk's loss between
  nodes. Splitting would make the framework totals depend on an allocation key nobody can defend,
  and Basel and the EBA taxonomy themselves require each loss event in exactly one category
  (decision 2). The mapping view shows how many overrides each node has, as a hint that it should
  be split. A later extension may add "see also" references to further framework nodes, for
  documentation only and without figures.
- **A risk may sit on any node, not only leaves** (decision 3). Small organisations often use two
  levels and park a risk at the top ("Operational") until they know more, and the migration puts
  every existing category at the top level. Reports show such a risk under the node's "own" row,
  like units do today (`own` vs `rolled_up`), and the data-quality view lists "risks above leaf
  level". A taxonomy can set `leaves_only`, which turns that into a warning on the risk form and
  in uploads, never a refusal.
- **Codes are unique within a taxonomy and stable**; names may change. Reports, exports and the
  Excel sheet show both. Ids are never reused.
- **Depth**: no hard limit; the UI warns past 5 levels. Cycles are refused (same check as units).
- **Retiring instead of deleting**: a node with risks, history or mappings cannot be deleted, only
  retired (and its risks moved). A node with nothing attached can be deleted.

### 2.3 Why not just reuse `OrgDimension`/`OrgNode`?

They are close, but the semantics differ: a unit belongs to at most one value per dimension and
the dimension describes *who*, while a taxonomy describes *what kind* and every risk must have a
node. Keeping them apart avoids special cases in the accountability and matrix code. The storage,
cycle check, tree widget and Excel handling are shared helpers.

## 3. Aggregation

### 3.1 What adds up

Expected annual loss (EAL), risk counts, events, actual losses and (Euler) tail contributions are
additive: the figure of a node is the sum over the risks in its subtree. This is cheap (one pass
over the risks per taxonomy) and is exactly what phase 1 delivers in reports and closings.

### 3.2 What does not

Quantiles (p50, p90, p99/VaR) and TVaR are **not** additive: the p99 of "Operational" is not the
sum of its children's p99s, and the difference is the diversification benefit. Today's category
facts therefore carry no quantiles at all.

### 3.3 How quantiles per node are computed

The engine already keeps the simulated annual loss of every risk per trial
(`SimulationResult.risk_losses`, one array of `n_trials` per risk) and builds units' figures by
summing the arrays of the risks in the subtree (`unit_losses(..., include_children=True)`). Nodes
work the same way:

1. Bottom-up: a node's array = sum of its own risks' arrays + its children's arrays. Each risk is
   added once per taxonomy; each node array is computed once.
2. `loss_statistics` on each node array gives p50/p90/p99/TVaR and the standard errors.
3. For a framework, the same, with each risk placed by the resolution rule in 2.2.

No extra simulation is needed: the same trials, correlation and drivers already used for the
total. So node figures are consistent with the unit and total figures of the same run.

**Cost.** Time is O(risks × trials) to place risks plus O(nodes × trials) to add children, per
taxonomy. Memory is the issue: holding every node array at once is nodes × trials × 8 bytes.

| Tree | Trials | All node arrays at once |
|---|---|---|
| 30 nodes (small org) | 100 000 | 24 MB |
| 300 nodes, primary + 2 frameworks (~100 nodes each) | 100 000 | 400 MB |
| 2 000 nodes | 100 000 | 1.6 GB |

The design avoids that peak: traverse the tree post-order, compute statistics for a node as soon as
its array is complete, add it to its parent and free it. Peak memory is then proportional to the
tree's *depth* × trials (a few arrays), not its size. Sorting for quantiles is O(trials log trials)
per node; at 2 000 nodes × 100 000 trials that is a few seconds in NumPy, acceptable for a closing
but not for every page view, so:

- **Phase 1**: only EAL roll-up (additive, instant).
- **Phase 3**: quantiles per node are computed in analysis runs and closings, stored with the run
  (and as period facts), and read from there. Interactive pages show the last run's figures.
- Tail figures are computed for every level by default (decision 7). An optional `max_depth` in
  the configuration lets a large organisation limit closing time to, say, the top three levels;
  nobody needs to touch it. Rough extra time per run at 100 000 trials: under a second for ~30
  nodes, a few seconds for ~300, 10-30 seconds for ~2 000 (to be confirmed by the phase 3
  performance test).
- Nodes whose subtree has the same risks as their only child are not recomputed (pass-through).
- Monte Carlo error at a small node can be large; the existing sampling-error check
  (`sampling_errors`, the "uncertain" flag in closings) applies to node figures as it does to units.

## 4. History and audit

- **Closing freezes the classification.** Each risk-level `PeriodFact` gets `taxonomy_node_id`,
  `taxonomy_code` and `taxonomy_path` (names from the root, e.g. "Operational / Cyber / Ransomware")
  as they were at closing. Node-level facts (`level == "node"`, replacing `"category"`) carry
  `taxonomy_id`, `entity_id` = node id, `code`, `name`, `parent_id`, `depth`. Framework facts are
  written for each framework enabled at closing.
- **Moving or renaming a node never changes a closed period.** Reports of a closed period read only
  its facts, so they show the tree as it was. Comparisons across periods match on node id; a node
  that moved shows "moved from X" in the comparison (like units today), a renamed node shows both
  names.
- **Facts hash.** The new fields are part of the facts, so they are covered by `facts_hash` and the
  audit anchor made at closing: an edited classification of a closed period is detected by
  `verify_audit`.
- **Audit log.** Taxonomies, nodes, mappings and per-risk overrides are ordinary entities, so every
  create, change, move, retire, enable/disable and template import is in the hash chain with
  before/after values. Moving a node with its subtree is one audited change of `parent_id`, not
  one per risk; a bulk re-classification of risks is one audit entry per risk (the risk changed).
- **Old category facts.** Periods closed before the taxonomy keep their `level == "category"`
  rows unchanged. Reports treat them as a flat, one-level tree named "Categories (before
  taxonomy)", and `v_period_category` keeps working for them.

## 5. Appetite and evidence

### 5.1 Appetite per node

`Appetite` gains `taxonomy_node_id` (optional, alongside `business_unit_id`):

- Neither set: the whole organisation (as today).
- Unit only: the unit and its children (as today).
- Node only: the risks in the node's subtree, across the whole organisation.
- Both: the intersection ("cyber risks in Retail"). One level of intersection only.

Evaluation uses the node's simulated annual-loss array from 3.3, so a node appetite needs phase 3.
A node appetite on a framework node (e.g. a tolerance on Basel ET7) is allowed, and evaluated
through the resolved mapping. When a node is moved, its appetite moves with it (it is attached to
the node, so the subtree changes); the audit entry for the move lists the appetites affected.

### 5.2 Evidence

Today an observation counts for a risk when its category is one of the risk's evidence categories
or equals the risk's own category. Two questions follow from a tree:

1. **Should observation categories become taxonomy nodes?** No (decision 6). Observed events are
   usually finer than risk categories and come from incident logs and benchmark reports with
   their own wording. The evidence category stays free text and stays the key for evidence.
   - Phase 1: a pick list (`evidence_categories()` already exists) and a "merge variants" action
     ("merge 'Phishing' and 'phishing-mail'") that renames the category on every observation,
     benchmark and risk at once, recorded in the audit log.
   - Phase 2: an observation may also name a node (`Observation.taxonomy_node_id`) in the
     primary tree or in a framework. This is where Basel belongs for banks: loss events by event
     type, summed per Basel category, and later a loss-data report. The node does **not** feed
     calibration; only the explicit evidence categories do.
2. **Does a child's evidence count for a parent's risks, or the other way round?** The rule
   proposed:
   - The risk's own node name **no longer** counts as an evidence category automatically
     (decision 5). It was a shortcut that worked because both were free text; with codes and
     paths it would match too loosely, and renaming a node would quietly change the
     calibration. Migration turns today's implicit match into an explicit entry in
     `evidence_categories`, so nothing changes for existing risks (tested: the same evidence
     before and after migration on the demo data). In phase 2 the risk form *suggests* evidence
     categories, ranked by what other risks on the same node use.
   - **Downward** (an observation tagged to a parent node counting for risks in child nodes) is
     **not** automatic: "operational incident" says little about a specific ransomware risk, and
     counting it would inflate the frequency evidence of every child.
   - **Upward** (an observation that counts for a child's risk also counting for a risk on the
     parent node) is **not** automatic either, for the same reason the other way.
   - Instead, an observation can name a node (`Observation.taxonomy_node_id`, optional), and the
     evidence view shows "observations in this subtree" as context for review, without feeding
     the calibration maths. Only the existing explicit links (risk id, evidence category) feed it.

## 6. Migration

### 6.1 From free text to nodes, without data loss

Done once per workspace when the new version first opens it (and repeatable as a dry run):

1. Create the primary taxonomy "Risk categories".
2. Collect the distinct `Risk.category` values. Normalise for grouping only: trim, collapse
   spaces, case-fold. Values that differ only that way become one node; the most used spelling
   is the node's name.
3. One top-level node per group, code derived from the name (`CYBER`, `THIRD-PARTY`; suffixed if
   needed). No hierarchy is invented; the user arranges the tree afterwards.
4. Set each risk's `taxonomy_node_id`. Risks with no category go to no node (shown as
   "(unclassified)"); a node is not invented for them.
5. Add each risk's old category to its `evidence_categories` if it is not there (see 5.2).
6. Keep the original text: the value of `Risk.category` is recorded in the migration's audit
   entry (one entry per risk: `category_before`, `node_id`) before the field is dropped. Where
   normalisation merged variants, the audit entry says so.
7. Closed periods are untouched (4).

A dry-run report lists the proposed nodes, the variants merged into each and the risk counts,
so the user can rename or split before committing. Merging is the only lossy-looking step, and
it is reversible from the audit entries.

### 6.2 Backends

- **JSON**: two new entity lists (`taxonomies`, `taxonomy_nodes`); new fields default to empty, so
  old files read as before and are migrated on first write.
- **SQL**: tables `taxonomies` and `taxonomy_nodes` (the table generator appends "s" to the kind,
  which would give "taxonomys", so the name needs an explicit override); new columns on `risks`, `appetites`, `observations`, `period_facts` via the
  existing `_add_missing_columns`; a schema version bump. Views: `v_taxonomy` (node, code, name,
  parent, path, depth, per taxonomy), `v_period_node`, and `v_period_risk` gains node id/code/path.
  `v_period_category` stays for old periods.
- **Neo4j**: labels `:Taxonomy`, `:TaxonomyNode`; relationships from `REFERENCES`:
  `(:TaxonomyNode)-[:IN_TAXONOMY]->(:Taxonomy)`, `(:TaxonomyNode)-[:CHILD_OF]->(:TaxonomyNode)`,
  `(:Risk)-[:CLASSIFIED_AS]->(:TaxonomyNode)`. Mappings (`maps_to`, a dict) are stored as a JSON
  property like other dicts and additionally rebuilt as `(:TaxonomyNode)-[:MAPS_TO]->(:TaxonomyNode)`,
  so framework queries can be written in Cypher.

### 6.3 Excel workbook

- New sheet **Taxonomy**: one row per node - Taxonomy, Code, Name, Parent code, Description,
  Retired, and one "Maps to <framework>" column per enabled framework (codes, with a drop-down).
- Sheet **Risks**: the Category column becomes **Category code** (drop-down from the primary tree),
  with a read-only **Category path** column next to it. On upload, a value that is not a code but
  matches a node name (case-insensitive) is accepted with a warning in the preview; anything else
  is refused with the row number. Override columns per framework only appear when a framework is
  enabled.
- Locked framework nodes are exported for reference but changes to them are refused on upload.
- Assessment workbook import (`assess.py`): the category column is matched against codes, then
  names; unmatched values are listed in the preview with an option to create them as new top-level
  nodes.

### 6.4 Sandboxes

A sandbox never asks for a template: it copies the whole primary taxonomy and every *enabled*
framework with their mappings from its parent, whatever its `source` (empty, copy or units), so
risks created there are classified the same way. Copied nodes keep their ids, so origins match.

- **The tree is read-only in a sandbox** (decision 9). A sandbox is for working on risks, not for
  reorganising the taxonomy; a new tree is tried out in a workspace of its own or proposed in the
  main analysis. Risks in the sandbox can of course be placed on any node.
- **"Refresh tree from the main analysis"** brings later changes in: nodes with the same id are
  updated, new ones added, retired ones marked. Risks in the sandbox are never moved by it; a risk
  on a node that was deleted in the meantime is listed for the user to place.
- **Promoting a risk** matches on node id. If the node no longer exists in the main analysis, or
  is retired, the promotion is refused with a message asking for another node.

## 7. Templates and what may be shipped

Templates are JSON files under `riskmesh/reference/taxonomies/`, each with `id`, `version`,
`name`, `source`, `attribution`, `licence_note` and the nodes. Creating a taxonomy from a template
copies the nodes (with `source` = template id and version); a later template version can be
compared and merged on request, never automatically. All descriptions are written for RiskMesh in
our own words; only short labels and codes are taken from the standards.

| Candidate | Source and terms | Decision |
|---|---|---|
| **Generic ERM tree, by risk type** (7.1) | Own work, in the words of the demo data | **Ship** as the default for new workspaces. |
| **Generic ERM tree, by objective category** (strategic, operations, reporting, compliance) | Own work. The four words are common terms; the documentation may say factually that they "correspond to the four objective categories of COSO ERM (2004)", but the template is not called a COSO template and uses no COSO text, definitions or logo. | **Ship**, both as a start option for the primary tree and as the framework "Objective categories" (phase 2), from one file. |
| **Basel operational-risk event types** (7 level-1, 20 level-2) | BCBS (BIS) publications. The BIS terms allow non-commercial redistribution and the reproduction of a limited extract with BIS cited as source. The seven level-1 types are also in EU law (CRR Art. 324), and EU legal texts may be reused free of charge with acknowledgement (Commission Decision 2011/833/EU). | **Ship** the labels and codes of level 1 and level 2 with attribution, and own descriptions. Short labels are a limited extract; the definitions are not copied. |
| **EBA operational-risk loss taxonomy** under CRR3 Art. 317(9) (level-1 as CRR, a much finer level 2) | EBA draft RTS; not yet adopted as a delegated regulation when checked (Dec 2026). EBA publications may be reproduced with the source acknowledged; once adopted, the text is EU law and reusable. | **Not in phase 2.** Add as a separate template once the delegated regulation is in the Official Journal, from that text. |
| **Cyber/ICT branch for DORA/NIS2** | DORA (Reg. (EU) 2022/2554) and its RTS, NIS2 (Dir. (EU) 2022/2555): EU law, reusable with acknowledgement. Neither defines a risk taxonomy; they define ICT risk, ICT-related incidents, cyber threats and (NIS2 Art. 21(2)) ten measure areas. | **Ship** (phase 2) an own ICT branch (availability and continuity, security, change, data integrity, ICT third party) written by us, with each node referencing the DORA/NIS2 articles it relates to. The template and its documentation say plainly that it is RiskMesh's own breakdown with references, not an official DORA or NIS2 classification. The EBA's older ICT risk categories (EBA/GL/2017/05) are a reasonable model for the top level. |
| **ENISA Threat Taxonomy** | ENISA; reproduction is understood to be allowed with acknowledgement - **to be verified**, and whether a newer edition than 2016 exists. | **Ship in phase 2 if the terms hold**, as a framework for observations and risks. It classifies threats (causes), not risk types; the open questions are in section 11. |
| **Climate risk** (physical: acute, chronic; transition: policy and legal, technology, market, reputation) | The category names are common terms (TCFD, ISSB S2); descriptions in our own words. | Later, on demand. |
| **ESRS sustainability topics** (E1-E5, S1-S4, G1) | Delegated Regulation (EU) 2023/2772: EU law, reusable with acknowledgement. | Later, on demand (double materiality links ESG risks to these topics). |
| **NIST SP 800-30 threat sources** (adversarial, accidental, structural, environmental) | US government work, not subject to copyright in the US. | Later, on demand. |
| **Solvency II risk modules** | EU law. | Later, when an insurance user needs it. |
| **ISO/IEC 27001:2022 Annex A** | Copyrighted by ISO. | **Not a taxonomy**: it is a control catalogue and is already supported on controls, findings and KRIs (`Control.iso_refs`) by control number only, without ISO's titles or text. Stays there. |
| **ISO 31000, ISO/IEC 27005, ISO/IEC 27002, COBIT, COSO's own text** | Copyrighted by ISO, ISACA and COSO/AICPA; reproduction needs a licence. | **Do not ship.** Available through "bring your own framework" (7.2). |
| **ORX reference taxonomy** | Published by ORX for its members and the industry; redistribution terms unclear. | **Do not ship** unless ORX confirms in writing; bring your own meanwhile. |
| **IRM/AIRMIC/ALARM Risk Management Standard** | Terms to be checked. | Not needed: its top level matches the generic tree. |
| **NIST CSF 2.0** | US government work. | Not a risk taxonomy; possibly later as a control framework, not here. |
| **MITRE ATT&CK** | Free with attribution. | Too fine-grained for a risk taxonomy. |
| **Anything from Archer** (documents, taxonomies, wording, branding) | Proprietary. | **Excluded** entirely, also as inspiration for wording. |

Before release, the exact attribution wording for each shipped template is checked against the
source's current terms (BIS terms of use, EUR-Lex reuse notice, EBA legal notice) and recorded in
`NOTICE` and in the template's `attribution`, which reports print in their footer when a
framework view is shown.

### 7.1 The generic tree (by risk type)

Two levels, freely editable, in the words the demo data already uses so every demo category can
be placed without guessing:

- Strategic
- Financial
- Operational
  - Processes and people
  - Technology and cyber
  - Third party
- Compliance and legal
- Hazard (physical damage, natural events)

ICT stays under Operational by default, where Basel also puts it; an organisation that wants it
at the top moves it with one drag.

### 7.2 Bring your own framework

The template format (JSON, or the Excel *Taxonomy* sheet) is public. An organisation that holds a
licence for COBIT, ISO/IEC 27005, ORX or another protected framework builds its own file and
imports it as a framework (or as its primary tree). RiskMesh ships the mechanism, never the
content. It is the same import as "own tree" at first start (section 8).

## 8. User interface (outline)

- **First start of a new workspace** (decision 1) offers: the generic tree by risk type
  (preselected), the generic tree by objective category, an empty tree, or an own tree from a file
  (Excel *Taxonomy* sheet or template JSON). For deployments the same choice can be set in the
  configuration, and is used **only when the workspace is created**; afterwards the tree is data,
  changed in RiskMesh and recorded in the audit log, so a restart never overwrites it:

  ```toml
  [workspaces.acme.taxonomy]
  template = "generic-erm"          # or: file = "taxonomies/acme.xlsx"
  ```

  Existing workspaces get their tree from the migration (6.1); no template is imposed on them.
  The same file format exports a tree for use in another workspace.
- **Small organisation, default**: Settings → "Risk categories" shows one tree (add, rename, drag
  to move, retire). The risk form has a tree picker. No mention of frameworks until one is enabled.
- **Frameworks**: Settings → "Frameworks" lists the templates; enabling one creates it and opens
  the mapping view: the primary tree on the left, the framework on the right, with coverage
  ("82 % of EAL mapped, 3 nodes unmapped"). Overrides are set on the risk form under "Framework
  classification", shown only when a framework is enabled, with the inherited value displayed.
- Reports, dashboard and heat map gain a "Group by" choice: business unit / primary taxonomy (level
  1, 2, ...) / each enabled framework.
- API: `/taxonomies`, `/taxonomies/{id}/nodes`, node `move`, `retire`, `map`; risk payloads take
  `taxonomy_node_id` and return `taxonomy_node_id`, `taxonomy_code` and `taxonomy_path`.
  `category` is gone from the API (decision 4). Workbook uploads still match a category column to
  a node by code, then name; an ambiguous or unknown value is refused, and a node is **never**
  created automatically from it.

## 9. Phases

Sizes are rough, in focused working days including tests and docs.

| Phase | Content | Size |
|---|---|---|
| **1. Primary tree** | `Taxonomy`/`TaxonomyNode`, `Risk.taxonomy_node_id`, `category` removed from model and API; migration with dry run (the implicit evidence match made explicit); JSON/SQL/Neo4j; Excel *Taxonomy* sheet and Risks column; first-start choice (two generic trees, empty, own file) and configuration; API and GUI tree editor and picker; non-leaf placement with the `leaves_only` warning; evidence pick list and "merge variants"; EAL/count roll-up in reports, dashboard and closings (`level == "node"` facts, frozen path); read-only tree in sandboxes with "refresh from main"; SQL views. | 9-13 days |
| **2. Frameworks and mappings** | `role = framework`, enable/disable, locked templates and unlocked own frameworks; `maps_to` and per-risk overrides; resolution function; mapping view with coverage and override counts; templates: own ICT/DORA-NIS2 branch, Basel ET level 1+2, Objective categories, and ENISA if its terms hold, all with attribution; "bring your own framework" import; `Observation.taxonomy_node_id`; evidence-category suggestions; EAL per framework in reports and closings; Excel mapping columns. | 7-10 days |
| **3. Appetite and tails per node** | Post-order node arrays from `risk_losses` with bounded memory; p50/p90/p99/TVaR per node and framework in runs and closings, all levels by default with optional `max_depth`, with sampling-error flags; `Appetite.taxonomy_node_id` (and unit ∩ node); evidence view by subtree; performance test at 2 000 nodes × 100 000 trials. | 7-10 days |

Each phase can be released on its own; phase 1 alone fixes the spelling-variant problem and gives
the small organisation a tree.

## 10. Decisions taken (2026-12-11)

| # | Question | Decision |
|---|---|---|
| 1 | Starting tree for new workspaces | Chosen at first start: generic tree by risk type (preselected, 7.1), generic tree by objective category, empty, or own tree from a file. Can be set in the configuration, used only when the workspace is created. Existing workspaces get their tree from the migration. |
| 2 | Mapping cardinality | One framework node per primary node; per-risk overrides for exceptions; no percentage splits. "See also" references, without figures, may come later. |
| 3 | Risks on non-leaf nodes | Allowed and made visible ("risks above leaf level"); a taxonomy can set `leaves_only`, which warns but never blocks. |
| 4 | `category` in the API | Removed from model and API in phase 1 (0.x, no known outside users); kept as a matched input column in workbooks, and permanently in closed periods and the SQL views. Listed in the release notes. |
| 5 | "Own category counts as evidence" | Dropped; the migration makes it explicit in `evidence_categories`. Suggestions on the risk form in phase 2. |
| 6 | Observation categories | Stay free text and stay the evidence key; pick list and "merge variants" in phase 1; optional node (primary or framework, e.g. Basel) on observations in phase 2, without effect on calibration. |
| 7 | Depth of tail figures | All levels by default; optional `max_depth`; uncertain figures flagged, not hidden. |
| 8 | Framework templates | Phase 2: own ICT/DORA-NIS2 branch, Basel level 1+2, Objective categories, and the ENISA Threat Taxonomy if its terms hold. Later on demand: climate risk, ESRS, NIST SP 800-30, EBA CRR3 (once adopted), Solvency II. Protected frameworks (COBIT, ISO, COSO's text, ORX) only through "bring your own". ISO/IEC 27001 Annex A stays on controls. |
| 9 | Taxonomy in sandboxes | Read-only, copied from the parent, with "refresh tree from the main analysis". |
| 10 | Several primary trees | One primary per workspace; a second tree of equal weight is an unlocked framework. "One primary per business-unit subtree" is a later option. |

## 11. Cyber and information security: open questions

The ENISA Threat Taxonomy classifies *threats* (causes), while the primary tree and the ICT branch
classify *risk types*, and ISO/IEC 27001 Annex A is a *control* catalogue. How the three layers
fit together needs its own short design note, written once phase 1 is built and there is a real
tree to look at. The questions so far:

1. **One threat per risk?** The mapping rule allows one node per framework. A risk such as "data
   breach" can come from hacking or from an employee's mistake. The rule holds if risks are
   described at scenario level (threat × asset); that is a method choice, not only a data model
   choice.
2. **Risks or events?** For observations ENISA fits well, since each incident has one threat
   (decision 6). For risks it depends on question 1.
3. **Threat, risk and control as three layers.** Should threat → control be modelled directly,
   or only through the risk (threat → risk → ISO 27001 control)?
4. **Two frameworks on cyber at once.** The ICT branch (by risk type) and ENISA (by cause) can
   both be enabled. Is that understandable to users, and how do reports show it?
5. **Terms and edition.** ENISA's reproduction terms are to be verified, and whether there is a
   newer edition than 2016.
6. **Existing reference data.** RiskMesh already groups reference scenarios by control objective
   with Annex A references (`domain/reference.py`); can ENISA threats be linked to them?
