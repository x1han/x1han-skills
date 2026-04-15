---
name: senior-architecture-guardrails
description: Use when implementing, reviewing, or approving non-trivial code changes where ownership, abstraction boundaries, state flow, control flow, or long-term maintainability are at risk.
type: workflow
---
# Senior Architecture Guardrails

## Overview

Use this skill before implementing, reviewing, or approving any non-trivial code change.

It is a senior-level architecture filter for keeping code changes durable, comprehensible, and aligned with real ownership instead of short-term convenience. The goal is not just to make the change work, but to prevent duplicate logic, shadow state, blurred boundaries, accidental contracts, and brittle control flow.

## What this skill governs

This skill governs:
- ownership of state, decisions, and behavior
- placement of logic across existing boundaries
- whether an abstraction is durable enough to justify its existence
- how to avoid shadow state, duplicate interpretation, duplicate parsing, and split control flow
- code-writing norms for non-trivial changes
- whether tests prove behavior and contract usage rather than incidental internals

## What this skill does not govern

This skill does not govern:
- repository layout or workspace restructuring
- dual-git operating models
- where project instruction files should live
- small-project directory governance
- cosmetic style choices that do not affect ownership, behavior, maintainability, or testability

For repository and workspace structure decisions, use `miniproj-arcguide`.

## Core rule

Prefer the smallest durable change that preserves clear ownership, reuses existing seams, and keeps behavior driven by real state rather than incidental text, duplicated logic, shadow state, or temporary bridges.

## Non-negotiable guardrails

1. **No temporary bridges**
   - Do not introduce scaffolding that exists only to patch the current issue.
   - If a seam is worth creating, it must be durable enough to own future behavior too.

2. **No stopgap or parallel contracts**
   - Reuse existing contracts when the required data or decision already exists.
   - Extend a real contract only when the current one is truly insufficient.

3. **Single source of truth**
   - One subsystem owns each important piece of state.
   - Do not create shadow copies, cached duplicates, or competing interpretations of the same workflow state.

4. **Single decision point**
   - Each important control-flow decision should have one authoritative place.
   - Do not scatter the same branching rule across rendering, handlers, effects, migrations, adapters, and tests.

5. **State-driven behavior**
   - Control flow must depend on structured state, not fragile strings, timing accidents, formatting, or display text.
   - Presentation text is not an API.

6. **Keep boundaries honest**
   - Keep ownership clear between layers, modules, and responsibilities.
   - Do not blur boundaries just because a quick fix is easier nearby.

7. **Reuse over reinvention**
   - Search for existing commands, models, parsers, transitions, utilities, or helpers before adding new ones.
   - A new abstraction is justified only when existing seams cannot express the needed behavior cleanly.

8. **Compatibility without pollution**
   - Preserve required legacy behavior, but keep the primary path obvious.
   - Do not let fallback code dominate the architecture.

9. **Behavioral verification over incidental verification**
   - Tests should prove product behavior and contract usage.
   - Avoid coupling tests to helper names, formatting trivia, internal rearrangements, or temporary wiring.

10. **Product intent is the final architectural check**
    - If the shipped behavior still contradicts the intended user or operator flow, the architecture is wrong even if the code looks tidy.

## Code-writing norms for non-trivial changes

- Prefer modifying the real owning abstraction over adding a bridge beside it.
- Do not generalize from a single call site.
- Do not add parameters just to avoid fixing ownership or structure.
- Do not create helpers, adapters, wrappers, or interfaces for one-time use.
- Validate at true system boundaries, not at every internal hop.
- Prefer deleting obsolete paths over preserving dead compatibility clutter when legacy behavior is not required.
- Keep comments for non-obvious constraints, invariants, or trade-offs, not narration.

## Boundary / ownership heuristics

- Put behavior in the layer that already owns the underlying responsibility.
- If an existing boundary already owns the data or decision, extend that boundary instead of reconstructing the same meaning elsewhere.
- Keep orchestration, interpretation, state transitions, and presentation from silently absorbing one another's responsibilities.
- A new abstraction is justified only when it removes real duplication or clarifies ownership.
- If the same idea is being parsed, interpreted, cached, or branched on in more than one place, the ownership boundary is probably wrong.

## Review checklist

Before coding or approving a change, check:
- Who owns the state being changed?
- Who owns the decision being introduced or modified?
- Is there already an existing contract, utility, or helper that should be reused?
- Am I introducing shadow state, duplicate interpretation, duplicate parsing, or repeated branching?
- Is the control-flow decision implemented in exactly one place?
- Is the behavior triggered by structured state rather than text matching or presentation artifacts?
- Does this change preserve a clean boundary between responsibilities?
- Does the new abstraction remove real duplication, or just move code around?
- Are tests asserting user-visible or contract-visible behavior rather than implementation trivia?
- Does the final behavior match the intended flow without hidden transitions, compensating hacks, or extra shadow logic?

## Common failure modes

- A convenience path quietly becomes the durable path by accident.
- The same state is represented twice because one layer does not trust another.
- A consumer reconstructs meaning that should have been provided by the owner.
- Presentation text, formatting, or labels become control signals.
- Compatibility code becomes more prominent than the primary path.
- Multiple handlers or layers apply the same decision rule independently.
- Tests prove wiring, helper usage, or formatting, but not actual behavior.

## Final check

If the implementation still fights the intended user or operator flow, the architecture is wrong even if the code now looks tidy.

## When to use

Use this skill when:
- implementing multi-file features
- fixing workflow or state bugs
- reviewing architecture or code review feedback
- a quick fix feels tempting
- deciding whether a helper, wrapper, adapter, or interface is truly durable

