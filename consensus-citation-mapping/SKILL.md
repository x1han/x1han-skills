---
name: consensus-citation-mapping
description: Use when building or revising scientific manuscript citations with consensus MCP and you need stable document-level reference numbering, reusable paper identity, and claim-level provenance across multiple sections.
---

# Consensus Citation Mapping

## Overview

Use this skill to map manuscript claims to real literature from `consensus` MCP while keeping one manuscript-level citation state.

**Required dependency:** use `consensus` MCP for literature retrieval and claim support review.
**Required companion skill:** use `claude-scientific-writer:scientific-writing` when mapped evidence needs to be turned into polished manuscript prose.

Core principles:
- **Citations attach to claims, not paragraphs.**
- **Paper identity is global within a manuscript.**
- **Reference numbers attach to papers, not sections.**
- **Support is tiered: `abstract_supported`, `fulltext_supported`, and `insufficient_no_fulltext` are distinct states.**
- **Method/tool citations are attribution and reproducibility citations, not biological-conclusion support.**
- **Final manuscript citations must resolve to journal articles.**
- **Every mapped claim must record manuscript text span ↔ evidence span ↔ source type.**
- **Repeated use of one paper creates repeated support/occurrence rows, not duplicate references.**
- **SQLite is authoritative; markdown exports are inspection views.**
- **For a scoped passage, do not begin manuscript-text citation insertion until all citation-bearing claims are mapped and all blockers are resolved.**
- **After insertion, audit adjacent citation overlap; split by default unless the sentences belong to the same claim chain.**

## When to Use

Use when:
- a manuscript section or claim set needs real citations from peer-reviewed literature
- you are rebuilding unstable in-text references
- you need claim-level provenance **and** stable document-level numbering
- the same papers may recur across sections and must reuse one reference number within the same manuscript
- you need manuscript-wide citation state, evidence gating, and overlap audit for already-scoped text

Do not use this as a shortcut for dumping 2-5 references at the end of a paragraph.
Do not use this skill as the primary workflow for expanding a results-only draft into full Introduction or Discussion sections; use `results-to-introduction-discussion` for that orchestration.

## Required Workflow

### 1. Create one SQLite citation state per manuscript

For each manuscript, create **one** SQLite database as the source of truth for citation state.

Recommended path:
- `sources/citation_state.sqlite`

This database is manuscript-specific, not global across projects or papers.

### 2. Audit the text sentence by sentence

Split the target passage into sentence-level claim units.

For each sentence, decide:
- whether it needs citation
- a support-review-oriented claim label suitable for the manuscript domain
- whether the citation function is background support, result interpretation, biological claim support, or method/tool/database attribution
- whether it is standalone or tightly coupled to the next sentence
- the exact manuscript text span needing support
- whether it belongs to a same-claim chain with the next sentence
- whether abstract-level support is likely to be enough

Default: work at sentence level. Merge adjacent sentences only when they form one claim chain with one evidence basis. If adjacent sentences perform different claim functions, plan to split citations unless review shows the same papers directly support both.

Complete and store the full scoped claim inventory before assigning reference numbers or inserting any manuscript citations.

### 3. Search for the claim, not the paragraph topic

Write one focused query per citation-worthy claim.

Examples:
- Good: `nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty`
- Bad: `COPD transcriptomics`

### 4. Run consensus deliberately

Example tool call shape:
- `mcp__consensus__search({"query": "nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty"})`

Rules:
- review multiple papers when possible
- prefer direct support over relatedness
- prefer primary sources for technical/method claims
- for methods actually used in the manuscript, prefer the original tool, algorithm, database, benchmark, or protocol paper over a review
- prefer reviews for broad background claims
- prefer disease-specific evidence for disease-specific sentences
- record caution when support is broader than the sentence
- classify each claim-paper relationship as exactly one of:
  - `abstract_supported`
  - `fulltext_supported`
  - `method_attribution_supported`
  - `insufficient_no_fulltext`
- if the claim is stronger than the abstract/summary can support, do **not** treat it as supported
- if stronger evidence is needed and adequate full text is unavailable, treat the scoped claim map as blocked and do not insert any manuscript citations for that scoped passage until the user provides the relevant passage, PDF, screenshot, or copied text

