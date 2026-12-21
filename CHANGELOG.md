# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Repository foundation: hardened `.gitignore` (build artifacts, caches, package
  manager credentials, patch residue, editor state), zero-dependency
  `scripts/privacy-audit.py`, `AGENTS.md` contributor guide, `CHANGELOG.md`,
  and `docs/RELEASING.md`.
- CI workflow `.github/workflows/ci.yml` with a cached test job and a
  `privacy-audit` job on GitHub-hosted runners (no Docker images).
- GitHub collaboration templates: `.github/release.yml`, issue templates for
  bug reports and feature requests, and `.github/pull_request_template.md`.
- README quickstart calibrated to copy-pasteable install / run / test commands.

### Fixed

- MCP servers (post-`v0.1.0`, commit `756590c`): Python `ToolGuard` now rejects
  path segments terminated by a newline (uses fullmatch); both servers refuse
  non-regular files such as FIFOs instead of blocking on read; TypeScript
  `list_files` / `search_text` now list in-workspace symlinks consistently with
  the Python server.
- Tests: added adversarial guard and workspace test suites for both runtimes
  covering traversal spellings, control characters, output caps, rate-limit
  bursts, approval exactness, and special files.

## [0.1.0] - 2026-12-20

Initial release (`v0.1.0`, commit `daf685c`).

### Added

- Declarative default-deny policy (`mcp-servers/mcp-tool-policy.json`) covering
  allowed arguments, numeric bounds, output caps, write approvals, and
  per-minute rate limits.
- Least-privilege Python MCP server (`FastMCP`) with lexical and realpath
  workspace confinement, rate-limited tool guard, unit tests and stdio
  JSON-RPC integration tests.
- Feature-par TypeScript MCP server (`@modelcontextprotocol/sdk`) with strict
  `tsc --noEmit` typecheck and native `node --test` unit and stdio roundtrip
  tests.
- Zero-dependency policy-drift gates: `policy_check.py`, `lint_rules.py`
  (32 KiB combined budget), `context_budget.py`, `verify_spec.py`, with unit
  and negative-fixture tests.
- Zero-dependency anti-fake-test gate (`anti_fake_test.py`) and mutation smoke
  script (`mutation_smoke.sh`) proving tests fail when a defect is injected.
- Example `AGENTS.md`, `file-map.md`, layered rule templates, and spec template
  under `examples/`.
- Single-command verification harness (`scripts/verify_all.py`, 13 checks),
  local pre-push hook (`ci/pre-push.sh`), and GitHub Actions `verify` workflow.
