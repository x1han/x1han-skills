# Stage 1: Scope And Anchor Claims

Input: frozen manuscript passage.

Optional alternate input:
- fresh Stage 0 shared SQLite plus handoff artifacts from `results-to-introduction-discussion`

Actions:
- split into sentence-level claims unless adjacent sentences form one claim chain
- record exact manuscript text spans
- mark `needs_citation`
- assign `claim_type`: `background`, `biological_support`, `interpretation`, `method_tool_attribution`, `software_citation`, `database_citation`, `algorithm_citation`, `protocol_citation`, or other explicit type
- if valid Stage 0 `claims` rows already exist, verify and reuse them instead of rebuilding equivalent claim anchoring work

PASS only if every scoped claim has stable anchor text and citation need and status fields.

FAIL if prose is still changing, anchors are missing, or claims are paragraph-level only.
