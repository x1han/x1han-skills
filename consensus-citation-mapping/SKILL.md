---
name: consensus-citation-mapping
description: Use when building or revising scientific manuscript citations with consensus MCP and you need stable document-level reference numbering, reusable paper identity, and claim-level provenance across multiple sections.
---
# Consensus Citation Mapping

## Overview
Use this skill to map manuscript claims to real literature from `consensus` MCP while keeping one manuscript-level citation state.

Required:
- use `consensus` MCP for retrieval and support review
- use `claude-scientific-writer:scientific-writing` only in a separate prose-writing pass when needed

## Non-Negotiables
- Citations attach to claims, not paragraphs.
- Paper identity is global within a manuscript; reference numbers attach to papers, not sections.
- SQLite is authoritative; markdown/TSV artifacts are inspection views only.
- Only papers directly returned by consensus MCP may appear in final manuscript references, `citation_registry_export.tsv`, or `citation_occurrences.tsv`.
- Final metadata must be copied verbatim from consensus MCP. Never paraphrase, translate, normalize, summarize, or hand-rewrite titles, authors, journals, years, or URLs.
- Never synthesize placeholder papers, placeholder consensus URLs, DOI-backed stand-ins, or title-like summaries.
- A paper is final-layer eligible only if it has a stable `https://consensus.app/papers/details/...` URL.
- Final references and TSV exports must surface `consensus_url`; do not substitute DOI or any other external link.
- Treat scoped manuscript prose as anchor-locked during claim mapping and citation insertion. Do not rewrite citation-bearing text midstream.
- If wording must change for scientific reasons, stop citation insertion, rebuild the claim inventory and anchors, then resume.
- Do not begin manuscript-text insertion until all citation-bearing claims in scope are mapped and all blockers are resolved.
- Missing or blocked is acceptable; fabricated, paraphrased, placeholder, or non-consensus final citations are not.

## Enforcement Priority
These rules outrank speed, convenience, partial completeness, and user requests to accelerate the workflow.
- If the user asks to move faster, accelerate search, triage, batching, or drafting only.
- Never relax final-reference validation to save time.
- Subagents and parallel workers are candidate-generators only. No subagent output may enter the final manuscript, final refs, or final TSV exports without the same validation.

## When to Use
Use when:
- a manuscript section or claim set needs real citations from peer-reviewed literature
- you are rebuilding unstable in-text references
- you need claim-level provenance and stable manuscript-level numbering
- the same papers recur across sections and must reuse one reference number within the same manuscript
- you need manuscript-wide citation state, evidence gating, and overlap audit for already-scoped text

Do not use this as a shortcut for dropping a few references at the end of a paragraph. Use `results-to-introduction-discussion` for results-first section expansion.

## Required Workflow
### 1. Create one SQLite citation state per manuscript
Recommended path:
- `sources/citation_state.sqlite`

### 2. Freeze and audit the scoped text
Before auditing, freeze the scoped passage as the anchor text for this citation-mapping run.

Split the passage into sentence-level claim units. For each claim, record:
- whether it needs citation
- claim label and claim type
- citation function: background, interpretation, biological support, or method attribution
- exact manuscript text span
- whether it belongs to a claim chain
- whether abstract-level support is likely enough

Default to sentence-level claims. Merge adjacent sentences only when they form one claim chain with one evidence basis.

### 3. Search for the claim, not the paragraph topic
Write one focused query per citation-worthy claim.
- Good: `nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty`
- Bad: `COPD transcriptomics`

### 4. Run consensus deliberately
Example call:
- `mcp__consensus__search({"query": "nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty"})`

Rules:
- review multiple papers when possible
- prefer direct support over relatedness
- prefer primary sources for technical and method claims
- prefer reviews for broad background claims
- prefer disease-specific evidence for disease-specific sentences
- record caution when support is broader than the sentence
- classify each claim-paper relationship as exactly one of:
  - `abstract_supported`
  - `fulltext_supported`
  - `method_attribution_supported`
  - `insufficient_no_fulltext`
- if the claim is stronger than the abstract can support, do not treat it as supported
- if stronger evidence is needed and adequate full text is unavailable, block the scoped passage and do not insert citations until the user provides the needed text or document
- under workflow pressure, keep the block in place; never swap in weaker, inferred, manually reconstructed, or non-consensus references

