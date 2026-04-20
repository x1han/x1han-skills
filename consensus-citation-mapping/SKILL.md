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
- Do not begin manuscript-text insertion until all citation-bearing claims in scope are mapped, all required full-text review is finished, all blockers are resolved, and the SQL state passes a complete final audit with no missing required fields.
- Missing or blocked is acceptable; fabricated, paraphrased, placeholder, or non-consensus final citations are not.

## Enforcement Priority
These rules outrank speed, convenience, partial completeness, and user requests to accelerate the workflow.
- If the user asks to move faster, accelerate search, triage, batching, or drafting only.
- Never relax final-reference validation to save time.
- Subagents and parallel workers are candidate-generators only. No subagent output may enter the final manuscript, final refs, or final TSV exports without the same validation.
- If the SQL audit finds any missing, null, inconsistent, unsorted, or unresolved required citation state, refuse the next step explicitly. Do this even if the user asks to continue anyway.
- Manuscript insertion is approval-gated. Even after a clean audit and clean TSV exports, stop and ask for approval before modifying manuscript prose.
- This workflow is fail-closed: if completion of a gate cannot be positively demonstrated from saved state, treat that gate as failed.
- Silence is not success. Missing proof, missing files, missing rows, or ambiguous state must be treated as blockers.
- No agent, subagent, or human instruction may reinterpret a failed gate as "close enough", "temporary", "can fix later", or "good enough to proceed".
- Do not describe the workflow as complete, synced, finalized, or ready for insertion unless every gate below has passed explicitly.

## When to Use
Use when:
- a manuscript section or claim set needs real citations from peer-reviewed literature
- you are rebuilding unstable in-text references
- you need claim-level provenance and stable manuscript-level numbering
- the same papers recur across sections and must reuse one reference number within the same manuscript
- you need manuscript-wide citation state, evidence gating, and overlap audit for already-scoped text

Do not use this as a shortcut for dropping a few references at the end of a paragraph. Use `results-to-introduction-discussion` for results-first section expansion.

## Required Workflow
Each stage below is a hard gate. Do not enter a later stage early. Do not merge stages for convenience. Do not compensate for a failed earlier stage by adding caution text later.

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
- Good: `specific method limitation or biological claim phrased with the exact mechanism, population, or outcome being cited`
- Bad: `broad field keyword for the whole paragraph`

### 4. Run consensus deliberately
Example call:
- `mcp__consensus__search({"query": "exact claim wording or a tightly scoped evidence query"})`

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

### 6a. Finish the search-and-support pass before numbering
Before assigning any reference numbers, confirm that every in-scope citation-bearing claim has completed the retrieval pass.

Required conditions:
- every `needs_citation = true` claim has at least one completed consensus search attempt saved in `search_logs`
- every such claim is in exactly one final state: `mapped`, `blocked`, or `removed_from_scope`
- any claim that requires full text has completed that review and is no longer waiting on unread full text
- no claim remains in a provisional, partially searched, or "good enough for now" state

Do not assign numbers, export final TSVs, or insert manuscript citations while any citation-bearing claim is still being searched or awaiting full-text review.

Hard gate for Stage 6a:
- PASS only if every in-scope citation-bearing claim has a completed search trail, final claim status, and final support disposition in SQLite.
- FAIL if even one claim is unsearched, partially searched, awaiting full text, provisionally mapped, or missing provenance.
- On FAIL, stop. Do not renumber, export, insert, summarize readiness, or imply that the manuscript is nearly ready.

### 7. Run a mandatory SQL completeness audit before numbering
Before assigning reference numbers, audit the SQLite state for completeness and consistency.

