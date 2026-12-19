# agent-guardrails-kit

**Production guardrails for coding agents: least-privilege MCP servers (Python & TypeScript) plus zero-dependency deterministic CI gates for policy drift, instruction budgets, and fake tests.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## Why Coding Agents Fail Silently in Production

Autonomous coding agents rarely fail with loud stack traces. They fail quietly across three systemic seams:

1. **Over-privileged tool surfaces**: MCP servers ship with broad filesystem or database access, trust client-side prompts for write approvals, or return unbounded payloads that blow through the context window.
2. **Instruction and policy drift**: `AGENTS.md` and rule files grow past context budgets, contradict each other, or drift away from the actual MCP tool signatures implemented in code.
3. **Plausible-looking fake tests**: Under pressure to make CI green, agents introduce `it.skip`, `.only()`, `expect(true).toBe(true)`, empty `catch {}` blocks, or tests that assert directly on a `MagicMock` / `vi.fn()` return value instead of executing real code.

`agent-guardrails-kit` closes all three gaps with **server-enforced least privilege** and **stdlib-only CI gates** that run identically on a developer laptop and in GitHub Actions.

---

## Architecture

```mermaid
flowchart LR
    Agent["Coding Agent / MCP Client"] -->|"JSON-RPC over stdio"| Server["MCP Server (Python or TypeScript)"]
    Server --> Guard["ToolGuard (default-deny, allow-list, bounds, approval, rate limit)"]
    Guard -->|"Allowed + realpath confined"| WS["Workspace Root"]
    Guard -->|"Denied (isError=true)"| Agent

    Policy["mcp-tool-policy.json"] -.->|"Runtime policy"| Guard
    Policy -.->|"Static drift check"| Drift["gates/policy-drift"]

    PR["Pull Request / Pre-push"] --> Verify["scripts/verify_all.py"]
    Verify --> Drift
    Verify --> Fake["gates/anti-fake-test + mutation_smoke.sh"]
    Verify --> Stdio["Python & TS Unit + MCP Stdio Roundtrip"]
    Drift -->|"Fail on drift or >32 KiB rules"| Gate{"Merge Gate"}
    Fake -->|"Fail on tautology / skip / mock-only"| Gate
    Stdio -->|"Fail on escape or unapproved write"| Gate
```

---

## Components

| Path | Language / Deps | What It Enforces |
|---|---|---|
| [`mcp-servers/mcp-tool-policy.json`](mcp-servers/mcp-tool-policy.json) | JSON | Single declarative source of truth: `default_decision: "deny"`, allowed args, numeric bounds, output caps, write approvals, and per-minute rate limits. |
| [`mcp-servers/python/`](mcp-servers/python/) | Python 3.10+, `mcp` | Least-privilege Python MCP server (`FastMCP`) + `ToolGuard` + lexical & symlink workspace confinement + unit and stdio JSON-RPC integration tests. |
| [`mcp-servers/typescript/`](mcp-servers/typescript/) | Node 22.18+, TypeScript, `@modelcontextprotocol/sdk` | Feature-par TypeScript MCP server + `ToolGuard` + strict `tsc --noEmit` + native `node --test` unit and stdio JSON-RPC roundtrip tests. |
| [`gates/policy-drift/`](gates/policy-drift/) | Python stdlib only | `policy_check.py` (cross-checks policy JSON against Python & TS server sources), `lint_rules.py` (`AGENTS.md` + layered rules + 32 KiB byte cap), `context_budget.py` (token & byte caps), and `verify_spec.py` (Given/When/Then spec readiness). |
| [`gates/anti-fake-test/`](gates/anti-fake-test/) | Python stdlib + Bash | `anti_fake_test.py` catches skipped tests, `.only()`, tautologies, mocked-away assertions, swallowed exceptions, missing assertions, snapshot-only suites, and lint/type disables. `mutation_smoke.sh` injects a real code defect and requires unit tests to fail. |
| [`examples/`](examples/) | Markdown | Production-ready `AGENTS.md`, `file-map.md`, layered `on-match` rule templates, and a spec-driven task template. |
| [`.github/workflows/verify.yml`](.github/workflows/verify.yml) & [`ci/pre-push.sh`](ci/pre-push.sh) | GitHub Actions / Bash | Server-side required status check and matching local pre-push hook backed by `scripts/verify_all.py`. |

