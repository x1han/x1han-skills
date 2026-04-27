# Prompt Schema

## Purpose

This file defines the shared internal schema used to compose final prompts.

All category prompts should be built on top of this slot order so the output stays stable and predictable.

## Shared Slot Order

1. `task`
2. `subject`
3. `scene`
4. `composition`
5. `style`
6. `lighting-material-color`
7. `text-layout`
8. `quality-controls`
9. `constraints`

## Slot Definitions

### `task`

What kind of image artifact is being created.

Examples:

- brand poster
- UI mockup
- editorial portrait
- product hero shot
- technical infographic
- character sheet

### `subject`

The main person, object, interface, scene anchor, or character identity.

This should be explicit and concrete.

### `scene`

Where the subject exists and what environment surrounds it.

Include location, setting, background, or contextual framing as needed.

### `composition`

Describe:

- framing
- view distance
- subject placement
- camera angle
- layout hierarchy
- foreground/background structure

### `style`

Describe the visual language:

- realism level
- illustration family
- editorial feel
- commercial polish
- brand or era cues when generalized

### `lighting-material-color`

Describe:

- light direction and softness
- materials and surfaces
- texture behavior
- palette and mood

### `text-layout`

Use only when the image needs visible text.

Describe:

- exact wording
- language
- hierarchy
- placement
- typographic feel

Do not leave visible text vague when the user needs legible wording.

### `quality-controls`

Use concise quality cues such as:

- crisp visual hierarchy
- polished commercial finish
- coherent styling
- clean edges
- readable text placement
- balanced composition

### `constraints`

Describe:

- aspect ratio
- must-keep details
- must-avoid elements
- continuity requirements
- language requirements

## Prompt Writing Rules

The final prompt should:

- stay in English
- be concrete rather than fluffy
- avoid adjective piles
- express style through visual evidence
- include exact text when needed
- express composition spatially
- express materials and lighting physically

## Strong vs Weak Style

### Weak

`Make it premium, futuristic, very cool, very high-end, cinematic and beautiful.`

### Strong

`A premium skincare campaign poster with a centered glass bottle, restrained luxury styling, soft directional studio light, clean white background, polished translucent materials, subtle silver accents, minimal composition, crisp typographic hierarchy.`

## Output Format

### Chinese-speaking users

```md
## 需求摘要
- 类型：
- 主体：
- 场景：
- 风格：
- 构图：
- 文字需求：
- 比例 / 格式：
- 特殊要求：

## Final Prompt
[English prompt]
```

### English-speaking users

```md
## Summary
- Type:
- Subject:
- Scene:
- Style:
- Composition:
- Text requirements:
- Format / aspect ratio:
- Special constraints:

## Final Prompt
[English prompt]
```

Then ask whether to generate the image now.
