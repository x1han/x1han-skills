---
name: game-architecture-rules
description: Use when designing, reviewing, or restructuring a game project repository across client, web, backend, shared contracts, and gameplay systems, especially when current code, docs, and target architecture are misaligned.
---

# Game Architecture Rules

## Overview
Use this skill to keep game-project architecture grounded in runtime truth while moving toward a scalable long-term structure. Prefer clear boundaries, server authority, data-driven rules, and shared contracts over convenience shortcuts.

## When to Use
- Designing or reviewing a game repo structure
- Restructuring mixed client/web/server projects
- Splitting prototype code into long-term architecture
- Aligning code with SLG/MMO-style authority, config, and map constraints
- Reconciling partial code with more ambitious design docs

Do not use this for small single-file tweaks.

## Core Rules

### 1. Current truth before target vision
- Treat executable code and manifests as current truth.
- Treat docs/specs as intent unless matching code exists.
- Separate **current state** from **target architecture** explicitly.

### 2. Layer by responsibility
Use clear boundaries:
- Presentation/UI
- Application/service orchestration
- Domain/gameplay rules
- Infrastructure/data access/runtime adapters

Do not let UI own gameplay rules, and do not let repositories own business decisions.

### 3. Server authority for game outcomes
For persistent multiplayer or economy-sensitive systems:
- Client/web = display, input, prediction
- Server = validation, simulation, final results
- Shared = contracts, enums, schemas, error vocabulary

Never move economy, gacha odds, battle resolution, or trusted timers into client-authoritative code.

### 4. Data-driven gameplay
Put tunable gameplay rules in config/schema-driven data, not hardcoded logic:
- economy values
- gacha tables
- map parameters
- progression limits
- build/training times

Logic should consume structured config, not embed balancing constants.

### 5. Protocols and contracts first
Before spreading features across clients and server, define shared contracts for:
- request/response shapes
- push/event topics
- error codes
- enums and state values
- config schemas

Prefer one source of truth for machine vocabulary.

### 6. Game-specific boundaries matter
For strategy/SLG-style projects, keep these concerns distinct:
- world/map
- city/base/sect management
- battle/combat resolution
- troop/march/dispatch flow
- alliance/social systems
- monetization/economy
- seasonal reset logic

Do not collapse them into one giant service or component.

### 7. Large-world and async systems need dedicated architecture
If the game has huge maps, timers, seasonal resets, or long-running actions:
- use chunking/streaming boundaries
- design event/state transitions explicitly
- separate persistent progression from resettable world state
- plan reconciliation for client prediction vs server correction

### 8. Refactor by migration units
When restructuring an existing repo:
- move real code first
- preserve behavior before redesigning semantics
- split vertical slices into reusable modules
- add scaffolds only where they clarify long-term ownership
- do not fake unimplemented systems just to satisfy a directory diagram

### 9. Naming consistency
- directories: lowercase, stable, semantic
- classes/types: clear business meaning
- methods: verb-first actions
- constants/enums: centralized, explicit, no magic values
- distinguish machine terms from display terms when both exist

### 10. Observability and auditability
Critical game actions should be traceable:
- request context
- player/sect/alliance identifiers
- event logs for key gameplay actions
- enough structure to replay or audit economy-sensitive actions

## Recommended Target Shape
```text
/client-godot
/web-h5
/web-admin
/server
  /cmd
  /api
  /application
  /domain
  /infrastructure
  /repository
  /config
  /tests
/shared
  /proto
  /constants
  /errors
  /types
  /config-schema
/tools
/docs
```

## Common Mistakes
- Treating README architecture as if it already exists
- Embedding API calls directly inside UI components
- Importing raw config/data directly into every layer
- Mixing display text with machine enums
- Putting sensitive game logic on the client
- Loading entire large-world state instead of chunking it
- Creating empty architectural theater with no real migration path

## Quick Review Checklist
- What code actually runs today?
- What is only documented intent?
- Where is the authority boundary?
- Which rules belong in config instead of code?
- Which shared contracts are missing?
- Are modules split by business responsibility?
- Does the structure support scale, events, and resets?
