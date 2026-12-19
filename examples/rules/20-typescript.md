---
layer: module
applies_to: "src/**/*.ts"
load: on-match
title: TypeScript rules
---

# TypeScript rules

Load only when a task reads or edits `src/**/*.ts`.

## Rules

- Mark interface properties `readonly` by default. Why: coding agents frequently
  reuse input objects across helpers; immutability prevents silent aliasing bugs.
- Forbid `any` and `@ts-ignore`; narrow untrusted data with runtime guards or
  schemas. Why: `any` disables every downstream check the agent depends on.
- Keep helper modules focused on a single cohesive responsibility. Why: small,
  predictably named files minimize search noise and token spend.
- Confine filesystem access to validated workspace paths. Why: unsanitized
  relative paths allow traversal outside the repository root.

## Commands

- Type-check: `npm run typecheck`
- Tests: `npm test`

## Stop conditions

- A type error originates outside the directories authorized by the task spec.
- Fixing a failure requires adding a new dependency or relaxing `tsconfig.json`.
