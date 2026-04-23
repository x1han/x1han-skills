# Stage 12: Final Human-Review TSV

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

PASS only if the TSV is regenerated from current SQLite after Stage 11, has exactly one row per final occurrence, has no missing required cells, and every row preserves Consensus metadata and URL.

FAIL if stale, hand-edited, missing joins, missing rationale, missing evidence-depth decision, or using DOI or non-consensus URLs.
