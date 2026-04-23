# Stage 3: Register Consensus Candidates

Input: Consensus MCP returned papers.

Optional alternate input:
- reusable `candidate_papers` and `papers` rows from a fresh Stage 0 handoff

Actions:
- save returned papers as candidates, not support
- upsert `papers` with verbatim Consensus metadata
- compute `canonical_key`, preferably `consensus:<stable-url>`
- remove tracking or query suffixes from Consensus URLs only
- if valid Stage 0 candidate registration already exists, verify and reuse it instead of re-registering the same rows

PASS only if candidate papers retain raw Consensus provenance and stable `consensus_url` when available.

FAIL if a candidate is invented, DOI-derived, manually summarized, missing provenance, or not returned by Consensus MCP.
