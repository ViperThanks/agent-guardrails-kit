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

### Changed

- `mcp-servers/mcp-tool-policy.json`: `output_cap` is now a structured object
  (`max_lines`/`max_line_bytes`/`max_bytes`, `max_entries`, `max_results`,
  `max_chars`) consumed at runtime by both MCP servers; `policy_check.py`
  enforces policy values equal the source constants.
- TypeScript MCP server dependencies: upgraded `zod` to `^4.6.6` (0 known
  vulnerabilities) and enabled `npm audit --audit-level=high` in `ci.yml`.

### Fixed

- Python `search_text` worker moved to stdlib-only `mcp-servers/python/search_worker.py`
  (no `mcp` SDK import in child; timeout raised to 5 s) and installs a periodic
  `SIGALRM` watchdog so a worker cannot become an orphan CPU burner when the
  server is killed; traversal now prunes the policy `skip_dirs`
  (`[".git", "node_modules", ".venv", "__pycache__", "dist"]`), registered and
  validated by `policy_check.py`, and mirrored on the TypeScript side.
- TypeScript `read_file` / `search_text` now classify raw `Buffer` input and
  refuse/skip binary (NUL) or non-UTF-8 files in parity with Python; byte
  truncation drops incomplete multibyte tails instead of emitting U+FFFD, and
  `list_files` no longer leaks absolute paths on `ENOTDIR`.
- TypeScript `read_file` again strips CRLF carriage returns, ignores a trailing
  newline instead of emitting a phantom empty line, and scopes binary/UTF-8
  checks to the requested line range; `list_files` prunes `skip_dirs` only while
  traversing, so an explicit path inside those directories stays listable and
  searchable on both servers.
- `mutation_smoke.sh` accepts genuine unittest failures with `skipped` /
  `expected failures` annotations, and regression tests lock crash (exit without
  summary) and skipped-suite kill branches; mutation runs disable `.pyc`
  bytecode caching so equal-length edits cannot hit stale bytecode.
- MCP `read_file` (Python & TypeScript) now rejects files over 2 MB before
  reading, streams lines only up to `end`, truncates oversized single lines
  (2,000 bytes + omitted-byte marker), and enforces a 64 KiB response byte cap;
  `search_text` skips oversized files.
- MCP `search_text` (Python & TypeScript) rejects queries over 200 characters
  and nested-quantifier regexes, and runs matching in a killable subprocess /
  worker thread with a hard 2 s timeout, keeping the stdio event loop responsive.
- Gates `anti_fake_test.py`, `lint_rules.py`, `context_budget.py` (plus
  `policy_check.py` / `verify_spec.py`) now fail closed with exit code 2 on
  missing paths and zero-file scans (unless `--allow-empty`), and print
  `scanned N files`.
- `mutation_smoke.sh` now requires a green baseline and only counts unittest
  assertion failures (`FAILED (failures=N)`) as killed mutants; baseline or
  infrastructure errors fail the gate. `verify_all.py` adds three mutations
  against repository ToolGuard / anti-fake-test suites.
- `context_budget.py` reports files over 2 MB as failures instead of silently
  dropping them, counts/reports skipped binary files, and supports
  `--fail-on-skipped`.
- Gate negative tests now assert exact finding text (pattern + line) with
  single-rule fixtures for `it.skip`, `pytest.skip`, `@unittest.skip`, `.only`,
  and `gwt_ok` now requires whole words so `whenever`/`strengthen` cannot pass.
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
