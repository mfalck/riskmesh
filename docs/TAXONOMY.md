# Risk taxonomy - design draft

Status: **design only, nothing built.** For review; the open decisions are in section 10.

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
    locked: bool = False               # a framework template's nodes cannot be edited, only mapped to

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

`Risk.category` stays during a transition (section 5) as a *derived, read-only* copy of the node's
name, so existing reports, API clients and the Power BI views keep working.

### 2.2 Rules

- **Exactly one primary taxonomy per workspace.** It is created on first start (or by migration)
  and cannot be deleted, only renamed and edited.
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
  nodes. Splitting would make the framework totals depend on an allocation key nobody can defend.
- **A risk may sit on any node, not only leaves.** Small organisations often use two levels and
  park a risk at the top ("Operational") until they know more. Reports show such a risk under the
  node's "own" row, like units do today (`own` vs `rolled_up`).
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
- An optional `max_depth` for tail figures (default: all levels) lets a large organisation limit
  closing time to, say, the top three levels.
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

1. **Should observation categories become taxonomy nodes?** Not in the first phases. Observed
   events are usually finer than risk categories and come from incident logs and benchmark
   reports with their own wording. The evidence category stays free text, with a pick list
   (`evidence_categories()` already exists) and a normalisation step (trim, case-fold, merge
   variants on request). Later an optional "event types" taxonomy could be used for them.
2. **Does a child's evidence count for a parent's risks, or the other way round?** The rule
   proposed:
   - The risk's own node name **no longer** counts as an evidence category automatically. It was a
     shortcut that worked because both were free text; with codes and paths it would match too
     loosely. Migration turns today's implicit match into an explicit entry in
     `evidence_categories`, so nothing changes for existing risks.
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
6. Keep the original text: `Risk.category` is not removed; it becomes the derived copy, and the
   original value is recorded in the migration's audit entry (one entry per risk:
   `category_before`, `node_id`). Where normalisation merged variants, the audit entry says so.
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

A sandbox copies the whole primary taxonomy and every *enabled* framework with their mappings,
whatever its `source` (empty, copy or units), so risks created there can be classified the same
way. Copied nodes keep their ids, so origins match. Taxonomy changes made in a sandbox are **not**
promoted back (the tree is shared by the whole workspace and should be changed there); promoting a
risk whose node does not exist in the main analysis is refused with a clear message.

## 7. Templates and what may be shipped

Templates are JSON files under `riskmesh/reference/taxonomies/`, each with `id`, `version`,
`name`, `source`, `attribution`, `licence_note` and the nodes. Creating a taxonomy from a template
copies the nodes (with `source` = template id and version); a later template version can be
compared and merged on request, never automatically. All descriptions are written for RiskMesh in
our own words; only short labels and codes are taken from the standards.

| Candidate | Source and terms | Decision |
|---|---|---|
| **Generic ERM top level** (strategic, financial, operational, compliance/legal, hazard, ...) | Own work, as in the demo data | **Ship** as the default for new workspaces. |
| **Basel operational-risk event types** (7 level-1, 20 level-2) | BCBS (BIS) publications. The BIS terms allow non-commercial redistribution and the reproduction of a limited extract with BIS cited as source. The seven level-1 types are also in EU law (CRR Art. 324), and EU legal texts may be reused free of charge with acknowledgement (Commission Decision 2011/833/EU). | **Ship** the labels and codes of level 1 and level 2 with attribution, and own descriptions. Short labels are a limited extract; the definitions are not copied. |
| **EBA operational-risk loss taxonomy** under CRR3 Art. 317(9) (level-1 as CRR, a much finer level 2) | EBA draft RTS; not yet adopted as a delegated regulation when checked (Dec 2026). EBA publications may be reproduced with the source acknowledged; once adopted, the text is EU law and reusable. | **Not in phase 2.** Add as a separate template once the delegated regulation is in the Official Journal, from that text. |
| **Cyber/ICT branch for DORA/NIS2** | DORA (Reg. (EU) 2022/2554) and its RTS, NIS2 (Dir. (EU) 2022/2555): EU law, reusable with acknowledgement. Neither defines a risk taxonomy; they define ICT risk, ICT-related incidents, cyber threats and (NIS2 Art. 21(2)) ten measure areas. | **Ship** an own ICT branch (availability and continuity, security, change, data integrity, ICT third party, plus cyber threat leaves) written by us, with each node referencing the DORA/NIS2 articles it relates to. The EBA's older ICT risk categories (EBA/GL/2017/05) are a reasonable model for the top level and EBA allows reproduction with acknowledgement. |
| **ISO 31000, ISO/IEC 27005, ISO/IEC 27002** | Copyrighted by ISO; reproduction needs a licence. | **Do not ship.** Users can build their own tree; codes such as control references may be typed by users. |
| **COSO ERM** | Copyrighted by COSO/AICPA. | **Do not ship.** |
| **ORX reference taxonomy** | Published by ORX for its members and the industry; redistribution terms unclear. | **Do not ship** unless ORX confirms in writing. |
| **NIST CSF 2.0** | US government work, not subject to copyright in the US (foreign rights may be asserted). | Not a risk taxonomy; possibly later as a control framework, not here. |
| **Anything from Archer** (documents, taxonomies, wording, branding) | Proprietary. | **Excluded** entirely, also as inspiration for wording. |