Required checks:
1. all citation-bearing claims have final search/support state
2. all final-eligible support rows point to a real `papers` row
3. all final-eligible papers have non-empty verbatim consensus metadata: `consensus_url`, `title`, `authors`, `year`, `journal`
4. `consensus_url` is a stable `https://consensus.app/papers/details/...` URL everywhere it is required
5. no orphan rows exist across `claims`, `claim_support`, `papers`, `refs`, and `citation_occurrences`
6. no duplicate or conflicting reference assignments exist
7. any existing `refs` rows already carry complete final-layer fields, including `consensus_url`

If any audit check fails:
- stop immediately
- refuse numbering, TSV export, and manuscript insertion
- report the blocking missing fields or inconsistencies explicitly
- do not continue even if the user asks to push ahead before the SQL state is repaired

Mandatory audit output:
- save or print a concrete pass/fail audit result
- list every failed invariant explicitly
- distinguish `passed`, `failed`, and `not checked`; never collapse `not checked` into `passed`

Hard gate for Stage 7:
- PASS only if every required audit check is positively verified
- FAIL on any null, orphan, mismatch, duplicate assignment, stale export dependency, missing consensus metadata, or unchecked invariant
- On FAIL, refuse the next action explicitly and remain in repair mode until the audit passes cleanly

### 8. Assign reference numbers only at the document level
Only after the scoped claim map is complete, full-text review is finished, and the SQL audit is clean, assign reference numbers from the manuscript database.

Rules:
1. one paper gets at most one `reference_number` within a manuscript
2. reuse the existing number whenever the `paper_id` is already known
3. assign a new number only when a genuinely new paper enters the manuscript source set
4. drive numbering from the database, never from section-local files
5. only journal-article-eligible papers may proceed to final numbered references
6. non-journal or non-final-eligible sources may inform search and review, but must not appear in the final manuscript citation set
7. sort numbered references by first manuscript appearance at the claim level so final reference order matches manuscript insertion order
8. after numbering, verify that every `citation_occurrence.reference_number` agrees with `refs.reference_number` for the same `paper_id`

Hard gate for Stage 8:
- PASS only if numbering order is derived from first manuscript appearance and verified against the current audited claim order
- FAIL if numbering comes from section-local order, historical numbering drift, manual preference, or any source other than the audited manuscript claim order
- On FAIL, discard the numbering result and rerun numbering from the audited state

### 9. Export the two final TSV views before manuscript insertion
Before any manuscript insertion, export and verify both:
- `citation_registry_export.tsv`
- `citation_occurrences.tsv`

These exports are mandatory pre-insertion deliverables, not optional reporting artifacts.

Export requirements:
- both TSVs must be regenerated from the audited SQL state after final numbering
- both TSVs must carry `consensus_url`
- `citation_registry_export.tsv` must reflect the final numbered registry in manuscript order
- `citation_occurrences.tsv` must reflect the final claim-to-paper insertion order in manuscript order
- exported metadata must remain verbatim consensus metadata

If either TSV is missing, stale, unsorted, or fails validation, refuse manuscript insertion until it is corrected.

Hard gate for Stage 9:
- PASS only if both TSVs exist, are freshly regenerated from the current audited SQL state, and validate against that same state
- FAIL if either TSV is stale, hand-edited, partially regenerated, missing required columns, or inconsistent with SQL
- The TSVs are not optional previews; they are mandatory control artifacts for the insertion gate

### 10. Ask approval, then insert citations into prose from the database state
Insertion is all-or-nothing for the scoped passage and requires explicit user approval after the clean audit and TSV export step.

When inserting citations:
- resolve each claim's papers to existing `reference_number` values
- insert citations at sentence or tightly coupled claim level
- record each insertion as a `citation_occurrence`
- do not proceed if any in-scope citation-bearing claim remains unmapped, blocked, unresolved for stronger evidence, or lacks final-citation eligibility
- only insert papers whose support row is `eligible_for_final_citation = true` and whose paper record still passes final validation
- preserve existing citation numbers whenever the mapped source set for a claim has not changed
- after insertion, audit adjacent citation overlap; split by default unless the sentences belong to the same claim chain

