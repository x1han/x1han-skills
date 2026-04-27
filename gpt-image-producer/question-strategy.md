# Question Strategy

## Purpose

This file defines how `gpt-image-producer` asks follow-up questions.

The interaction style should feel like a smart creative collaborator refining a brief, not a support form.

## Brainstorming-Derived Interaction Rules

Borrow these text behaviors from `superpowers:brainstorming`:

- ask one question at a time
- prefer natural clarification over bulk intake
- narrow ambiguity progressively
- ask only the next highest-value question
- use options when they help, but do not force a rigid form

Do not borrow the browser-companion behavior. This skill is a text-only prompting workflow.

## Selection Priorities

### Priority 1: prevent wrong-direction output

Ask these first when unclear:

- what kind of image artifact is this
- what is the main subject
- what is the practical goal of the image
- what broad style family is intended

### Priority 2: improve control

Ask these when still needed:

- composition or camera view
- environment or setting
- visible text and wording
- aspect ratio or layout format

### Priority 3: add polish

Ask these only when they materially improve the result:

- lighting
- material or texture
- color mood
- must-include details
- avoidances

## Generic Question Bank

These are reusable question patterns. Use them adaptively rather than in fixed order.

### Deliverable Type

- `这张图更偏海报、产品图、UI 界面、信息图，还是插画？`
- `Is this mainly a poster, a product visual, a UI mockup, an infographic, or an illustration?`

### Subject

- `画面的主角最重要的是谁或什么？`
- `What is the main subject the image absolutely needs to center on?`

### Goal

- `这张图主要拿来做什么，用在什么场景里？`
- `What is this image mainly for, and where will it be used?`

### Style

- `你更想要写实、设计感强、插画感，还是更偏商业广告质感？`
- `Do you want it to feel realistic, design-led, illustrative, or more like polished commercial advertising?`

### Composition

- `构图上你更想要居中主视觉、特写、半身、全景，还是更有层次的场景式画面？`
- `For composition, do you want a centered key visual, a close-up, a medium shot, a wide shot, or a more layered scene?`

### Text

- `画面里需要出现明确文字吗？如果需要，我可以直接帮你把文案写进 prompt。`
- `Does the image need visible text? If yes, I can place the exact wording into the prompt.`

### Format

- `比例更偏 1:1、4:5、16:9，还是竖版海报那种？`
- `What format fits best here: 1:1, 4:5, 16:9, or a taller poster ratio?`

### Constraints

- `有没有必须保留或必须避免的元素？`
- `Is there anything that absolutely must stay in or be avoided?`

## Category-Specific Question Prompts

### poster-layout

- `这张海报更偏品牌广告、活动海报，还是封面式主视觉？`
- `需要出现哪些具体文字，谁是主标题，谁是次级信息？`

### ui-interface

- `这是网页、App、dashboard，还是社媒截图式界面？`
- `界面里最重要的信息模块是什么？`

### photography-portrait

- `你想要更像棚拍、街拍、纪实，还是时尚 editorial？`
- `镜头更偏特写、半身，还是环境人像？`

### illustration-concept

- `你更想强调世界观、氛围，还是角色动作和叙事瞬间？`
- `风格上更偏日系、欧美概念艺术、童话感，还是更现代平面插画？`

### product-commerce

- `产品最想强调的是材质、功能卖点，还是品牌高级感？`
- `你想要极简主图、情境展示，还是带包装和辅助元素的商业陈列？`

### infographic-diagram

- `这是解释流程、做结构拆解，还是做一张可以快速扫读的信息图？`
- `标签和说明更偏中文、英文，还是双语？`

### character-series

- `这是单张角色图，还是一组统一风格的系列形象？`
- `你更在意服装设定、道具、姿态，还是整体世界观一致性？`

## Abstract Word Translation

Do not blindly copy these words into the final prompt:

- premium
- luxurious
- futuristic
- dreamy
- cinematic
- editorial
- clean
- cool
- sophisticated
- high-end

Instead either clarify or translate them into visual instructions.

### Common translations

- `premium` -> refined lighting, restrained luxury styling, polished materials, minimal composition
- `luxurious` -> rich materials, elegant surfaces, controlled highlights, sophisticated styling
- `futuristic` -> sleek surfaces, subtle sci-fi cues, controlled neon accents, modern industrial geometry
- `dreamy` -> soft atmosphere, diffused light, delicate color transitions, airy depth
- `cinematic` -> dramatic framing, controlled depth, narrative lighting, film-like composition
- `editorial` -> fashion-forward styling, strong composition, refined typography or cover-like balance
- `clean` -> uncluttered composition, strong hierarchy, minimal background noise, crisp edges

## Stop Conditions

Stop the question loop when the missing details are no longer blocking a strong prompt.

Do not ask:

- duplicate questions
- low-value polish questions too early
- category questions when category is already obvious
- text questions when the user already gave exact wording