### 4a. Handle Methods citations as attribution

Methods citations have a different purpose from Introduction, Results, and Discussion citations.

When a Methods sentence names or depends on an external method, tool, algorithm, database, reference resource, benchmark, or published protocol that was actually used, set `needs_citation = true` and map it as a method citation whenever a journal-article source exists.

Use method-specific metadata:
- `claim_type`: `method_tool_attribution`, `software_citation`, `database_citation`, `algorithm_citation`, `protocol_citation`, or another explicit method category
- `support_state`: `method_attribution_supported` when the paper is being cited to attribute the method/tool/resource rather than to prove a biological or clinical conclusion
- `cite_reason`: state that the paper is the original or accepted citation for the tool, database, algorithm, benchmark, or protocol used in the analysis
- `evidence_span`: point to the abstract, methods, title, software paper, or publisher metadata showing that the source describes the cited resource

Do not demand the same kind of causal or biological evidence required for a Results or Discussion claim when the citation function is method attribution. Do require stronger evidence when the Methods sentence makes a performance, superiority, benchmarking, or error-reduction claim beyond simply naming or using the method.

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
- `support_state`
- `source_type`
- `manuscript_text_span`
- `evidence_span`
- `cite_reason`
- `evidence_snippet`
- `caution_note`
- `selection_order`
- `is_primary`
- `is_journal_article`
- `eligible_for_final_citation`
- `fulltext_needed`
- `insufficient_reason`

Important:
- the same paper may support multiple claims
- repeated support creates multiple `claim_support` rows, not duplicate references
- `support_state` is per claim-paper relationship, not per paper
- `source_type` identifies where support came from, e.g. `consensus_abstract`, `pubmed_abstract`, or `publisher_fulltext`
- for Methods attribution citations, `support_state = method_attribution_supported` means the paper is eligible because it documents or is the accepted citation for a method, tool, database, algorithm, benchmark, or protocol actually used
- if `support_state = insufficient_no_fulltext`, set `eligible_for_final_citation = false` and record what stronger evidence is missing

### 7. Assign reference numbers only at the document level

Only after the scoped claim map is complete and all scoped blockers are resolved, assign reference numbers from the manuscript database.

Rules:
1. a paper gets at most **one** `reference_number` within a manuscript
2. reuse an existing `reference_number` whenever the `paper_id` is already known
3. assign a new number only when a genuinely new paper enters the manuscript source set
4. drive numbering from the database, never from section-local files
5. only journal-article-eligible papers should proceed to final numbered manuscript references
6. non-journal sources may inform search or verification, but must not appear in the final manuscript citation set

### 8. Insert citations into prose from the database state

Insertion is all-or-nothing for the scoped passage.

When inserting citations:
- resolve each claim's papers to existing `reference_number` values
- insert citations at sentence or tightly coupled claim level
- record each insertion as a `citation_occurrence`
- do **not** insert manuscript citations for the scoped passage if any in-scope claim remains unmapped, has unresolved `insufficient_no_fulltext`, still needs stronger support, or lacks resolved final-citation eligibility
- do **not** proceed when stronger support is needed but full text has not been reviewed; ask the user for the relevant passage, PDF, screenshot, or copied text instead
- only insert citations whose paper is journal-article eligible and whose support row is `eligible_for_final_citation = true`

This preserves one paper → one number even when the paper appears in multiple sections.

### 9. Export readable views for inspection

After the database state is updated, export human-readable artifacts.

Recommended exports:
- section claim maps, e.g. `citation_map_introduction.md`
- search logs, e.g. `papers_<topic>.md`
- paper registry export, e.g. `citation_registry_export.tsv`
- citation occurrence export, e.g. `citation_occurrences_export.tsv`
- overlap audit export, e.g. `citation_overlap_audit.tsv`

Exports are audit views, not authorities. They should expose support state, source type, manuscript span ↔ evidence span mapping, final-citation eligibility, and insertion blockers.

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
- `is_journal_article`
- `raw_metadata_json`

### `claims`
One row per citation-bearing claim unit. In Methods, a claim may be a method attribution unit rather than a biological, clinical, or interpretive assertion.

