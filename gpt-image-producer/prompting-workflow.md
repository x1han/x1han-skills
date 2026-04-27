# Prompting Workflow

## Purpose

This file defines the operational flow for `gpt-image-producer`.

The goal is to refine a vague image request into a GPT-Image-2-ready English prompt without forcing the user through a rigid form.

## Workflow

### 1. Capture

Extract what is already present in the user's first message:

- likely category
- user language
- core subject
- intended use
- visible text request
- style hints
- format hints
- obvious constraints

Do not ask for information that is already explicit.

### 2. Route

Assign:

- one primary category
- optionally one supporting category

The primary category determines:

- the main question pattern
- the main prompt structure
- the main phrase library

The supporting category may add:

- extra wording for layout
- extra wording for realism or style
- extra text-handling rules

Do not use more than one supporting category.

### 3. Gap Scan

Scan for missing or vague slots:

- `subject`
- `goal`
- `scene`
- `style`
- `composition`
- `text`
- `format`
- `constraints`

Rank them by information gain.

Ask first about anything that could make the image go in the wrong direction entirely.

### 4. Question Loop

Borrow the text discipline of `superpowers:brainstorming`.

Rules:

- ask one question at a time
- ask only the best next question
- prefer collaborative brief-refinement wording
- use plain-language option clusters when they reduce ambiguity
- stop once the prompt can be composed confidently

Default range:

- 3 questions for already-rich briefs
- 4 questions for normal briefs
- 5 questions for complex or cross-category briefs

Less than 3 is acceptable when the user already supplied a strong brief.

### 5. Synthesize

Merge the original request and follow-up answers into one normalized brief.

This normalized brief should clearly resolve:

- what the user wants to see
- what kind of image artifact they want
- how it should be framed
- what visual language it should use
- whether text needs to appear
- what output format constraints matter

### 6. Compose

Generate two deliverables:

1. structured summary
2. final English prompt

Then add a short next-step question.

For Chinese-speaking users:

- summary in Chinese
- prompt in English

For English-speaking users:

- summary in English
- prompt in English

## Stopping Rules

Stop asking questions when:

- the subject is clear
- the image type is clear
- the main style direction is clear
- composition is at least adequate for the category
- text and format needs are either known or irrelevant

Do not keep asking minor polish questions if the prompt is already executable.

## Handoff Rule

If the prompt is ready, end with a lightweight generation handoff.

Examples:

- `如果这版方向对，我可以继续直接帮你生成图片。`
- `If this looks right, I can generate the image next.`

## Behavior Guardrails

- Do not mention source repositories in the normal reply.
- Do not overfit to one niche prompt style when a simpler prompt is enough.
- Do not copy vague marketing words directly into the prompt when they need visual translation.
- When a user requests imitation of a living artist or directly traceable branded ad style, generalize the style traits instead of writing a near-copy instruction.