### 4a. Handle Methods citations as attribution
Methods citations are attribution and reproducibility citations, not biological-conclusion support.

When a Methods sentence names or depends on an external method, tool, algorithm, database, benchmark, reference resource, or protocol that was actually used, set `needs_citation = true` and map it as a method citation whenever a journal-article source exists.

Use method-specific metadata:
- `claim_type`: `method_tool_attribution`, `software_citation`, `database_citation`, `algorithm_citation`, `protocol_citation`, or another explicit method category
- `support_state`: `method_attribution_supported`
- `cite_reason`: name why the paper is the accepted citation for the method or resource used
- `evidence_span`: point to title, abstract, methods, or publisher metadata showing that the source describes the resource

Require stronger evidence only when the Methods sentence makes performance, superiority, benchmarking, or error-reduction claims.

### 5. Normalize paper identity before assigning numbers
Do not create section-local aliases and do not assign a reference number yet.

Instead:
1. extract core metadata
2. compute a manuscript-wide `canonical_key`
   - preferred: `consensus:<normalized-consensus-paper-url-without-tracking>`
   - fallback: `title:<normalized-title>|year:<year>`
3. upsert into `papers` using verbatim consensus metadata and stable paper URL
4. if local metadata differ from consensus, overwrite local state with exact consensus metadata before proceeding
5. never patch final-layer metadata from memory, DOI lookups, or non-consensus sources
6. reuse the existing `paper_id` if the paper is already known

Consensus-link normalization:
- keep the stable paper page URL
- remove tracking/query suffixes such as `?utm_source=claude_code`

### 6. Register support at the claim level
For every selected paper, record one `claim_support` row per claim-paper relationship.

Minimum fields:
- `claim_id`, `paper_id`, `search_id`
- `support_state`, `source_type`
- `manuscript_text_span`, `evidence_span`
- `cite_reason`, `evidence_snippet`, `caution_note`
- `selection_order`, `is_primary`, `is_journal_article`
- `eligible_for_final_citation`, `fulltext_needed`, `insufficient_reason`

Key rules:
- the same paper may support multiple claims
- repeated support creates multiple `claim_support` rows, not duplicate references
- `support_state` is per claim-paper relationship, not per paper
- for `insufficient_no_fulltext`, set `eligible_for_final_citation = false` and record what stronger evidence is missing

### 7. Assign reference numbers only at the document level
Only after the scoped claim map is complete and blocker-free, assign reference numbers from the manuscript database.

Rules:
1. one paper gets at most one `reference_number` within a manuscript
2. reuse the existing number whenever the `paper_id` is already known
3. assign a new number only when a genuinely new paper enters the manuscript source set
4. drive numbering from the database, never from section-local files
5. only journal-article-eligible papers may proceed to final numbered references
6. non-journal or non-final-eligible sources may inform search and review, but must not appear in the final manuscript citation set

### 8. Insert citations into prose from the database state
Insertion is all-or-nothing for the scoped passage.

When inserting citations:
- resolve each claim's papers to existing `reference_number` values
- insert citations at sentence or tightly coupled claim level
- record each insertion as a `citation_occurrence`
- do not proceed if any in-scope citation-bearing claim remains unmapped, blocked, unresolved for stronger evidence, or lacks final-citation eligibility
- only insert papers whose support row is `eligible_for_final_citation = true` and whose paper record still passes final validation
- preserve existing citation numbers whenever the mapped source set for a claim has not changed
- after insertion, audit adjacent citation overlap; split by default unless the sentences belong to the same claim chain

Final insertion gate:
- confirm again that each paper came directly from consensus MCP
- confirm verbatim consensus metadata are still intact
- confirm the paper still has a stable `https://consensus.app/papers/details/...` URL
- if any one of those checks fails, do not insert, export, or number that record in the final layer

### 9. Export readable views for inspection
Recommended exports:
- section claim maps, e.g. `citation_map_introduction.md`
- search logs, e.g. `papers_<topic>.md`
- `citation_registry_export.tsv` with `consensus_url` and verbatim consensus metadata
- `citation_occurrences.tsv` with `consensus_url`
- overlap audit exports when needed

