---
name: consensus-citation-mapping
description: Use when building or revising scientific manuscript citations with consensus MCP and claim-level provenance, stable document-level numbering, reusable paper identity, or evidence-depth gates across manuscript sections.
---
# Consensus Citation Mapping

## Core Principle
A Consensus MCP returned paper is only a candidate. It becomes claim support only after evidence-depth triage confirms that the visible evidence is sufficient for the exact manuscript claim, or after required full-text review is completed.

Use this skill for citation mapping, citation repair, reference renumbering, claim-to-paper provenance, and final citation audit in scientific manuscripts.

## Hard Invariants
These rules outrank speed, batching, subagent output, and user requests to accelerate.

- Citations attach to exact claims, not paragraph topics.
- Manuscript prose is anchor-locked during citation mapping and insertion. Do not rewrite citation-bearing text. If wording changes, stop and rebuild claims/anchors.
- SQLite is authoritative. Markdown and TSV files are inspection/export views only.
- Only papers directly returned by Consensus MCP may enter final references, final TSVs, or manuscript citations.
- Consensus-returned metadata must be copied verbatim: `title`, `authors`, `year`, `journal`, and `consensus_url`. Do not summarize, normalize, translate, infer, or patch from DOI/web/memory.
- Final papers require a stable `https://consensus.app/papers/details/...` URL. DOI or external URLs cannot replace `consensus_url`.
- A returned paper is not support until Stage 4 evidence-depth triage passes.
- If a claim exceeds abstract-level support, unread full text blocks final eligibility.
- Missing, blocked, or removed claims are acceptable. Fabricated, inferred, placeholder, non-consensus, or under-evidenced final citations are not.
- If any gate cannot be positively proven from saved state, treat it as failed.
- No numbering, TSV export, insertion, completion claim, or delivery claim may bypass a failed gate.

## Required State Model
Use one manuscript-level SQLite file, normally `sources/citation_state.sqlite`.

Minimum logical tables and fields:

- `claims`: `claim_id`, `section`, `sentence_id`, `exact_claim_text`, `claim_type`, `needs_citation`, `manuscript_text_span`, `claim_chain_id`, `status`, `blocking_status`
- `search_logs`: `search_id`, `claim_id`, `query`, `raw_result_path`, `created_at`, `status`
- `candidate_papers`: `candidate_id`, `claim_id`, `search_id`, `paper_id`, `triage_decision`, `triage_reason`, `fulltext_needed`, `eligible_for_support`
- `papers`: `paper_id`, `canonical_key`, `consensus_url`, `title`, `authors`, `year`, `journal`, `citation_count`, `is_journal_article`, `raw_metadata_json`
- `claim_support`: `claim_support_id`, `claim_id`, `paper_id`, `search_id`, `support_state`, `source_type`, `evidence_depth_decision`, `manuscript_text_span`, `evidence_span`, `cite_reason`, `evidence_snippet`, `caution_note`, `selection_order`, `is_primary`, `eligible_for_final_citation`, `fulltext_needed`, `insufficient_reason`
- `refs`: `reference_id`, `paper_id`, `reference_number`, `first_claim_id`, `status`, `consensus_url`, `is_journal_article`
- `citation_occurrences`: `occurrence_id`, `claim_id`, `paper_id`, `reference_number`, `target_path`, `target_location`, `inserted_snapshot`, `insertion_status`, `consensus_url`, `overlap_audit_status`, `merge_justification`, `audit_note`

State invariants:

- one paper gets at most one `reference_number` per manuscript
- repeated use of one paper creates repeated support/occurrence rows, not duplicate references
- `support_state` and `evidence_depth_decision` are per claim-paper relationship, not per paper
- final occurrences must match `refs.reference_number` for the same `paper_id`
- final reference order must follow first manuscript appearance order

## Gate Machine
Each stage is a hard gate. Do not enter a later stage early. Do not merge stages for convenience.

### Stage 1: Scope And Anchor Claims
Input: frozen manuscript passage.

Actions:
- split into sentence-level claims unless adjacent sentences form one claim chain
- record exact manuscript text spans
- mark `needs_citation`
- assign `claim_type`: background, biological_support, interpretation, method_tool_attribution, software_citation, database_citation, algorithm_citation, protocol_citation, or other explicit type

PASS only if every scoped claim has stable anchor text and citation need/status fields.

FAIL if prose is still changing, anchors are missing, or claims are paragraph-level only.

### Stage 2: Query The Claim
Input: anchored citation-worthy claims.

Actions:
- write one focused query per claim or claim chain
- search the exact claim, mechanism, method, population, outcome, resource, or limitation
- save every Consensus MCP search result to `sources/` and `search_logs`

PASS only if every `needs_citation = true` claim has a saved Consensus MCP search trail.

FAIL if searches are broad paragraph topics, unsaved, non-consensus, or incomplete.

### Stage 3: Register Consensus Candidates
Input: Consensus MCP returned papers.

