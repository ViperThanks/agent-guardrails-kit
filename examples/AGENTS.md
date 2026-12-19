# Agent Instructions

Read `file-map.md` before opening any file. It defines top-level directory
ownership, where new code belongs, and which paths are generated or frozen.

## Commands

- Install: `npm ci`
- Type-check: `npm run typecheck`
- Tests: `npm test`
- Full verification gate: `python3 scripts/verify_all.py`

## Layered Rules

Scoped rules live in `rules/`. Each rule file declares when it loads
(`always` vs `on-match`), why every rule exists, and which command enforces it.

## Stop and Ask Before

- Modifying files under `migrations/`
- Editing lockfiles or bumping major dependency versions
- Deleting existing files or test cases
- Writing outside the directories named in the active task spec

## Task Specs

Work only from a task spec whose front matter status is `ready` and passes
`verify_spec.py`. Record concise commit progress in `progress.md` so the next
session starts from verified state rather than chat history.