---

## Quickstart

### Prerequisites

- **Python 3.10+** (all CI gates under `gates/` use the Python standard library only)
- **Node 22.18+** (runs TypeScript natively for the TypeScript MCP server and tests)

### 1. Install MCP server dependencies

```bash
# Python MCP server environment
python3 -m venv mcp-servers/python/.venv
mcp-servers/python/.venv/bin/pip install -r mcp-servers/python/requirements.txt

# TypeScript MCP server dependencies
cd mcp-servers/typescript && npm install && cd ../..
```

*(Or simply run `make setup`.)*

### 2. Run the full verification harness

```bash
python3 scripts/verify_all.py
```

Verified output:

```text
agent-guardrails-kit verification suite
====================================================================
[PASS] 1. Python syntax (py_compile)                (0.04s)
[PASS] 2. Python ToolGuard unit tests               (0.05s)
[PASS] 3. Python MCP stdio roundtrip                (0.45s)
[PASS] 4. TypeScript strict typecheck               (0.65s)
[PASS] 5. TypeScript unit + MCP stdio roundtrip     (0.27s)
[PASS] 6. MCP policy-vs-source drift check          (0.03s)
[PASS] 7. Instruction & rules lint (32 KiB cap)     (0.03s)
[PASS] 8. Context & byte budget gate                (0.03s)
[PASS] 9. Spec readiness gate                       (0.03s)
[PASS] 10. Policy-drift unit & negative tests       (0.05s)
[PASS] 11. Anti-fake-test self-scan (repo tests)    (0.03s)
[PASS] 12. Anti-fake-test unit & negative tests     (0.04s)
[PASS] 13. Mutation smoke gate                      (0.07s)
====================================================================
Summary: 13/13 checks passed, 0 failed, 0 skipped
```

### 3. Run either MCP server against a workspace

```bash
# Read-only mode (write tools such as run_sql are denied server-side)
mcp-servers/python/.venv/bin/python mcp-servers/python/server.py --workspace /path/to/repo

# Explicitly approve a write tool for a single session (still rate-limited)
node mcp-servers/typescript/server.ts --workspace /path/to/repo --approved run_sql
```

### 4. Drop any gate directly into your own repository

Every gate under `gates/` is a self-contained Python stdlib script:

```bash
# Cross-check MCP policy JSON against server code
python3 gates/policy-drift/policy_check.py \
  --policy mcp-servers/mcp-tool-policy.json \
  mcp-servers/python/server.py mcp-servers/typescript/server.ts

# Lint root AGENTS.md + scoped rules (enforces 32 KiB combined byte budget)
python3 gates/policy-drift/lint_rules.py examples/AGENTS.md examples/rules

# Scan test suites for skipped, tautological, swallowed, or mocked-away tests
python3 gates/anti-fake-test/anti_fake_test.py tests/

# Verify tests actually fail when an operator is mutated
bash gates/anti-fake-test/mutation_smoke.sh
```

---

## Design Principles

- **Default-deny at the server boundary**: Policy enforcement runs inside the MCP server process. Prompts, client settings, and untrusted tool arguments cannot widen privileges or escape the workspace (including via symlinks).
- **Launcher-granted write approvals**: Destructive or state-mutating tools are denied unless the launching process explicitly passes `--approved <tool>`, and are still constrained by a sliding-window per-minute rate limit.
- **Zero-dependency gates**: All static drift, budget, spec, and fake-test gates use only the Python standard library so they can be copied into any CI pipeline in seconds.
- **Negative fixtures prove every gate**: Every validator includes failing fixtures tested in CI so a broken regex or relaxed rule fails the build immediately.

---

## License

Released under the [MIT License](LICENSE).
