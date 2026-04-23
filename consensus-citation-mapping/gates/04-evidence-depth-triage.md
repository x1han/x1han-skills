# Stage 4: Evidence-Depth Triage

Input: one claim and its Consensus-returned candidate papers.

Classify each candidate before it can enter `claim_support`:

- `abstract_sufficient`: abstract visibly supports the exact claim without stronger inference
- `method_metadata_sufficient`: title, abstract, or publisher metadata identifies a method, tool, database, protocol, benchmark, or resource actually used
- `fulltext_required`: claim needs methods, results, details, quantitative evidence, mechanism, or comparison beyond the abstract
- `not_supporting`: candidate is only topically related or too weak

Rules:
- `abstract_sufficient` may become `support_state = abstract_supported` only when the claim does not exceed abstract evidence.
- `method_metadata_sufficient` may become `support_state = method_attribution_supported` only for attribution and reproducibility citations.
- `fulltext_required` must set `fulltext_needed = true`, `eligible_for_final_citation = false`, and block the claim until full text is reviewed or the claim is weakened or removed.
- `not_supporting` stays in candidate and search logs only.
- Performance, superiority, benchmark, error-reduction, mechanistic, causal, cohort-specific, gene-list-specific, cell-type-specific, threshold-specific, or analysis-detail claims require full text unless the abstract directly states the exact support.

PASS only if every selected candidate has an explicit triage decision and rationale.

FAIL if relatedness is treated as support, abstract support is assumed, or full-text need is deferred to a later audit.
