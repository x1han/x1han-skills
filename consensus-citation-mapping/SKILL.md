---
name: consensus-citation-mapping
description: Use when building or revising scientific manuscript citations with consensus MCP for manuscript sections, paragraphs, or claim clusters that need real literature support.
---

# Consensus Citation Mapping

## Overview

Use this skill when you need to support scientific manuscript prose with real literature using the `consensus` MCP. This skill extends **scientific-writing** and borrows validation discipline from **citation-management**.

Core principle: **citations attach to claims, not paragraphs.**

If you cite first and analyze later, numbering drifts, support becomes vague, and later reordering becomes unstable.

## When to Use

Use when:
- a manuscript section needs real citations from peer-reviewed literature
- a user asks you to use consensus MCP for a paragraph or section
- you are rebuilding unstable in-text references
- you need a claim-to-citation map before exporting to Zotero, BibTeX, Word, or another reference system

Do not use this as a shortcut for dumping 2-5 references at the end of a paragraph.

## Required Workflow

### 1. Audit the text sentence by sentence

Before searching, split the target passage into sentence-level claim units.

For each sentence, decide:
- does it need citation?
- what type of claim is it?
  - background
  - method support
  - benchmark/tool support
  - disease biology
  - interpretation
  - mechanistic context
  - limitation/future direction
- is it one standalone claim, or tightly coupled to the next sentence?

Default rule: work at sentence level. Merge adjacent sentences only when they express one clearly unified claim supported by the same source.

### 2. Search for the claim, not the paragraph topic

Write one focused query per citation-worthy claim.

Examples:
- Good: `nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty`
- Good: `COPD oxidative stress epithelial injury endoplasmic reticulum stress review`
- Bad: `COPD transcriptomics`
- Bad: `papers for this paragraph`

### 3. Run consensus deliberately

Example tool call shape:
- `mcp__consensus__search({"query": "nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty"})`

Rules:
- review multiple returned papers when possible
- prefer direct support over merely related papers
- prefer primary sources for technical/method claims when available
- prefer reviews for broad background claims when appropriate
- prefer disease-specific evidence for disease-specific sentences
- if support is broader than the sentence, record that caution explicitly

### 4. Capture both metadata and support logic

For every selected paper, record:
- title
- authors
- year
- journal
- abstract text when available, otherwise a clearly labeled metadata-grounded summary
- paper link
- citation count
- study type / quality / evidence level when available
- consensus-level aggregation context when relevant

Also record:
- exact manuscript claim supported
- exact consensus query used
- why this paper was selected
- evidence snippet or support summary
- caution note if support is indirect, broader, or weaker than ideal

## Required Claim Map

Before inserting numbered citations into prose, create a manuscript claim-to-citation map.

Minimum fields:
- `sentence_id` or `claim_id`
- `section`
- `exact_claim_text`
- `claim_type`
- `needs_citation`
- `consensus_query`
- `selected_paper_ids`
- `cite_reason`
- `evidence_snippet`
- `caution_note`
- `source_log_path`
- `status`

### Cite reason

`cite_reason` explains why the paper is appropriate for this exact sentence.

Examples:
- `Supports the statement that native nanopore direct RNA sequencing preserves transcript structure and RNA modification information in the same assay.`
- `Provides review-backed support that 5' truncation and incomplete full-length recovery are known limitations of native RNA sequencing.`
- `Supports the claim that oxidative stress and ER-stress programs are central to COPD pathology.`

### Evidence snippet

`evidence_snippet` is a concise support note grounded in the returned metadata, abstract, or summary.

Examples:
- `Review describes native RNA sequencing as preserving RNA modifications and poly(A) information while avoiding reverse transcription.`
- `Paper reports recurrent incomplete 5' coverage in direct RNA sequencing datasets.`

## Recommended Saved Artifacts

This skill is general, so it does not require one fixed local path. But it does require readable local provenance.

Recommended pattern:
- one search log per query/topic, e.g. `papers_<topic>.md`
- one claim map per section/task, e.g. `citation_map_<section>.md`

### Example search log

```markdown
# Consensus search log: nanopore DRS truncation

## Query
`nanopore direct RNA sequencing 5 prime truncation transcript boundary uncertainty`

## Selected papers
### Paper 1
- Title:
- Authors:
- Year:
- Journal:
- Link:
- Citation count:
- Study type / quality:
- Abstract summary:
- Why selected:
- Scope cautions:
```

### Example claim map

```markdown
# Citation map: Introduction

| sentence_id | exact_claim_text | claim_type | query | selected_paper_ids | cite_reason | evidence_snippet | caution_note | source_log_path | status |
|---|---|---|---|---|---|---|---|---|---|
| intro_01 | Native RNA sequencing preserves transcript structure and RNA modification information in the same assay. | technology background | nanopore native RNA sequencing RNA modifications transcript structure | p1;p2 | Supports combined structural and epitranscriptomic capability claim. | Review and primary study both describe direct profiling of native RNA molecules with retained modification information. | Prefer primary source if wording is strong. | papers_direct_rna.md | mapped |
```

## Cite Insertion Rules

After the claim map exists:
1. insert citations at sentence or tightly coupled claim level
2. distribute citations naturally across the paragraph
3. do **not** attach one large citation block to the paragraph end unless the paragraph is truly one unified claim
4. use stronger evidence for stronger claims
5. use cautious phrasing when support is indirect, broader than the manuscript context, or review-based rather than directly experimental
6. assign numbered citations only after the claim map is stable
7. if the same source is reused for multiple mapped claims, reuse the same citation number rather than assigning a new one
8. assign a new citation number only when a genuinely new source enters the stable mapped source set for the current document
9. preserve existing citation numbers whenever the mapped source set for a claim has not changed
10. if the mapped source set changes only in ordering, keep the existing citation numbers; renumber only when source membership actually changes

## Anti-Patterns

Do **not**:
- search one broad topic for an entire paragraph and scatter a few references at the end
- reuse one review to support unrelated biological, technical, and interpretive claims without documenting why
- select papers only because they are highly cited if they do not support the exact sentence
- keep a strong claim when the best paper only weakly supports it
- assign citation numbers before the claim map is finished
- lose provenance by storing only titles without query, reason, and support notes

## Validation

Before finalizing references, confirm:
- every in-text citation traces back to a mapped claim
- every mapped claim has a cite reason
- every mapped paper has core metadata captured
- missing DOI / volume / pages are enriched if needed
- numbering is assigned only after the claim map is stable
- unsupported claims are rephrased or removed

## Relationship to Other Skills

This skill extends **scientific-writing**:
- research before writing
- integrate citations naturally into prose
- keep citation density appropriate to the section
- verify citations against original sources or reliable metadata

Use **citation-management** when metadata are incomplete or references need formal validation.
