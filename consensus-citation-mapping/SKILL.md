---
name: consensus-citation-mapping
description: Use when building or revising scientific manuscript citations with consensus MCP and you need stable document-level reference numbering, reusable paper identity, and claim-level provenance across multiple sections.
---

# Consensus Citation Mapping

## Overview

Use this skill when you need to support scientific manuscript prose with real literature using the `consensus` MCP. This skill extends **scientific-writing** and adds a structured, per-manuscript citation state model so that section-by-section citation work does not create duplicated references or unstable numbering.

Core principles:
- **Citations attach to claims, not paragraphs.**
- **Paper identity is global within a manuscript.**
- **Reference numbers attach to papers, not sections.**
- **Repeated use of one paper is stored as repeated support/occurrence, not duplicated references.**
- **SQLite is the manuscript citation source of truth; markdown exports are views, not authorities.**

If you cite first and analyze later, numbering drifts, support becomes vague, and later reordering becomes unstable.

## When to Use

Use when:
- a manuscript section needs real citations from peer-reviewed literature
- a user asks you to use consensus MCP for a paragraph, section, or full manuscript
- you are rebuilding unstable in-text references
- you need claim-level provenance **and** stable document-level numbering
- the same papers may recur across Introduction / Results / Discussion / Methods and must reuse one reference number within the same manuscript

Do not use this as a shortcut for dumping 2-5 references at the end of a paragraph.

## Required Workflow

### 1. Create one SQLite citation state per manuscript

For each manuscript, create **one** SQLite database as the source of truth for citation state.

Recommended path:
- `sources/citation_state.sqlite`

This database is manuscript-specific, not global across projects or papers.

### 2. Audit the text sentence by sentence

Before searching, split the target passage into sentence-level claim units.

For each sentence, decide:
- does it need citation?
- what type of claim is it?
  - background
  - method support
  - benchmark/tool support
  - disease biology
  - interpretation
  - mechanistic context
  - limitation/future direction
- is it one standalone claim, or tightly coupled to the next sentence?

Default rule: work at sentence level. Merge adjacent sentences only when they express one clearly unified claim supported by the same source.

Store these units in the manuscript database as claims before assigning any citation numbers.

### 3. Search for the claim, not the paragraph topic

Write one focused query per citation-worthy claim.

Examples:
- Good: `nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty`
- Good: `COPD oxidative stress epithelial injury endoplasmic reticulum stress review`
- Bad: `COPD transcriptomics`
- Bad: `papers for this paragraph`

### 4. Run consensus deliberately

Example tool call shape:
- `mcp__consensus__search({"query": "nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty"})`

Rules:
- review multiple returned papers when possible
- prefer direct support over merely related papers
- prefer primary sources for technical/method claims when available
- prefer reviews for broad background claims when appropriate
- prefer disease-specific evidence for disease-specific sentences
- if support is broader than the sentence, record that caution explicitly

### 5. Normalize paper identity before assigning any numbers

When a selected paper is found, do **not** create section-local aliases like `p1`, `p2`, `p3` and do **not** assign a reference number yet.

Instead:
1. extract core metadata
2. compute a manuscript-wide `canonical_key`
   - Consensus paper URL preferred: `consensus:<normalized-consensus-paper-url-without-tracking>`
   - fallback: `title:<normalized-title>|year:<year>`
3. upsert into the manuscript `papers` table
4. reuse the existing `paper_id` if the paper is already known in this manuscript database

Normalization rule for consensus links:
- keep the stable paper page URL
- remove tracking/query suffixes such as `?utm_source=claude_code`

This step prevents the same article from being rediscovered as a new source in different sections.

### 6. Register support at the claim level

For every selected paper, record a claim-level support row.

This row must include:
- `claim_id`
- `paper_id`
- `search_id`
- `cite_reason`
- `evidence_snippet`
- `caution_note`
- `selection_order`
- `is_primary`

Important:
- the **same paper may support multiple claims**
- this repeated use should create multiple `claim_support` rows
- repeated claim support is **not** a duplicate reference