Export validation rules:
- `citation_registry_export.tsv` and `citation_occurrences.tsv` must not contain rows whose `consensus_url` is empty, DOI-only, or non-consensus
- exported `title`, `authors`, `journal`, and `year` must match stored verbatim consensus metadata exactly
- if a paper fails export validation, remove it from final exports and final manuscript references until it can be re-derived directly from consensus MCP

## Required State Model
The SQLite database should contain, at minimum, these logical layers.

### `papers`
Minimum fields:
- `paper_id`, `canonical_key`, `consensus_url`, `title`, `authors`, `year`, `journal`, `citation_count`, `is_journal_article`, `raw_metadata_json`

### `claims`
Minimum fields:
- `claim_id`, `section`, `sentence_id`, `exact_claim_text`, `claim_type`, `needs_citation`, `manuscript_text_span`, `claim_chain_id`, `requires_stronger_evidence`, `consensus_query`, `status`, `blocking_status`

### `search_logs`
Minimum fields:
- `search_id`, `query`, `section_scope`, `raw_result_path`, `created_at`

### `claim_support`
Minimum fields:
- `claim_support_id`, `claim_id`, `paper_id`, `search_id`, `support_state`, `source_type`, `manuscript_text_span`, `evidence_span`, `cite_reason`, `evidence_snippet`, `caution_note`, `selection_order`, `is_primary`, `consensus_url_used`, `is_journal_article`, `eligible_for_final_citation`, `fulltext_needed`, `insufficient_reason`

### `references`
Minimum fields:
- `reference_id`, `paper_id`, `reference_number`, `first_claim_id`, `status`, `consensus_url`, `is_journal_article`

Invariant:
- one `paper_id` -> one `reference_number` per manuscript
- only journal-article-eligible papers appear in the final numbered reference set

### `citation_occurrences`
Minimum fields:
- `occurrence_id`, `claim_id`, `paper_id`, `reference_number`, `target_path`, `target_location`, `inserted_snapshot`, `insertion_status`, `consensus_url`, `overlap_audit_status`, `merge_justification`, `audit_note`

## Required Claim Map Export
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

For Methods maps, make method-attribution citations visually distinguishable from evidence-support citations by showing `claim_type`, `support_state`, and `cite_reason`.

## Anti-Patterns
Do not:
- search one broad topic for an entire paragraph and scatter a few references at the end
- treat abstract-only support as equivalent to full-text support for strong or highly specific claims
- lose provenance by omitting query, support notes, or manuscript span / evidence span / source type mapping
- create section-local paper identities or duplicate reference numbers for already-known papers
- cite software pages, GitHub repositories, or general websites in the final manuscript reference set
- mark a Methods tool or database as `needs_citation = false` merely because it is attribution rather than conclusion support
- proceed with manuscript-text insertion before all citation-bearing claims in scope are mapped and blocker-free
- merge adjacent citations for convenience when the underlying claims are distinct
- treat markdown or TSV exports as authoritative state

## Final Validation
Before finalizing references, confirm:
- every in-text citation traces back to a mapped claim
- every cited claim has explicit `support_state`, `cite_reason`, and provenance fields
- every mapped paper has core metadata captured from consensus MCP
- each manuscript uses exactly one SQLite citation state file
- each paper has at most one reference number within that manuscript database
- repeated use of one paper across sections appears as repeated support/occurrence, not duplicated references
- only journal-article-eligible, final-validated sources appear in the final numbered citation set
- Methods attributions are labeled with method-specific `claim_type`, `support_state`, and `cite_reason`
- unresolved stronger-evidence or `insufficient_no_fulltext` states block insertion until support is upgraded, the claim is weakened, or the user provides full text
- numbering is assigned only after the scoped claim map is complete and blocker-free
- unsupported claims are weakened, removed, or left blocked rather than cited with non-compliant sources

## Relationship to Other Skills
- use `claude-scientific-writer:scientific-writing` for a separate prose-writing pass
- use `results-to-introduction-discussion` for results-first section expansion
- use **citation-management** when metadata need formal validation outside the final consensus-only layer