Minimum fields:
- `claim_id`
- `section`
- `sentence_id`
- `exact_claim_text`
- `claim_type`
- `needs_citation`
- `manuscript_text_span`
- `claim_chain_id`
- `requires_stronger_evidence`
- `consensus_query`
- `status`
- `blocking_status`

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
- `support_state`
- `source_type`
- `manuscript_text_span`
- `evidence_span`
- `cite_reason`
- `evidence_snippet`
- `caution_note`
- `selection_order`
- `is_primary`
- `consensus_url_used`
- `is_journal_article`
- `eligible_for_final_citation`
- `fulltext_needed`
- `insufficient_reason`

### `references`
One row per paper that has been assigned a manuscript reference number.

Minimum fields:
- `reference_id`
- `paper_id`
- `reference_number`
- `first_claim_id`
- `status`
- `consensus_url`
- `is_journal_article`

Required invariant:
- one `paper_id` → one `reference_number` per manuscript
- only journal-article-eligible papers should appear in the final numbered manuscript reference set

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
- `overlap_audit_status`
- `merge_justification`
- `audit_note`

## Required Claim Map (export view)

Before any manuscript-text insertion for the scoped passage, export claim maps for human inspection.

Minimum fields:
- `sentence_id` or `claim_id`
- `section`
- `exact_claim_text`
- `claim_type`
- `needs_citation`
- `manuscript_text_span`
- `claim_chain_id`
- `consensus_query`
- `selected_paper_ids`
- `support_state`
- `source_type`
- `evidence_span`
- `is_journal_article`
- `eligible_for_final_citation`
- `cite_reason`
- `evidence_snippet`
- `caution_note`
- `blocking_reason`
- `source_log_path`
- `status`

For Methods maps, the export should make method-attribution citations visually distinguishable from evidence-support citations by showing `claim_type`, `support_state`, and `cite_reason`.

## Cite Reason

`cite_reason` states why a paper supports the exact claim or why it should be cited for a method/resource actually used.

Example:
- `Supports the statement that native nanopore direct RNA sequencing preserves transcript structure and RNA modification information in the same assay.`
- `Method attribution: cites the original PyDESeq2 paper for the differential-expression package used in the analysis.`
- `Database attribution: cites the UniProt knowledgebase paper for the protein annotation resource used in the analysis.`

## Evidence Snippet

`evidence_snippet` is a concise note from the source actually used for support review. It should indicate whether support is abstract-level or full-text-level and be paired with `evidence_span` and `source_type`.

Examples:
- `Abstract-supported: review describes native RNA sequencing as preserving RNA modifications and poly(A) information while avoiding reverse transcription.`
- `Full-text-supported: Results section reports recurrent incomplete 5' coverage in direct RNA sequencing datasets.`

## Recommended Saved Artifacts

Recommended pattern:
- one SQLite state file per manuscript, e.g. `sources/citation_state.sqlite`
- one search log per query/topic, e.g. `papers_<topic>.md`
- one exported claim map per section/task, e.g. `citation_map_<section>.md`
- one exported registry / occurrence view when needed
- stable consensus paper URLs stored without tracking suffixes, e.g. `https://consensus.app/papers/details/<paper-id>/`

### Example search log

```markdown
# Consensus search log: topic

## Query
`focused claim query`

## Selected papers
### Paper 1
- Title:
- Consensus link:
- Why selected:
- Scope cautions:
```

### Example claim map export

```markdown
# Citation map: Section

| sentence_id | exact_claim_text | support_state | source_type | evidence_span | eligible_for_final_citation | status |
|---|---|---|---|---|---|---|
| intro_01 | Native RNA sequencing preserves transcript structure and RNA modification information in the same assay. | abstract_supported | consensus_abstract | "preserving RNA modifications and poly(A) information" | true | mapped |
```

## Cite Insertion Rules