### 7. Assign reference numbers only at the document level

After claim mapping is stable, assign reference numbers from the manuscript database.

Rules:
1. a paper gets at most **one** `reference_number` within a manuscript
2. if a `paper_id` already has a reference number, reuse it everywhere
3. only assign a new number when a genuinely new paper enters the manuscript source set
4. citation numbering must be driven from the database, never from section-local files

### 8. Insert citations into prose from the database state

When inserting citations into the manuscript:
- resolve each claim's cited papers to their existing `reference_number`
- insert those numbers at the sentence or tightly coupled claim level
- record the insertion as a `citation_occurrence`

This is how the system preserves one paper → one number, even when the paper appears in multiple sections.

### 9. Export readable views for inspection

After the database state is updated, export human-readable artifacts.

Recommended exports:
- section claim maps, e.g. `citation_map_introduction.md`
- search logs, e.g. `papers_<topic>.md`
- paper registry export, e.g. `citation_registry_export.tsv`
- citation occurrence export, e.g. `citation_occurrences_export.tsv`

These exports are for review and audit. They are not the authoritative state.

## Required State Model

The SQLite database should contain, at minimum, the following logical layers.

### `papers`
One row per unique paper identity **within one manuscript database**.

Minimum fields:
- `paper_id`
- `canonical_key`
- `consensus_url`
- `title`
- `authors`
- `year`
- `journal`
- `citation_count`
- `raw_metadata_json`

### `claims`
One row per citation-bearing claim unit.

Minimum fields:
- `claim_id`
- `section`
- `sentence_id`
- `exact_claim_text`
- `claim_type`
- `needs_citation`
- `consensus_query`
- `status`

### `search_logs`
One row per literature search event.

Minimum fields:
- `search_id`
- `query`
- `section_scope`
- `raw_result_path`
- `created_at`

### `claim_support`
One row per claim-paper support relationship.

Minimum fields:
- `claim_support_id`
- `claim_id`
- `paper_id`
- `search_id`
- `cite_reason`
- `evidence_snippet`
- `caution_note`
- `selection_order`
- `is_primary`
- `consensus_url_used`

### `references`
One row per paper that has been assigned a manuscript reference number.

Minimum fields:
- `reference_id`
- `paper_id`
- `reference_number`
- `first_claim_id`
- `status`
- `consensus_url`

Required invariant:
- one `paper_id` → one `reference_number` per manuscript

### `citation_occurrences`
One row per actual insertion/use of a paper in manuscript text.

Minimum fields:
- `occurrence_id`
- `claim_id`
- `paper_id`
- `reference_number`
- `target_path`
- `target_location`
- `inserted_snapshot`
- `insertion_status`
- `consensus_url`

## Required Claim Map (export view)

Before or after insertion, export claim maps for human inspection.

Minimum fields:
- `sentence_id` or `claim_id`
- `section`
- `exact_claim_text`
- `claim_type`
- `needs_citation`
- `consensus_query`
- `selected_paper_ids`
- `cite_reason`
- `evidence_snippet`
- `caution_note`
- `source_log_path`
- `status`

## Cite Reason

`cite_reason` explains why the paper is appropriate for this exact sentence.

Examples:
- `Supports the statement that native nanopore direct RNA sequencing preserves transcript structure and RNA modification information in the same assay.`
- `Provides review-backed support that 5' truncation and incomplete full-length recovery are known limitations of native RNA sequencing.`
- `Supports the claim that oxidative stress and ER-stress programs are central to COPD pathology.`

## Evidence Snippet

`evidence_snippet` is a concise support note grounded in the returned metadata, abstract, or summary.

Examples:
- `Review describes native RNA sequencing as preserving RNA modifications and poly(A) information while avoiding reverse transcription.`
- `Paper reports recurrent incomplete 5' coverage in direct RNA sequencing datasets.`

## Recommended Saved Artifacts

