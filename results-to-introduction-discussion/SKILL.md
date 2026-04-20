---
name: results-to-introduction-discussion
description: Use when a manuscript has Results only or a results-dominant draft and you need to derive Introduction and Discussion sections from those findings before integrating literature-backed citations.
---

# Results to Introduction and Discussion

## Overview

Use this skill to expand a results-only or results-dominant manuscript into Introduction and Discussion sections without drifting into generic background or template-driven interpretation.

**Required sub-skill:** use `claude-scientific-writer:scientific-writing` for section structure, prose quality, and scientific-writing conventions.
**Required sub-skill:** use `consensus-citation-mapping` when planned claims need literature support, evidence grading, stable paper identity, or manuscript-level citation numbering.

Core principle: **Results define the story; Introduction and Discussion are derived from that story, not written independently of it.**

## When to Use

Use when:
- the manuscript already has Results but lacks Introduction, Discussion, or both
- a draft is results-heavy and needs to be expanded into a coherent paper narrative
- Discussion should be built from actual findings rather than a generic disease or method template
- Introduction should be back-derived from the study question, findings, and technical context already present in Results
- you need a disciplined cadence for planning, evidence gathering, prose drafting, and later citation insertion

Do not use this skill when:
- the task is only to map citations for already-written text
- the manuscript structure already exists and only needs citation repair
- the user only wants metadata cleanup or reference validation

## Responsibility Boundary

This skill owns:
- extracting manuscript story modules from Results
- deriving Introduction background, gap, and objective structure from Results
- deriving Discussion modules from the actual findings
- deciding section-writing cadence
- routing claim-support work to `consensus-citation-mapping`
- routing prose generation to `claude-scientific-writer:scientific-writing`

This skill does **not** own:
- SQLite citation schema design
- canonical paper identity or deduplication
- manuscript-wide reference numbering
- final citation insertion policy
- overlap-audit mechanics

Those belong to `consensus-citation-mapping`.

## Required Workflow

### 1. Read Results as the source of narrative truth

Extract the paper's real story from the existing Results section.

Identify:
- principal findings
- biological modules
- method or technology findings
- uncertainties, limitations, or scope boundaries
- the study question implied by the results

If the Results do not support a coherent study narrative, stop and ask the user for more manuscript context before drafting Introduction or Discussion.

### 2. Build the Introduction backward from Results

Plan the Introduction around what the Results make necessary.

Derive:
- disease or domain importance
- prior biological or technical background needed to understand the findings
- the unresolved gap the manuscript addresses
- the study objective that leads naturally into the observed Results

Do not draft full prose yet. First produce a section outline or claim plan.

### 3. Build the Discussion from result modules, not templates

Organize the Discussion around the actual findings.

Recommended arc:
1. overall significance of the Results
2. major biological or mechanistic modules
3. method or technology significance
4. limitations and uncertainty
5. implications and future directions

Do not import generic background paragraphs that are not anchored to the paper's actual findings.

### 4. Route evidence-sensitive claims to citation mapping

Before finalizing prose for Introduction or Discussion, identify which planned claims need external literature support.

At the point where evidence routing begins, immediately call `consensus-citation-mapping` to initialize or reopen the manuscript's SQLite citation state. Reuse that manuscript-level citation state for later Introduction and Discussion literature work rather than repeating searches or rebuilding paper identity locally.

Send those claims to `consensus-citation-mapping`.
Do not restate or reimplement that skill's evidence-state, numbering, insertion, or audit rules here.

### 5. Draft prose after planning and evidence routing are stable enough

Use `claude-scientific-writer:scientific-writing` to turn the planned section structure into polished prose.

Writing cadence:
- outline first
- evidence routing second
- prose third
- citation handling last

If a Discussion claim may depend on unresolved external support, avoid locking in strong interpretive wording before `consensus-citation-mapping` has handled that claim.

### 6. Hand final citation work back to citation mapping

Once Introduction and Discussion prose is drafted, use `consensus-citation-mapping` for all literature-backed citation handling.

Do not restate that skill's internal rules here.

## Deliverables

A successful run of this skill should produce:
- an Introduction outline or claim plan derived from Results
- a Discussion outline or module map derived from Results
- polished Introduction and/or Discussion prose written with `scientific-writing`
- claim-support work routed through `consensus-citation-mapping`
- a manuscript that stays aligned with the actual Results rather than generic filler

## Anti-Patterns

Do **not**:
- write a generic Introduction before understanding what the Results actually require
- build the Discussion from disease boilerplate unrelated to the findings
- treat Results as one section and narrative framing as an independent writing task
- write strong mechanistic or causal Discussion language before checking support needs
- manually improvise citation placement instead of routing evidence-sensitive claims through `consensus-citation-mapping`

## Verification

Before considering the section expansion complete, confirm:
- the Introduction clearly leads into the study actually reported in Results
- the Discussion is organized around actual findings, not template prose
- section outlines were created before polished prose
- evidence-sensitive claims were routed through `consensus-citation-mapping`
- prose generation followed `claude-scientific-writer:scientific-writing`
- citation-state, numbering, insertion, and overlap handling were left to `consensus-citation-mapping`, not improvised locally
