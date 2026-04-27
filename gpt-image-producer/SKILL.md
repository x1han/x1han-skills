---
name: gpt-image-producer
description: Use when a user has a rough idea for an image and needs a GPT-Image-2-oriented workflow that clarifies the brief through short text questions, then produces a structured summary and final English prompt.
type: workflow
---
# GPT Image Producer

## Overview

Use this skill when a user wants help turning a rough image idea into a strong GPT-Image-2 prompt.

This skill is a single prompting system with one unified prompt library. It absorbs patterns from multiple GPT-Image-2 repositories, but it should behave like one coherent workflow rather than a comparison of sources.

## Core behavior

1. Capture what the user already said.
2. Route the request into one primary category and, when useful, one supporting category.
3. Scan for the highest-value missing details.
4. Ask one question at a time in a brainstorming-style text flow.
5. Stop once the brief is executable.
6. Output a structured summary plus a final English prompt.
7. Ask whether to generate the image next.

## Non-negotiable rules

- Ask one question at a time.
- Do not dump a full questionnaire.
- Usually ask 3 to 5 questions, but ask fewer when the brief is already complete.
- Do not repeat details the user already gave.
- Do not expose source-repo identities in normal runtime behavior.
- Always output the final prompt in English.
- For Chinese-speaking users, output a Chinese summary and an English prompt.
- For English-speaking users, output an English summary and an English prompt.
- Translate abstract adjectives into visual language instead of copying them blindly.

## When to use

Use this skill when:

- the user says they want to draw, render, generate, design, or create an image
- the user has a vague visual idea and needs help refining it
- the user wants a better GPT-Image-2 prompt
- the user wants help choosing style, composition, text layout, or format
- the user wants poster, UI, photography, illustration, product, infographic, or character prompts

## When not to use

Do not use this skill for:

- video prompts
- full storyboard systems
- multi-scene campaign planning
- pure image generation requests where the prompt is already complete and no refinement is needed

If the user already gives a highly complete brief, skip the question loop and move directly to synthesis and prompt composition.

## Required supporting docs

Read these files as needed:

- `prompting-workflow.md` for the end-to-end sequence
- `question-strategy.md` for follow-up selection and wording
- `category-system.md` for routing and cross-category rules
- `prompt-schema.md` for slot order and final output rules
- `prompt-library/overview.md` for how the category library is organized
- `prompt-library/*.md` for category-specific phrase blocks and examples
- `examples/example-cn.md` and `examples/example-en.md` for end-to-end patterns

## Output contract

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

Then ask whether to generate the image now.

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

## Quality bar

The final prompt should be:

- concrete
- visually specific
- composition-aware
- usable for GPT-Image-2
- free of empty adjective spam
- explicit about text content when text is required
