# Stage 11: Adjacent-Overlap Audit

Input: manuscript after insertion.

Actions:
- parse final body citation blocks in order
- expand ranges into concrete numbers
- compare every adjacent citation block
- flag sliding overlap such as `[1,2] [2,3] [3,4]`
- justify identical adjacent blocks only when the same `claim_chain_id` or evidence basis applies
- save audit results, for example `citation_overlap_audit.tsv`, and update occurrence audit fields

PASS only if there are zero unresolved adjacent sliding-overlap issues and every identical shared block has justification.

FAIL if overlap was visually skimmed, unsaved, or unresolved.
