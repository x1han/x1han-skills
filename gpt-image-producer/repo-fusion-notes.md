# Repo Fusion Notes

## Purpose

This file records how the three source repositories were merged into the local `gpt-image-producer` system.

This file is for maintainers. Runtime skill behavior should not mention source-repo names unless the user explicitly asks.

## Source Repositories

### `EvoLinkAI/awesome-gpt-image-2-prompts`

Primary value absorbed:

- reusable case-style prompt patterns
- creator-style example phrasing
- broad prompt examples across portraits, posters, character sheets, and UI mockups
- multilingual README packaging ideas

This source pushed the local skill toward concrete example-driven phrasing and reusable case fragments.

### `YouMind-OpenLab/awesome-gpt-image-2`

Primary value absorbed:

- broad category coverage
- gallery-style organization
- prompt discovery mindset
- strong emphasis on visible examples and scenario breadth
- multilingual prompt browsing model

This source pushed the local skill toward a broader category taxonomy and better coverage of commercial and design-oriented use cases.

### `freestylefly/awesome-gpt-image-2`

Primary value absorbed:

- prompt-as-code thinking
- structured prompt schema
- industrial-template framing
- workflow-friendliness for agent systems
- diagram, UI, poster, and information-structure heavy use cases

This source pushed the local skill toward a stable schema, slot-based prompt construction, and workflow-oriented documentation.

## Fusion Rules

### 1. One local taxonomy

All imported patterns are normalized into these local categories:

- `poster-layout`
- `ui-interface`
- `photography-portrait`
- `illustration-concept`
- `product-commerce`
- `infographic-diagram`
- `character-series`

### 2. One question strategy

The skill does not inherit raw question flows from the repositories.

Instead it combines:

- category breadth from YouMind
- concrete case cues from EvoLinkAI
- structure discipline from freestylefly

Then overlays the single-question text cadence borrowed from `superpowers:brainstorming`.

### 3. One prompt schema

The local prompt schema is the runtime source of truth.

Imported examples should be rewritten into that schema rather than pasted in raw.

### 4. Subtypes stay inside categories

Source repositories contain many subtypes. Keep those as in-category examples rather than creating more top-level taxonomy.

Examples:

- magazine-cover style poster -> inside `poster-layout`
- SaaS dashboard mockup -> inside `ui-interface`
- luxury cosmetics hero shot -> inside `product-commerce`
- RAG explainer image -> inside `infographic-diagram`

## Ingestion Guidance

When expanding this skill later:

1. add examples into the existing category files
2. preserve local naming instead of source naming
3. rewrite imported prompt fragments into the shared schema
4. document unusual overlap decisions here

## Important Constraint

The user requested maximum practical absorption of the three repositories into one local prompt library.

So future maintenance should bias toward:

- bringing useful example patterns in
- not keeping the skill too thin
- but still normalizing content into one coherent local system
