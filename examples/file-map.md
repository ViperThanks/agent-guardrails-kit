# File Map: example-org/service-repo

> Read this file first before searching the repository. Keep it under 400 words
> and update it whenever a top-level boundary changes.

| Path | Owns | New code | Agent edits |
|---|---|---|---|
| `src/web/` | HTTP handlers, request schema validation | yes | yes |
| `src/billing/` | Invoices, tax calculation, CSV export | yes | yes |
| `src/shared/` | Pure helpers with zero I/O | yes | yes |
| `migrations/` | Database schema history | no | **never** |
| `dist/`, `coverage/` | Generated build and test output | no | **never** |
| `docs/specs/` | Spec-driven task definitions | specs only | yes |

## Placement Rules

- New endpoint: add handler in `src/web/`, domain logic in the owning module,
  and unit tests next to the implementation.
- New helper: place in `src/shared/` only when two or more domain layers share
  it and it performs zero I/O; otherwise keep it beside its caller.
- Bug fix: write a failing regression test first, verify it fails against the
  current code, then patch the single owning layer.

## Entry Points

- `src/index.ts` boots the HTTP server and dependency wiring.
- `src/billing/export.ts` builds invoice export formats.

## Generated Output

`dist/` and `coverage/` are build artifacts excluded from linting, search, and
context budgets. Never edit them manually.
