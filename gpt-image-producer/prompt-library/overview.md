# Prompt Library Overview

## Purpose

This folder contains the unified prompt library for `gpt-image-producer`.

Each category file should help with four things:

- recognizing when that category applies
- choosing the best next clarification questions
- composing stronger English prompts
- avoiding common failure modes

## How to use the library

1. Use `category-system.md` to choose the primary category.
2. Use `question-strategy.md` to decide the next question.
3. Use the category file to pull reusable phrasing and failure checks.
4. Compose the final prompt through `prompt-schema.md`.

## Standard Section Order

Every category file should use this order:

1. When this category applies
2. Common subtypes
3. Important slots
4. Suggested follow-up questions
5. Prompt composition preferences
6. Reusable prompt fragments
7. Common failure modes
8. Representative examples

## Maintenance Rule

As this prompt library grows, keep the top-level taxonomy stable and expand depth inside the category files.
