# Shared State Contract

This skill is allowed to prebuild shared manuscript state for `consensus-citation-mapping`.

## Authoritative SQLite Path

Use one manuscript-level SQLite file, normally:

- `sources/citation_state.sqlite`

The stage0 manifest must name the exact SQLite path.

## Tables This Skill May Populate

- `claims`
- `search_logs`
- `candidate_papers`
- `papers`

## Tables Reserved For Later Citation Gates

- `claim_support`
- `refs`
- `citation_occurrences`

These tables belong to `consensus-citation-mapping` final validation and insertion work.

## Required Stage0 Fields

### `claims`
- `claim_id`
- `section`
- `sentence_id`
- `exact_claim_text`
- `claim_type`
- `needs_citation`
- `manuscript_text_span`
- `claim_chain_id`
- `status`
- `blocking_status`

Allowed stage0 statuses:
- `stage0_planned`
- `stage0_drafted`
- `stage0_results_locked`

### `search_logs`
- `search_id`
- `claim_id`
- `query`
- `raw_result_path`
- `created_at`
- `status`

Allowed stage0 statuses:
- `stage0_cached`
- `stage0_review_needed`

### `candidate_papers`
- `candidate_id`
- `claim_id`
- `search_id`
- `paper_id`
- `triage_decision`
- `triage_reason`
- `fulltext_needed`
- `eligible_for_support`

Allowed stage0 decisions:
- `stage0_candidate`
- `stage0_needs_consensus_validation`
- `stage0_fulltext_possible`

### `papers`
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

## Required Stage0 Artifacts

- `artifacts/stage0/stage0_manifest.json`
- `artifacts/stage0/narrative_modules.tsv`
- `artifacts/stage0/section_claim_map.tsv`
- `artifacts/stage0/literature_harvest.tsv`
- `artifacts/stage0/handoff_bundle.json`

## Hard Rule

State created here is reusable local preparation, not final citation truth. `consensus-citation-mapping` may reuse it, but it must still re-run its own gates before any final citation claim.