Before release, the exact attribution wording for each shipped template is checked against the
source's current terms (BIS terms of use, EUR-Lex reuse notice, EBA legal notice) and recorded in
`NOTICE` and in the template's `attribution`, which reports print in their footer when a
framework view is shown.

## 8. User interface (outline)

- **Small organisation, default**: Settings → "Risk categories" shows one tree (add, rename, drag
  to move, retire). The risk form has a tree picker. No mention of frameworks until one is enabled.
- **Frameworks**: Settings → "Frameworks" lists the templates; enabling one creates it and opens
  the mapping view: the primary tree on the left, the framework on the right, with coverage
  ("82 % of EAL mapped, 3 nodes unmapped"). Overrides are set on the risk form under "Framework
  classification", shown only when a framework is enabled, with the inherited value displayed.
- Reports, dashboard and heat map gain a "Group by" choice: business unit / primary taxonomy (level
  1, 2, ...) / each enabled framework.
- API: `/taxonomies`, `/taxonomies/{id}/nodes`, node `move`, `retire`, `map`; risk payloads accept
  `taxonomy_node_id` and keep accepting `category` (resolved to a node by code or name, refused if
  ambiguous) during the transition.

## 9. Phases

Sizes are rough, in focused working days including tests and docs.

| Phase | Content | Size |
|---|---|---|
| **1. Primary tree** | `Taxonomy`/`TaxonomyNode`, `Risk.taxonomy_node_id`, `category` as derived copy; migration with dry run; JSON/SQL/Neo4j; Excel *Taxonomy* sheet and Risks column; API and GUI tree editor and picker; generic ERM template; EAL/count roll-up in reports, dashboard and closings (`level == "node"` facts, frozen path); sandbox copy; SQL views. | 8-12 days |
| **2. Frameworks and mappings** | `role = framework`, enable/disable; `maps_to` and per-risk overrides; resolution function; mapping view with coverage; Basel ET and own ICT/DORA-NIS2 templates with attribution; EAL per framework in reports and closings; Excel mapping columns. | 6-9 days |
| **3. Appetite and tails per node** | Post-order node arrays from `risk_losses` with bounded memory; p50/p90/p99/TVaR per node and framework in runs and closings, with sampling-error flags; `Appetite.taxonomy_node_id` (and unit ∩ node); evidence view by subtree; performance test at 2 000 nodes × 100 000 trials. | 7-10 days |

Each phase can be released on its own; phase 1 alone fixes the spelling-variant problem and gives
the small organisation a tree.

## 10. Open decisions

1. **Default tree for new workspaces**: start with the generic ERM top level, or empty?
2. **Mapping cardinality**: one framework node per primary node (proposed), or allow a split with
   percentages for the rare node that spans two framework nodes?
3. **Risks on non-leaf nodes**: allow (proposed), or require leaves once a tree has more than one
   level?
4. **`Risk.category` in the API**: keep it as a derived copy for how long - one release, or until
   a major version?
5. **Evidence**: drop the automatic "own category counts as evidence" match after migration (it
   is turned into explicit entries, proposed), or keep it on node name?
6. **Observation categories**: stay free text (proposed) or become an "event types" taxonomy later?
7. **Tail figures depth**: compute quantiles for every node at closing (proposed), or only the top
   N levels by default for large trees?
8. **Framework templates in phase 2**: Basel level 1+2 and the own ICT branch (proposed); add the
   EBA CRR3 level-2 taxonomy only when it is adopted?
9. **Sandboxes**: may a sandbox change the taxonomy locally (proposed: yes, not promoted back), or
   should the tree be read-only there?
10. **Several primary trees**: is one primary per workspace enough, or do some organisations need
    two equal trees (e.g. a group tree and a regulated subsidiary's tree)? The model allows it
    later by relaxing the "exactly one primary" rule.
