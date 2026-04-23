# Stage 2: Query The Claim

Input: anchored citation-worthy claims.

Optional alternate input:
- reusable `search_logs` from a fresh Stage 0 handoff

Actions:
- write one focused query per claim or claim chain
- search the exact claim, mechanism, method, population, outcome, resource, or limitation
- save every Consensus MCP search result to `sources/` and `search_logs`
- if valid Stage 0 search cache already exists, verify and reuse it instead of repeating the same search work

PASS only if every `needs_citation = true` claim has a saved Consensus MCP search trail.

FAIL if searches are broad paragraph topics, unsaved, non-consensus, or incomplete.
