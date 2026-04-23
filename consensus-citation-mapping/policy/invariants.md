# Hard Invariants

These rules outrank speed, batching, subagent output, and user requests to accelerate.

- Citations attach to exact claims, not paragraph topics.
- Manuscript prose is anchor-locked during citation mapping and insertion. Do not rewrite citation-bearing text. If wording changes, stop and rebuild claims and anchors.
- SQLite is authoritative. Markdown and TSV files are inspection and export views only.
- Only papers directly returned by Consensus MCP may enter final references, final TSVs, or manuscript citations.
- Consensus-returned metadata must be copied verbatim: `title`, `authors`, `year`, `journal`, and `consensus_url`.
- Do not summarize, normalize, translate, infer, or patch final metadata from DOI, web, or memory.
- Final papers require a stable `https://consensus.app/papers/details/...` URL.
- A returned paper is not support until evidence-depth triage passes.
- If a claim exceeds abstract-level support, unread full text blocks final eligibility.
- Missing, blocked, or removed claims are acceptable. Fabricated, inferred, placeholder, non-consensus, or under-evidenced final citations are not.
- If any gate cannot be positively proven from saved state, treat it as failed.
- No numbering, TSV export, insertion, completion claim, or delivery claim may bypass a failed gate.