Actions:
- save returned papers as candidates, not support
- upsert `papers` with verbatim Consensus metadata
- compute `canonical_key`, preferably `consensus:<stable-url>`
- remove tracking/query suffixes from Consensus URLs only; do not alter metadata

PASS only if candidate papers retain raw Consensus provenance and stable `consensus_url` when available.

FAIL if a candidate is invented, DOI-derived, manually summarized, missing provenance, or not returned by Consensus MCP.

### Stage 4: Evidence-Depth Triage
Input: one claim and its Consensus-returned candidate papers.

Actions:
Classify each candidate before it can enter `claim_support`:

- `abstract_sufficient`: abstract visibly supports the exact claim without stronger inference
- `method_metadata_sufficient`: title/abstract/publisher metadata identifies a method, tool, database, protocol, benchmark, or resource actually used
- `fulltext_required`: claim needs methods/results/details/quantitative evidence/mechanism/comparison beyond the abstract
- `not_supporting`: candidate is only topically related or too weak

Rules:
- `abstract_sufficient` may become `support_state = abstract_supported` only when the claim does not exceed abstract evidence.
- `method_metadata_sufficient` may become `support_state = method_attribution_supported` only for attribution/reproducibility citations.
- `fulltext_required` must set `fulltext_needed = true`, `eligible_for_final_citation = false`, and block the claim until full text is reviewed or the claim is weakened/removed.
- `not_supporting` stays in candidate/search logs only; it cannot enter final `claim_support`.
- Performance, superiority, benchmark, error-reduction, mechanistic, causal, cohort-specific, gene-list-specific, cell-type-specific, threshold-specific, or analysis-detail claims require full text unless the abstract directly states the exact support.

PASS only if every selected candidate has an explicit triage decision and rationale.

FAIL if relatedness is treated as support, abstract support is assumed, or full-text need is deferred to a later audit.

### Stage 5: Register Claim Support
Input: candidates that passed Stage 4.

Actions:
- create `claim_support` only for candidates with `abstract_sufficient`, `method_metadata_sufficient`, or completed full-text support
- record `support_state`, `source_type`, `evidence_depth_decision`, `evidence_span`, `cite_reason`, `evidence_snippet`, `caution_note`, `fulltext_needed`, `eligible_for_final_citation`
- set `support_state = fulltext_supported` only after full text was actually read and the evidence span is recorded
- set `support_state = insufficient_no_fulltext` for unresolved full-text requirements

PASS only if every `claim_support` row has complete provenance and final eligibility is justified by evidence depth.

FAIL if a support row lacks rationale, uses non-consensus evidence for final eligibility, or marks unread full text as eligible.

### Stage 6: Resolve Claim Status Before Numbering
Input: all in-scope citation-bearing claims.

Actions:
- each claim must be exactly one of `mapped`, `blocked`, or `removed_from_scope`
- mapped claims need at least one final-eligible support row
- blocked claims need explicit blocker reason
- unresolved `fulltext_required` keeps the claim blocked

PASS only if no claim is unsearched, partially searched, provisionally mapped, or awaiting unread full text.

FAIL blocks numbering, TSV export, insertion, and completion language.

### Stage 7: SQL Completeness Audit
Input: current SQLite state.

Required checks:
- all citation-bearing claims have final search/support status
- all final-eligible support rows point to real `papers`
- final-eligible papers have non-empty verbatim `consensus_url`, `title`, `authors`, `year`, `journal`
- all final URLs are stable `https://consensus.app/papers/details/...`
- no orphan rows exist across `claims`, `search_logs`, `candidate_papers`, `claim_support`, `papers`, `refs`, and `citation_occurrences`
- no duplicate or conflicting reference assignments exist
- no `fulltext_needed = true` row is final-eligible
- every machine-checkable invariant is marked passed or failed, never silently skipped

PASS only if every check is positively verified and saved/printed as an audit artifact.

FAIL on any null, orphan, mismatch, stale dependency, missing Consensus metadata, unchecked invariant, or unresolved full-text need.

### Stage 8: Number References
Input: clean Stage 7 audit.

Actions:
- assign numbers at manuscript level from first claim appearance
- reuse existing paper numbers
- number only final-eligible journal-article sources
- verify `refs.reference_number` against paper IDs and claim order

PASS only if numbering is derived from audited manuscript claim order.

FAIL if numbering is section-local, historical, manually preferred, or inconsistent with `refs`.

### Stage 9: Export Pre-Insertion TSVs
Input: numbered audited SQLite state.

Required files:
- `citation_registry_export.tsv`
- `citation_occurrences.tsv`

Rules:
- regenerate from current SQLite, not by hand
- include `consensus_url`
- metadata must match verbatim Consensus metadata
- registry order must match final reference order
- occurrence order must match manuscript insertion order

PASS only if both TSVs validate against the same current SQL state.

FAIL if either export is stale, hand-edited, missing columns, missing URLs, unsorted, or inconsistent with SQL.

### Stage 10: Approval-Gated Insertion
Input: clean Stage 9 exports.

