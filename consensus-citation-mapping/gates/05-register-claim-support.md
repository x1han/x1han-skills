# Stage 5: Register Claim Support

Input: candidates that passed Stage 4.

Actions:
- create `claim_support` only for candidates with `abstract_sufficient`, `method_metadata_sufficient`, or completed full-text support
- record `support_state`, `source_type`, `evidence_depth_decision`, `evidence_span`, `cite_reason`, `evidence_snippet`, `caution_note`, `fulltext_needed`, `eligible_for_final_citation`
- set `support_state = fulltext_supported` only after full text was actually read and the evidence span is recorded
- set `support_state = insufficient_no_fulltext` for unresolved full-text requirements

PASS only if every `claim_support` row has complete provenance and final eligibility is justified by evidence depth.

FAIL if a support row lacks rationale, uses non-consensus evidence for final eligibility, or marks unread full text as eligible.
