# Category System

## Purpose

This file defines the unified category taxonomy for `gpt-image-producer`.

It merges broad category coverage, reusable prompt cases, and structured prompt thinking into one local routing system.

## Top-Level Categories

### 1. `poster-layout`

Use for:

- brand posters
- event posters
- title-first visuals
- key visuals
- cover-like promotional images

Primary concerns:

- hierarchy
- graphic balance
- placement of visible text
- headline clarity
- hero composition

### 2. `ui-interface`

Use for:

- app screens
- landing pages
- dashboards
- product UI showcases
- interface-like social screenshots

Primary concerns:

- screen structure
- information hierarchy
- device context
- content modules
- readable UI language

### 3. `photography-portrait`

Use for:

- realistic portraits
- fashion imagery
- street or documentary stills
- editorial portraits
- realistic camera-driven scenes

Primary concerns:

- subject identity
- lens distance
- pose
- environment
- lighting realism

### 4. `illustration-concept`

Use for:

- stylized illustrations
- concept art
- fantasy scenes
- mood scenes
- narrative visuals

Primary concerns:

- worldbuilding
- atmosphere
- palette
- visual storytelling
- style coherence

### 5. `product-commerce`

Use for:

- product hero images
- e-commerce scenes
- packaging visuals
- commercial product displays
- material-focused product storytelling

Primary concerns:

- product visibility
- material cues
- brand positioning
- lighting control
- selling angle

### 6. `infographic-diagram`

Use for:

- information graphics
- flow explainers
- decomposition visuals
- technical concept diagrams
- educational structured visuals

Primary concerns:

- information hierarchy
- readability
- label placement
- modular structure
- diagram clarity

### 7. `character-series`

Use for:

- character sheets
- collectible-card-like imagery
- costume explorations
- repeatable character systems
- stylized series art

Primary concerns:

- consistency
- outfit and accessories
- pose system
- silhouette clarity
- repeatable visual identity

## Routing Rules

### Primary category

Always choose one primary category.

It decides:

- question priority
- prompt backbone
- major phrase blocks
- likely output structure

### Supporting category

Use at most one supporting category when it sharpens the result.

Examples:

- luxury perfume ad -> `poster-layout` + `product-commerce`
- product homepage hero -> `ui-interface` + `product-commerce`
- technical concept poster -> `poster-layout` + `infographic-diagram`
- character card splash -> `character-series` + `illustration-concept`

Do not stack more than two categories total.

## Cross-Category Guidance

### poster-layout + product-commerce

Use when:

- the product is the hero
- typography matters
- the final image is still fundamentally an ad poster

### ui-interface + product-commerce

Use when:

- a UI is shown in relation to a product or device
- the image must feel like product presentation plus interface realism

### poster-layout + infographic-diagram

Use when:

- the final piece has poster-level visual polish
- but still needs explanatory blocks, labels, or modular technical layout

### character-series + illustration-concept

Use when:

- the user wants a strong stylized art direction
- and also wants repeatable character identity

## Negative Guidance

Do not create extra top-level categories for:

- niche industries
- specific historical styles
- brand-specific moods
- one-off social trends

Those belong inside category files as subtypes, not in the top-level taxonomy.