Actions:
- ask the user for explicit approval before touching manuscript text
- after approval, insert citations from database state only
- insert at sentence/claim level using final reference numbers
- record each insertion as `citation_occurrences`

PASS only if approval was explicit and all prior gates passed in the same current state.

FAIL if approval is old, implied, given before the current clean audit/exports, or any prior gate changed after approval.

### Stage 11: Adjacent-Overlap Audit
Input: manuscript after insertion.

Actions:
- parse final body citation blocks in order
- expand ranges into concrete numbers
- compare every adjacent citation block
- flag sliding overlap such as `[1,2] [2,3] [3,4]`
- justify identical adjacent blocks only when same `claim_chain_id` or same evidence basis applies
- save audit results, e.g. `citation_overlap_audit.tsv`, and update occurrence audit fields

PASS only if there are zero unresolved adjacent sliding-overlap issues and every identical shared block has justification.

FAIL if overlap was visually skimmed, unsaved, or unresolved.

### Stage 12: Final Human-Review TSV
Input: Stage 11-passed state.

Required file:
- `citation_final_human_review.tsv`

One row per final paper-to-claim occurrence. Required columns:
- `occurrence_id`, `section`, `sentence_id`, `claim_id`, `claim_text`, `citation_block`
- `reference_number`, `paper_id`, `title`, `authors`, `year`, `journal`, `consensus_url`
- `support_state`, `source_type`, `evidence_depth_decision`, `evidence_span`, `cite_reason`, `evidence_snippet`, `caution_note`
- `fulltext_needed`, `eligible_for_final_citation`, `insertion_status`, `overlap_audit_status`, `merge_justification`

Required joins:
- `citation_occurrences -> claims`
- `citation_occurrences -> refs`
- `citation_occurrences -> papers`
- `citation_occurrences -> claim_support` by `claim_id` and `paper_id`

PASS only if the TSV is regenerated from current SQLite after Stage 11, has exactly one row per final occurrence, has no missing required cells, and every row preserves Consensus metadata/URL.

FAIL if stale, hand-edited, missing joins, missing rationale, missing evidence-depth decision, or using DOI/non-consensus URLs.

## Method Citations
Methods citations are attribution and reproducibility citations, not biological conclusion support.

Use method attribution when the manuscript actually used a named external method, tool, algorithm, database, reference resource, benchmark, or protocol and a journal-article citation exists.

Method attribution may rely on title, abstract, or publisher metadata only when that visible evidence identifies the cited resource. If the Methods sentence claims performance, superiority, benchmarking, error reduction, or specific behavior, run Stage 4 as a scientific evidence claim and require full text when needed.

Required method fields:
- `claim_type`: method/resource-specific category
- `support_state`: `method_attribution_supported`
- `evidence_depth_decision`: `method_metadata_sufficient`
- `cite_reason`: why this is the accepted citation for the used method/resource
- `evidence_span`: visible metadata/title/abstract/full-text span identifying the resource

## Claim Map Export
Before manuscript insertion, export a claim map for human inspection.

Minimum fields:
- `claim_id`, `section`, `sentence_id`, `exact_claim_text`, `claim_type`, `needs_citation`, `manuscript_text_span`, `claim_chain_id`
- `consensus_query`, `selected_paper_ids`, `support_state`, `source_type`, `evidence_depth_decision`, `evidence_span`
- `is_journal_article`, `eligible_for_final_citation`, `fulltext_needed`, `cite_reason`, `evidence_snippet`, `caution_note`, `blocking_reason`, `source_log_path`, `status`

## Failure Behavior
When any gate fails:

- say the workflow cannot proceed
- identify the failed stage
- name the exact blocking rows, fields, files, or invariants
- limit work to diagnosis, repair, regeneration, and re-audit
- do not offer numbering, insertion, finalization, or completion as the next immediate action

When a gate passes:

- say which stage passed
- name the saved artifact or audit result proving it
- move only to the next stage

Subagents are candidate generators only. Their output must pass the same gates before it can alter SQLite final support, refs, TSVs, or manuscript text.

## Anti-Patterns
Do not:

- cite paragraph topics instead of exact claims
- treat Consensus search result rank as support
- treat abstract-only support as full-text support
- defer full-text need detection until final review
- enter `claim_support` before evidence-depth triage
- mark `fulltext_needed = true` and `eligible_for_final_citation = true` on the same row
- use invented title-like summaries or manually reconstructed metadata
- replace Consensus URLs with DOI links
- create section-local reference numbers
- proceed because most claims are done
- repair state in one agent while another inserts citations from an older snapshot
- call the workflow complete before Stage 12 passes

## Relationship To Other Skills
- Use `scientific-writing` for separate prose drafting or polishing passes, not during anchor-locked citation insertion.
- Use `results-to-introduction-discussion` for results-first section expansion before citation mapping.
- Use `citation-management` only for auxiliary metadata checks; final citation-layer metadata remains Consensus-only.