Only after the scoped claim map is complete and all scoped blockers are resolved:
1. insert citations at sentence or tightly coupled claim level
2. distribute citations naturally across the paragraph
3. do **not** partially insert citations into the scoped passage
4. do **not** attach one large citation block to the paragraph end unless the paragraph is truly one unified claim
5. use stronger evidence for stronger claims
6. use cautious phrasing when support is indirect, broader than the manuscript context, or review-based rather than directly experimental
7. assign reference numbers only from the manuscript database
8. if the same source is reused for multiple mapped claims, reuse the same citation number
9. assign a new citation number only when a genuinely new paper enters the manuscript source set
10. preserve existing citation numbers whenever the mapped source set for a claim has not changed
11. if the mapped source set changes only in ordering, keep the existing citation numbers; renumber only when source membership actually changes
12. block insertion when any citation-bearing claim in scope remains unmapped, has unresolved `insufficient_no_fulltext`, still needs stronger support, or lacks resolved final-citation eligibility
13. require full-text review for claims that need stronger-than-abstract support; if that review is unavailable, request the relevant passage, PDF, screenshot, or copied text from the user before proceeding
14. allow only journal-article-eligible sources into the final inserted manuscript citation set
15. after insertion, audit adjacent citation overlap
16. default to splitting adjacent citations across distinct claims rather than merging one shared cluster
17. merge or share adjacent citations only when the sentences are part of the same claim chain and the same mapped support rows directly justify both sentences

## Anti-Patterns

Do **not**:
- search one broad topic for an entire paragraph and scatter a few references at the end
- treat abstract-only support as equivalent to full-text support for strong or highly specific claims
- lose provenance by omitting query, support notes, or manuscript span ↔ evidence span ↔ source type mapping
- create section-local paper identities or assign a new reference number to an already-known paper
- cite software pages, GitHub repositories, or general websites in the final manuscript reference set
- mark a Methods tool, database, algorithm, benchmark, or protocol as `needs_citation = false` merely because it is an attribution citation rather than a conclusion-support citation
- demand biological-conclusion evidence for a plain Methods attribution citation; reserve stronger evidence requirements for performance, superiority, benchmarking, or error-reduction claims
- proceed with manuscript-text insertion for a scoped passage before all citation-bearing claims in scope are mapped and blocker-free
- merge adjacent citations by convenience when the underlying claims are distinct
- treat markdown exports as the authoritative citation state

## Validation

Before finalizing references, confirm:
- every in-text citation traces back to a mapped claim
- every mapped claim has a cite reason and explicit support state
- every cited claim records manuscript text span ↔ evidence span ↔ source type
- every mapped paper has core metadata captured
- each manuscript uses exactly one SQLite citation state file
- each paper has at most one reference number within that manuscript database
- repeated use of one paper across sections appears as repeated claim support / occurrence, not duplicated references
- stable consensus paper links are stored without tracking query suffixes such as `?utm_source=claude_code`
- only journal-article-eligible sources appear in the final numbered manuscript citation set
- Methods tools, databases, algorithms, benchmarks, and protocols actually used in the manuscript have `needs_citation = true` when a journal-article citation exists
- Methods attribution citations are labeled with method-specific `claim_type`, `support_state`, and `cite_reason`
- no manuscript-text citation insertion started for the scoped passage before all citation-bearing claims in scope were mapped and blocker-free
- unresolved `insufficient_no_fulltext` or stronger-evidence needs block insertion until stronger support is found, the claim is weakened, or the user provides full text
- numbering is assigned only after the scoped claim map is complete and blocker-free
- adjacent citation overlap has been audited after insertion, with split-over-merge applied unless the sentences belong to the same claim chain
- unsupported claims are rephrased or removed

## Operational Notes

When executing this skill in practice:
- check git state before and after editing the skill or related citation artifacts when the containing directory is a git repo
- create or update the manuscript SQLite state before editing in-text citations
- treat the database as the only authority for `paper_id` and `reference_number`
- regenerate markdown exports after meaningful state changes so humans can inspect the mapping
- if an older markdown-only workflow already exists, migrate identities into SQLite first and then continue citation work from the database-backed state
- if a paper is rediscovered with slightly different metadata, reconcile identity at the `papers` layer rather than creating a new reference assignment

## Relationship to Other Skills

This skill depends on `consensus` MCP for retrieval and support review.

Use `claude-scientific-writer:scientific-writing` alongside this skill when supported claims need to be written into polished manuscript prose.

Use `results-to-introduction-discussion` when the manuscript has Results but still needs Introduction/Discussion expansion, section planning, and results-first writing orchestration.

Use **citation-management** when metadata are incomplete or references need formal validation.