Recommended pattern:
- one SQLite state file per manuscript, e.g. `sources/citation_state.sqlite`
- one search log per query/topic, e.g. `papers_<topic>.md`
- one exported claim map per section/task, e.g. `citation_map_<section>.md`
- one exported registry / occurrence view when needed
- store and reuse the stable consensus paper URL with tracking suffixes removed, e.g. `https://consensus.app/papers/details/<paper-id>/`

### Example search log

```markdown
# Consensus search log: nanopore DRS truncation

## Query
`nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty`

## Selected papers
### Paper 1
- Title:
- Authors:
- Year:
- Journal:
- Consensus link: https://consensus.app/papers/details/<paper-id>/
- Citation count:
- Study type / quality:
- Abstract summary:
- Why selected:
- Scope cautions:
```

### Example claim map export

```markdown
# Citation map: Introduction

| sentence_id | exact_claim_text | claim_type | query | selected_paper_ids | cite_reason | evidence_snippet | caution_note | source_log_path | status |
|---|---|---|---|---|---|---|---|---|---|
| intro_01 | Native RNA sequencing preserves transcript structure and RNA modification information in the same assay. | technology background | nanopore native RNA sequencing RNA modifications transcript structure | paper_7;paper_11 | Supports combined structural and epitranscriptomic capability claim. | Review and primary study both describe direct profiling of native RNA molecules with retained modification information. | Prefer primary source if wording is strong. | papers_direct_rna.md | mapped |
```

## Cite Insertion Rules

After claim mapping is stable:
1. insert citations at sentence or tightly coupled claim level
2. distribute citations naturally across the paragraph
3. do **not** attach one large citation block to the paragraph end unless the paragraph is truly one unified claim
4. use stronger evidence for stronger claims
5. use cautious phrasing when support is indirect, broader than the manuscript context, or review-based rather than directly experimental
6. assign reference numbers only from the manuscript database
7. if the same source is reused for multiple mapped claims, reuse the same citation number
8. assign a new citation number only when a genuinely new paper enters the manuscript source set
9. preserve existing citation numbers whenever the mapped source set for a claim has not changed
10. if the mapped source set changes only in ordering, keep the existing citation numbers; renumber only when source membership actually changes

## Anti-Patterns

Do **not**:
- search one broad topic for an entire paragraph and scatter a few references at the end
- reuse one review to support unrelated biological, technical, and interpretive claims without documenting why
- select papers only because they are highly cited if they do not support the exact sentence
- keep a strong claim when the best paper only weakly supports it
- assign citation numbers before claim mapping is finished
- lose provenance by storing only titles without query, reason, and support notes
- create section-local `p1/p2/p3` identities as if they were stable paper IDs
- assign a fresh reference number to a paper that already exists in the manuscript database
- model repeated citation of one paper as duplicate reference rows instead of repeated support/occurrence rows
- treat markdown exports as the authoritative citation state

## Validation

Before finalizing references, confirm:
- every in-text citation traces back to a mapped claim
- every mapped claim has a cite reason
- every mapped paper has core metadata captured
- each manuscript uses exactly one SQLite citation state file
- each paper has at most one reference number within that manuscript database
- repeated use of one paper across sections appears as repeated claim support / occurrence, not duplicated references
- stable consensus paper links are stored without tracking query suffixes such as `?utm_source=claude_code`
- numbering is assigned only after the claim map is stable
- unsupported claims are rephrased or removed

## Operational Notes

When executing this skill in practice:
- create or update the manuscript SQLite state before editing in-text citations
- treat the database as the only authority for `paper_id` and `reference_number`
- regenerate markdown exports after meaningful state changes so humans can inspect the mapping
- if an older markdown-only workflow already exists, migrate identities into SQLite first and then continue citation work from the database-backed state
- if a paper is rediscovered with slightly different metadata, reconcile identity at the `papers` layer rather than creating a new reference assignment

## Relationship to Other Skills

This skill extends **scientific-writing**:
- research before writing
- integrate citations naturally into prose
- keep citation density appropriate to the section
- verify citations against original sources or reliable metadata

Use **citation-management** when metadata are incomplete or references need formal validation.