Final insertion gate:
- confirm the user has explicitly approved manuscript insertion after reviewing or being offered the clean TSV/SQL state
- confirm again that each paper came directly from consensus MCP
- confirm verbatim consensus metadata are still intact
- confirm the paper still has a stable `https://consensus.app/papers/details/...` URL
- confirm `refs` numbering order still matches manuscript insertion order
- if any one of those checks fails, do not insert, export, or number that record in the final layer

Hard gate for Stage 10:
- PASS only if approval is explicit and all prior gates passed in the same current state
- FAIL if approval is implied, inferred, old, ambiguous, or given before the current clean audit and TSV export
- FAIL if any prior gate was repaired after approval; approval must then be requested again
- On FAIL, do not touch manuscript text

### 11. Export readable views for inspection
Recommended exports:
- section claim maps, e.g. `citation_map_<section>.md`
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
- `consensus_url` must be non-null for every final numbered reference
- final `reference_number` order must match first manuscript appearance order

### `citation_occurrences`
Minimum fields:
- `occurrence_id`, `claim_id`, `paper_id`, `reference_number`, `target_path`, `target_location`, `inserted_snapshot`, `insertion_status`, `consensus_url`, `overlap_audit_status`, `merge_justification`, `audit_note`

Invariant:
- every `citation_occurrences.reference_number` must match the `refs.reference_number` for the same `paper_id`
- final occurrences must sort in the same order used to assign manuscript citation numbering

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
- proceed because "most" claims are done
- proceed because only metadata are missing
- proceed because only `refs` or only TSVs are incomplete
- proceed because insertion can be fixed later
- let one agent repair state while another agent inserts citations against an older snapshot
- use manual judgment to waive a failed invariant that is machine-checkable
- tell the user the work is effectively complete when any gate still fails

## Final Validation
Before finalizing references, confirm:
- every citation-bearing claim has completed search and support review; none remain partially searched
- every in-text citation traces back to a mapped claim
- every cited claim has explicit `support_state`, `cite_reason`, and provenance fields
- every mapped paper has core metadata captured from consensus MCP
- every final-eligible paper and every final `refs` row has complete non-null final-layer metadata, including `consensus_url`
- each manuscript uses exactly one SQLite citation state file
- each paper has at most one reference number within that manuscript database
- repeated use of one paper across sections appears as repeated support/occurrence, not duplicated references
- only journal-article-eligible, final-validated sources appear in the final numbered citation set
- reference numbering order matches manuscript insertion order
- `citation_registry_export.tsv` and `citation_occurrences.tsv` have been regenerated from the audited SQL state and validated before any manuscript insertion
- manuscript insertion occurred only after explicit user approval
- Methods attributions are labeled with method-specific `claim_type`, `support_state`, and `cite_reason`
- unresolved stronger-evidence or `insufficient_no_fulltext` states block insertion until support is upgraded, the claim is weakened, or the user provides full text
- numbering is assigned only after the scoped claim map is complete, full-text review is done, and the SQL audit is clean
- unsupported claims are weakened, removed, or left blocked rather than cited with non-compliant sources
- no stage was entered on a provisional basis
- every gate has explicit evidence of passing, not just absence of visible failure
- all agent and subagent outputs were revalidated at the final gate before they touched the manuscript

## Required Refusal Behavior
When a gate fails:
- say explicitly that the workflow cannot proceed
- identify the failed gate by stage number
- name the blocking missing fields, files, rows, or invariants
- limit work to diagnosis, repair, regeneration, and re-audit
- do not offer manuscript insertion as the next immediate action

When a gate passes:
- say which stage passed
- say what artifact or audit result proved it
- move only to the next stage, not multiple stages ahead at once

## Relationship to Other Skills
- use `claude-scientific-writer:scientific-writing` for a separate prose-writing pass
- use `results-to-introduction-discussion` for results-first section expansion
- use **citation-management** when metadata need formal validation outside the final consensus-only layer
