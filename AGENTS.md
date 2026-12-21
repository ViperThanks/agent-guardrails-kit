# AGENTS.md — agent-guardrails-kit contributor guide

Instructions for coding agents and human contributors working in this repository.
This file is the repository-local rule source: where it conflicts with broader
global or personal agent defaults, the rules here win.

## Repository map

| Path | Responsibility |
|---|---|
| `mcp-servers/mcp-tool-policy.json` | Declarative policy: default-deny, allowed args, numeric bounds, output caps, write approvals, per-minute rate limits. Single source of truth for both servers. |
| `mcp-servers/python/` | Python MCP server (`server.py`), `ToolGuard` (`tool_guard.py`), Python unit tests and stdio JSON-RPC integration tests. |
| `mcp-servers/typescript/` | Feature-par TypeScript MCP server (`server.ts`), guard (`guard.ts`), `node --test` unit and stdio integration tests, `package-lock.json`. |
| `gates/policy-drift/` | Stdlib-only gates: `policy_check.py` (policy vs. server source drift), `lint_rules.py` (AGENTS.md + layered rules, 32 KiB cap), `context_budget.py` (token/byte budget), `verify_spec.py` (Given/When/Then readiness), plus their tests and fixtures. |
| `gates/anti-fake-test/` | `anti_fake_test.py` (skipped/only/tautology/mock-only/swallowed/lint-disable detection), `mutation_smoke.sh` (injects a defect and requires tests to fail), tests and fixtures. |
| `examples/` | Public reference templates: `AGENTS.md`, `file-map.md`, layered rules, spec template. Copied by downstream users. |
| `scripts/` | Repository automation: `verify_all.py` (single-command verification harness) and `privacy-audit.py` (zero-dependency privacy scan). |
| `ci/` | Local hooks; `pre-push.sh` delegates to `scripts/verify_all.py`. |
| `.github/` | CI workflows (`verify.yml`, `ci.yml`), issue templates, PR template, release-notes config. |
| `docs/` | Process documentation (release process in `docs/RELEASING.md`). |

## Commands

| Task | Command |
|---|---|
| Install dependencies | `make setup` |
| Run the full test suite (one command) | `make verify` — same as `python3 scripts/verify_all.py` |
| Verbose test output | `make verify-verbose` |
| Privacy audit (secrets / private IPs / hostnames / personal paths) | `python3 scripts/privacy-audit.py` |
| Python tests only | `python3 -m unittest discover -s mcp-servers/python/tests -v` |
| TypeScript typecheck + tests only | `cd mcp-servers/typescript && npm run typecheck && npm test` |
| Clean local build artifacts | `make clean` |

CI runs two workflows on pull requests: `verify.yml` (full verification suite) and
`ci.yml` (`test` job plus a `privacy-audit` job). Both must stay green.

## Red lines

- `examples/` is a reference template set that downstream users copy verbatim:
  do not modify it for internal refactors or foundation tasks.
- `mcp-servers/` is the security boundary (path confinement, policy enforcement,
  output limits, approvals, rate limits): do not change server/guard code or the
  policy without dedicated review, negative/adversarial tests on both runtimes,
  and a matching update to `mcp-servers/mcp-tool-policy.json`.
- Foundation / ops changes must not alter runtime code logic or bump versions.
- This is a public repository: never commit secrets, tokens, private/internal IP
  addresses, machine hostnames, or personal home-directory paths. Keep
  `scripts/privacy-audit.py` passing.
- `gates/` must stay Python-stdlib only and runnable offline; no new runtime
  dependencies, no Docker-based CI, no large images.
- Tests must be deterministic and real: no skipped tests, no tautologies, no
  mock-only assertions (`gates/anti-fake-test/` enforces this).
- Documentation is written in English; code comments on new or modified code are written in Chinese (explain responsibility, contract, and why).

## Conventions

- Keep `mcp-servers/mcp-tool-policy.json` and both server implementations in sync;
  `gates/policy-drift/policy_check.py` fails on drift.
- Keep `AGENTS.md` and layered rule files within the 32 KiB budget enforced by
  `gates/policy-drift/lint_rules.py`.
- Use Conventional Commit messages (`feat:`, `fix:`, `chore:`, `docs:`, `test:`).
- Record user-visible behavior changes in `CHANGELOG.md` under `[Unreleased]`
  (Keep a Changelog format). Release steps are documented in `docs/RELEASING.md`.
