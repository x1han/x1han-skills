# Required State Model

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
- repeated use of one paper creates repeated support and occurrence rows, not duplicate references
- `support_state` and `evidence_depth_decision` are per claim-paper relationship, not per paper
- final occurrences must match `refs.reference_number` for the same `paper_id`
- final reference order must follow first manuscript appearance order

## Optional Stage0 Compatibility

When `results-to-introduction-discussion` is used as an optional Stage 0, this SQLite may already contain reusable pre-citation rows before citation mapping begins.

Accepted preparatory statuses include:
- `claims.status`: `stage0_planned`, `stage0_drafted`, `stage0_results_locked`
- `search_logs.status`: `stage0_cached`, `stage0_review_needed`
- `candidate_papers.triage_decision`: `stage0_candidate`, `stage0_needs_consensus_validation`, `stage0_fulltext_possible`

These preparatory values are not final citation outcomes. They must be promoted, replaced, or blocked by this skill's own gates before final citation work continues.
